#!/usr/bin/env python3
"""Orchestrator: runs the Java and Go clients one at a time, samples CPU/RSS/disk from
outside the process (libproc + ioreg on macOS), enforces the pair order, and stores
one JSON evidence file per process under results/.

Usage: python3 orchestrator/bench.py [--scales 100000,1000000] [--pairs 4] [--smoke]
"""
import argparse, ctypes, json, os, plistlib, subprocess, sys, threading, time, datetime, platform, re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PGBIN = "/opt/homebrew/opt/postgresql@17/bin"
PGDATA = os.path.join(ROOT, "pgdata", "cluster")
PORT = 54329
DSN_GO = f"postgres://bench@127.0.0.1:{PORT}/bench?search_path=workload"
DSN_JAVA = f"jdbc:postgresql://127.0.0.1:{PORT}/bench?user=bench&currentSchema=workload&prepareThreshold=1"
JAVA_HOME = os.path.join(ROOT, "toolchain", "jdk", "Contents", "Home")
JAVA_CP = os.path.join(ROOT, "toolchain", "bench-java") + ":" + os.path.join(ROOT, "toolchain", "lib", "postgresql-42.7.15.jar")
GO_BIN = os.path.join(ROOT, "toolchain", "bench-go")
RESULTS = os.path.join(ROOT, "results")
SQLDIR = os.path.join(ROOT, "sql")
OPEN_STEPS = [10000, 25000, 40000, 55000, 70000, 90000]

# ---------------- libproc sampling ----------------
_libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
_libsys = ctypes.CDLL("/usr/lib/libSystem.dylib")


class _TaskInfo(ctypes.Structure):
    _fields_ = [("virt", ctypes.c_uint64), ("res", ctypes.c_uint64), ("user", ctypes.c_uint64), ("sys", ctypes.c_uint64),
                ("tu", ctypes.c_uint64), ("ts", ctypes.c_uint64), ("policy", ctypes.c_int32), ("faults", ctypes.c_int32),
                ("pageins", ctypes.c_int32), ("cow", ctypes.c_int32), ("msent", ctypes.c_int32), ("mrecv", ctypes.c_int32),
                ("smach", ctypes.c_int32), ("sunix", ctypes.c_int32), ("csw", ctypes.c_int32), ("thr", ctypes.c_int32),
                ("run", ctypes.c_int32), ("prio", ctypes.c_int32)]


class _TB(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


_tb = _TB()
_libsys.mach_timebase_info(ctypes.byref(_tb))
_TICK = _tb.numer / _tb.denom / 1e9  # mach ticks -> seconds


def task_info(pid):
    """(cpu_seconds, rss_bytes) of one process, or None when it is gone."""
    ti = _TaskInfo()
    n = _libproc.proc_pidinfo(pid, 4, 0, ctypes.byref(ti), ctypes.sizeof(ti))
    if n <= 0:
        return None
    return ((ti.user + ti.sys) * _TICK, ti.res)


def child_pids(ppid):
    buf = (ctypes.c_int * 4096)()
    n = _libproc.proc_listpids(6, ppid, buf, ctypes.sizeof(buf)) // 4
    return [buf[i] for i in range(n) if buf[i] > 0]


def pg_cpu(postmaster):
    total = 0.0
    pids = [postmaster] + child_pids(postmaster)
    for p in pids:
        t = task_info(p)
        if t:
            total += t[0]
    return total, len(pids)


def disk_counters():
    pl = plistlib.loads(subprocess.run(["ioreg", "-a", "-r", "-c", "IOBlockStorageDriver", "-w0"], capture_output=True).stdout)
    acc = {"read_bytes": 0, "write_bytes": 0, "read_ops": 0, "write_ops": 0}

    def walk(o):
        if isinstance(o, dict):
            s = o.get("Statistics")
            if isinstance(s, dict):
                acc["read_bytes"] += s.get("Bytes (Read)", 0)
                acc["write_bytes"] += s.get("Bytes (Write)", 0)
                acc["read_ops"] += s.get("Operations (Read)", 0)
                acc["write_ops"] += s.get("Operations (Write)", 0)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(pl)
    return acc


def postmaster_pid():
    with open(os.path.join(PGDATA, "postmaster.pid")) as f:
        return int(f.readline().strip())


# ---------------- environment ----------------
def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def psql(sql):
    return sh(f"{PGBIN}/psql -h 127.0.0.1 -p {PORT} -U bench -d bench -Atc \"{sql}\"")


def environment():
    vm = sh("vm_stat")
    page = int(re.search(r"page size of (\d+)", vm).group(1))
    def pages(k):
        m = re.search(k + r":\s+(\d+)", vm)
        return int(m.group(1)) * page if m else 0
    free = pages("Pages free")
    inactive = pages("Pages inactive")
    purgeable = pages("Pages purgeable")
    speculative = pages("Pages speculative")
    env = {
        "timestamp": datetime.datetime.now().astimezone().isoformat(),
        "cpu_brand": sh("sysctl -n machdep.cpu.brand_string"),
        "cpu_physical": int(sh("sysctl -n hw.physicalcpu")),
        "cpu_logical": int(sh("sysctl -n hw.logicalcpu")),
        "cpu_performance_cores": int(sh("sysctl -n hw.perflevel0.physicalcpu") or 0),
        "cpu_efficiency_cores": int(sh("sysctl -n hw.perflevel1.physicalcpu") or 0),
        "ram_bytes": int(sh("sysctl -n hw.memsize")),
        "ram_free_bytes": free + speculative,
        "ram_available_bytes": free + speculative + inactive + purgeable,
        "disk": sh("diskutil info / | grep -E 'Device Node|Protocol|Solid State|File System Personality' | sed 's/  */ /g'"),
        "disk_free": sh("df -h / | tail -1"),
        "power": sh("pmset -g batt | head -1"),
        "os": sh("sw_vers | tr '\\n' ' '") + " " + platform.machine() + " " + sh("uname -r"),
        "java": sh(f"{JAVA_HOME}/bin/java -version 2>&1 | tr '\\n' ' '"),
        "go": sh("/opt/homebrew/opt/go/bin/go version"),
        "jdbc": "pgJDBC 42.7.15 (Maven Central postgresql-42.7.15.jar)",
        "pgx": sh(f"grep 'jackc/pgx' {ROOT}/go-app/go.mod"),
        "postgres": psql("SELECT version()"),
        "pg_settings": {k: psql(f"SHOW {k}") for k in ["shared_buffers", "fsync", "synchronous_commit", "full_page_writes", "autovacuum",
                                                       "server_encoding", "wal_sync_method", "max_wal_size", "checkpoint_timeout",
                                                       "work_mem", "effective_cache_size", "max_connections", "wal_buffers", "random_page_cost"]},
        "pg_locale": psql("SELECT datcollate||'/'||datctype FROM pg_database WHERE datname=current_database()"),
        "pg_data_dir": PGDATA,
        "java_flags": "java -cp <classes>:postgresql-42.7.15.jar Bench (no heap or GC flags; JVM defaults)",
        "go_flags": "go build (default flags, CGO default); no GOGC/GOMAXPROCS override",
        "jdbc_url_options": "currentSchema=workload&prepareThreshold=1 (server-side prepare on first execution, like pgx)",
        "pgx_options": "pgx.Connect default (QueryExecModeCacheStatement = prepared statements), search_path=workload",
    }
    return env


# ---------------- one process ----------------
def run_process(lang, mode, scale, rate, label):
    out = os.path.join(RESULTS, label + ".json")
    if os.path.exists(out):
        try:
            with open(out) as f:
                prev = json.load(f)
            if prev.get("phases") and not prev.get("error") and prev.get("ext", {}).get("exit_code") == 0:
                print(f"[skip] {label} already done", flush=True)
                return prev
        except Exception:
            pass
    app_out = os.path.join(RESULTS, label + ".app.json")
    if lang == "java":
        cmd = [f"{JAVA_HOME}/bin/java", "-cp", JAVA_CP, "Bench", "--dsn", DSN_JAVA]
    else:
        cmd = [GO_BIN, "--dsn", DSN_GO]
    cmd += ["--sqldir", SQLDIR, "--scale", str(scale), "--mode", mode, "--rate", str(rate), "--out", app_out]
    print(f"[run] {label}: {' '.join(cmd)}", flush=True)
    pm = postmaster_pid()
    t_start = time.time()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, cwd=ROOT)
    windows = {}
    state = {"peak_rss": 0, "window_peak": 0, "in_window": False, "overall_peak": 0}
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            t = task_info(proc.pid)
            if t:
                if t[1] > state["overall_peak"]:
                    state["overall_peak"] = t[1]
                if state["in_window"] and t[1] > state["window_peak"]:
                    state["window_peak"] = t[1]
            time.sleep(0.05)
    th = threading.Thread(target=poll, daemon=True)
    th.start()
    stderr_lines = []
    def drain_err():
        for line in proc.stderr:
            stderr_lines.append(line.rstrip())
            print(f"  [{lang} stderr] {line.rstrip()}", flush=True)
    threading.Thread(target=drain_err, daemon=True).start()

    cur = None
    for line in proc.stdout:
        line = line.strip()
        if not line.startswith("{"):
            print(f"  [{lang}] {line}", flush=True)
            continue
        ev = json.loads(line)
        if ev["ev"] == "start":
            app = task_info(proc.pid)
            pgc, npg = pg_cpu(pm)
            cur = {"phase": ev["phase"], "t0": time.time(), "app_cpu0": app[0] if app else 0, "rss0": app[1] if app else 0,
                   "pg_cpu0": pgc, "pg_procs0": npg, "disk0": disk_counters()}
            state["window_peak"] = app[1] if app else 0
            state["in_window"] = True
            print(f"  [{lang}] -> {ev['phase']} ops={ev.get('ops')} workers={ev.get('workers', '')} rate={ev.get('rate', '')}", flush=True)
        elif ev["ev"] == "end":
            t1 = time.time()
            app = task_info(proc.pid)
            pgc, npg = pg_cpu(pm)
            d1 = disk_counters()
            state["in_window"] = False
            w = {"wall_s": t1 - cur["t0"],
                 "app_cpu_s": (app[0] if app else 0) - cur["app_cpu0"],
                 "pg_cpu_s": pgc - cur["pg_cpu0"],
                 "pg_procs": npg,
                 "app_rss_peak": max(state["window_peak"], app[1] if app else 0),
                 "app_rss_end": app[1] if app else 0}
            for k in d1:
                w["disk_" + k] = d1[k] - cur["disk0"][k]
            windows[cur["phase"]] = w
            print(f"  [{lang}] <- {cur['phase']} wall={w['wall_s']:.2f}s appcpu={w['app_cpu_s']:.2f}s pgcpu={w['pg_cpu_s']:.2f}s rss={w['app_rss_peak']/1048576:.0f}MiB", flush=True)
        elif ev["ev"] == "done":
            pass
        try:
            proc.stdin.write("go\n")
            proc.stdin.flush()
        except BrokenPipeError:
            break
    code = proc.wait()
    stop.set()
    th.join()
    t_end = time.time()
    data = {"lang": lang, "mode": mode, "scale": scale, "rate": rate, "error": f"exit code {code}"}
    if os.path.exists(app_out):
        with open(app_out) as f:
            data = json.load(f)
        os.remove(app_out)
    for ph in data.get("phases", []):
        ph["ext"] = windows.get(ph["name"])
    data["ext"] = {"exit_code": code, "wall_s": t_end - t_start, "overall_peak_rss": state["overall_peak"], "label": label,
                   "cmd": " ".join(cmd), "stderr": stderr_lines[-20:], "finished": datetime.datetime.now().astimezone().isoformat()}
    with open(out, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    if code != 0 or data.get("error"):
        print(f"[FAIL] {label}: exit={code} error={data.get('error')}", flush=True)
    else:
        print(f"[ok] {label} in {t_end - t_start:.0f}s", flush=True)
    return data


# ---------------- approval logic ----------------
def approved_rates(runs):
    """Given the 4 reference runs of one language at one scale, return the list of open-loop
    steps approved in all runs (p99 < 100 ms, throughput >= 99% of offer, no errors)."""
    ok = []
    for rate in OPEN_STEPS:
        good = True
        for r in runs:
            ph = next((p for p in r.get("phases", []) if p["name"] == f"open:{rate}"), None)
            if not ph or ph.get("errors", 0) > 0 or ph["p99_us"] >= 100000 or ph["ops_per_s"] < 0.99 * rate:
                good = False
        ok.append((rate, good))
    return ok


def highest_common(ok_java, ok_go):
    best = 0
    for (r, a), (_, b) in zip(ok_java, ok_go):
        if a and b:
            best = r
        else:
            break
    return best


# ---------------- main ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scales", default="100000,1000000")
    ap.add_argument("--pairs", type=int, default=4)
    ap.add_argument("--smoke", action="store_true", help="one pair at 20k customers, no confirmation")
    ap.add_argument("--no-confirm", action="store_true")
    a = ap.parse_args()
    os.makedirs(RESULTS, exist_ok=True)
    if a.smoke:
        scales, pairs = [20000], 1
    else:
        scales, pairs = [int(s) for s in a.scales.split(",")], a.pairs
    env = environment()
    with open(os.path.join(RESULTS, "environment.json"), "w") as f:
        json.dump(env, f, indent=1, ensure_ascii=False)
    print(json.dumps(env, indent=1, ensure_ascii=False), flush=True)
    summary = {"scales": {}, "confirmation": {}}
    for scale in scales:
        runs = {"java": [], "go": []}
        for p in range(1, pairs + 1):
            order = ["java", "go"] if p % 2 == 1 else ["go", "java"]
            for lang in order:
                label = f"ref_{scale}_p{p}_{lang}"
                r = run_process(lang, "reference", scale, 0, label)
                runs[lang].append(r)
                if r.get("error"):
                    print(f"[abort] {label} failed; stopping scale {scale}", flush=True)
                    return
        okj = approved_rates(runs["java"])
        okg = approved_rates(runs["go"])
        common = highest_common(okj, okg)
        summary["scales"][scale] = {"java_approved": okj, "go_approved": okg, "common_rate": common}
        print(f"[approval] scale={scale} java={okj} go={okg} common={common}", flush=True)
        if scale >= 1000000 and not a.no_confirm:
            for idx, lang in enumerate(["java", "go", "go", "java"], start=1):
                label = f"confirm_{scale}_{idx}_{lang}"
                run_process(lang, "confirm", scale, common, label)
    with open(os.path.join(RESULTS, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    print("[done]", flush=True)


if __name__ == "__main__":
    main()
