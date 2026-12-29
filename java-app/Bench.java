// Benchmark client in Java (pgJDBC) for the ERP/banking PostgreSQL workload.
// Contract: docs/CONTRATO.md, docs/PLANO.md, docs/CUSTO.md. Same logic as the Go client (go-app/main.go).
import java.io.*;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.sql.*;
import java.util.*;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.locks.LockSupport;
import org.postgresql.PGConnection;
import org.postgresql.copy.CopyIn;
import org.postgresql.copy.CopyManager;

public class Bench {
    // ---------- configuration ----------
    static String dsn, sqlDir = "sql", mode = "reference", out = "result.json";
    static long scale = 100000, rate = 0, warm = 20000;
    static Map<String, String> ops = new HashMap<>();
    static String schemaSQL;
    static List<Connection> conns = new ArrayList<>();
    static List<Map<String, PreparedStatement>> stmts = new ArrayList<>();
    static BufferedReader stdin = new BufferedReader(new InputStreamReader(System.in));
    static PrintStream stdout = new PrintStream(new FileOutputStream(FileDescriptor.out), true, StandardCharsets.UTF_8);
    static final String[] MIXED = {"profile", "portfolio", "profile", "issue", "profile", "portfolio", "profile", "transfer", "profile", "edit"};
    static final String[] OP_NAMES = {"profile", "portfolio", "report", "issue", "settle", "transfer", "edit"};
    static final Map<String, Integer> EXPECTED = Map.of("profile", 1, "portfolio", 20, "report", 10, "issue", 1, "settle", 1, "transfer", 2, "edit", 1);
    static final long HASH_MOD = 2147483648L;
    static final com.sun.management.OperatingSystemMXBean OSB = (com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean();

    // ---------- results ----------
    static class Phase {
        String name, kind; boolean warm; int workers; long ops, rows, errors, hashSum, elapsedNs; double opsPerS, meanUs;
        long maxUs, p50Us, p95Us, p99Us, slowGe100, rate, late, offset, walBytes, blksRead, blksHit; double targetS, appCpuS;
        TreeMap<Long, Long> hist = new TreeMap<>(); LinkedHashMap<String, long[]> byOp; // ops,p50,p99,max,mean(us*1000)
        double[] byOpMean;
        String toJson() {
            StringBuilder b = new StringBuilder("{");
            Json.kv(b, "name", name).kv(b, "kind", kind).kv(b, "warm", warm).kv(b, "workers", workers).kv(b, "ops", ops).kv(b, "rows", rows)
                .kv(b, "errors", errors).kv(b, "hash_sum", hashSum).kv(b, "elapsed_ns", elapsedNs).kv(b, "ops_per_s", opsPerS).kv(b, "mean_us", meanUs)
                .kv(b, "max_us", maxUs).kv(b, "p50_us", p50Us).kv(b, "p95_us", p95Us).kv(b, "p99_us", p99Us).kv(b, "slow_ge_100ms", slowGe100);
            if (rate > 0) Json.kv(b, "rate", rate).kv(b, "target_s", targetS).kv(b, "late_dispatch", late);
            Json.kv(b, "offset", offset).kv(b, "wal_bytes", walBytes).kv(b, "blks_read", blksRead).kv(b, "blks_hit", blksHit).kv(b, "app_cpu_s", appCpuS);
            b.append(",\"hist\":{");
            boolean first = true;
            for (Map.Entry<Long, Long> e : hist.entrySet()) { if (!first) b.append(','); first = false; b.append('"').append(e.getKey()).append("\":").append(e.getValue()); }
            b.append("}");
            if (byOp != null) {
                b.append(",\"by_op\":{");
                first = true;
                for (Map.Entry<String, long[]> e : byOp.entrySet()) {
                    if (!first) b.append(','); first = false; long[] v = e.getValue();
                    b.append('"').append(e.getKey()).append("\":{\"ops\":").append(v[0]).append(",\"p50_us\":").append(v[1]).append(",\"p99_us\":").append(v[2])
                        .append(",\"max_us\":").append(v[3]).append(",\"mean_us\":").append(v[4] / 1000.0).append('}');
                }
                b.append("}");
            }
            return b.append("}").toString();
        }
    }
    static class Json {
        static Json J = new Json();
        static Json kv(StringBuilder b, String k, Object v) {
            if (b.length() > 1 && b.charAt(b.length() - 1) != '{') b.append(',');
            b.append('"').append(k).append("\":");
            if (v instanceof String) b.append(str((String) v)); else b.append(v);
            return J;
        }
        Json kv2(StringBuilder b, String k, Object v) { return kv(b, k, v); }
        static String str(String s) {
            StringBuilder b = new StringBuilder("\"");
            for (char c : s.toCharArray()) {
                if (c == '"' || c == '\\') b.append('\\').append(c); else if (c == '\n') b.append("\\n"); else if (c < 0x20) b.append(String.format("\\u%04x", (int) c)); else b.append(c);
            }
            return b.append('"').toString();
        }
    }
    static List<Phase> phases = new ArrayList<>();
    static LinkedHashMap<String, String> validations = new LinkedHashMap<>(); // tag -> json
    static String runtimeDesc, driverDesc, serverDesc, started, error;

    static synchronized void writeResults() {
        StringBuilder b = new StringBuilder("{");
        Json.kv(b, "lang", "java").kv(b, "runtime", runtimeDesc).kv(b, "driver", driverDesc).kv(b, "server", serverDesc == null ? "" : serverDesc)
            .kv(b, "mode", mode).kv(b, "scale", scale).kv(b, "rate", rate)
            .kv(b, "flags", "java -cp (default JVM flags: " + ManagementFactory.getRuntimeMXBean().getInputArguments() + "); GC=" + gcName()).kv(b, "started", started);
        b.append(",\"phases\":[");
        for (int i = 0; i < phases.size(); i++) { if (i > 0) b.append(','); b.append(phases.get(i).toJson()); }
        b.append("],\"validations\":{");
        boolean first = true;
        for (Map.Entry<String, String> e : validations.entrySet()) { if (!first) b.append(','); first = false; b.append('"').append(e.getKey()).append("\":").append(e.getValue()); }
        b.append("}");
        if (error != null) Json.kv(b, "error", error);
        b.append("}");
        try { Files.write(Paths.get(out), b.toString().getBytes(StandardCharsets.UTF_8)); } catch (IOException e) { e.printStackTrace(); }
    }
    static String gcName() {
        StringBuilder s = new StringBuilder();
        for (var g : ManagementFactory.getGarbageCollectorMXBeans()) s.append(g.getName()).append(';');
        return s.toString();
    }

    static void fail(String msg) {
        error = msg;
        writeResults();
        System.err.println("FATAL: " + msg);
        System.exit(2);
    }

    // mark prints an event for the orchestrator and waits for the acknowledgement.
    static void mark(String ev, String phase, Object... meta) {
        StringBuilder b = new StringBuilder("{");
        Json.kv(b, "ev", ev).kv(b, "phase", phase).kv(b, "t", System.currentTimeMillis() * 1000000L);
        for (int i = 0; i + 1 < meta.length; i += 2) Json.kv(b, (String) meta[i], meta[i + 1]);
        b.append("}");
        stdout.println(b);
        stdout.flush();
        try { if (stdin.readLine() == null) fail("orchestrator handshake failed"); } catch (IOException e) { fail("handshake: " + e); }
    }

    static double cpuSeconds() { return OSB.getProcessCpuTime() / 1e9; }

    // ---------- SQL ----------
    static void loadSQL() throws IOException {
        schemaSQL = Files.readString(Paths.get(sqlDir, "schema.sql"));
        String name = null; StringBuilder buf = new StringBuilder();
        for (String line : Files.readAllLines(Paths.get(sqlDir, "operations.sql"))) {
            if (line.startsWith("-- ")) { if (name != null) ops.put(name, jdbc(buf.toString().trim())); buf.setLength(0); name = line.substring(3).trim(); continue; }
            buf.append(line).append('\n');
        }
        if (name != null) ops.put(name, jdbc(buf.toString().trim()));
        for (String k : EXPECTED.keySet()) if (!ops.containsKey(k)) fail("missing operation " + k);
    }
    // JDBC uses ? instead of $n. The contract uses parameters strictly in order and each at most once.
    static String jdbc(String sql) { return sql.replaceAll("\\$\\d+", "?"); }

    static void connect(int n) throws SQLException {
        while (conns.size() < n) {
            Connection c = DriverManager.getConnection(dsn);
            c.setAutoCommit(true);
            conns.add(c);
            Map<String, PreparedStatement> m = new HashMap<>();
            for (String k : EXPECTED.keySet()) m.put(k, c.prepareStatement(ops.get(k)));
            stmts.add(m);
        }
    }
    static void exec0(Connection c, String sql) throws SQLException { try (Statement s = c.createStatement()) { s.execute(sql); } }
    static String queryString(Connection c, String sql) throws SQLException {
        try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery(sql)) { rs.next(); return rs.getString(1); }
    }
    static long queryLong(Connection c, String sql) throws SQLException {
        try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery(sql)) { rs.next(); return rs.getLong(1); }
    }

    // ---------- schema and import ----------
    static void recreateSchema() throws SQLException { exec0(conns.get(0), schemaSQL); exec0(conns.get(0), "CHECKPOINT"); }

    static void appendRow(StringBuilder b, long i) {
        b.append(i).append('\t').append(i % 100).append('\t').append("Cliente ").append(i).append('\t')
         .append('c').append(i).append("@erp.test").append('\t').append("DOC").append(i).append('\t').append("5511").append(10000000 + i).append('\t')
         .append("Cidade ").append(i % 300).append('\t').append(i % 2 == 0 ? "SP" : "SC").append('\t').append(10000000 + i).append('\t')
         .append("Rua ").append(i % 900).append('\t').append(i % 500).append('\t').append("BR").append('\t')
         .append("1985-05-").append(1 + i % 28).append('\t').append("2025-03-").append(1 + i % 28).append('\t')
         .append(i % 7 == 0 ? "pending" : "active").append('\t').append('S').append(i % 13).append('\t').append(i % 2 == 0 ? 't' : 'f').append('\t')
         .append("BRL").append('\t').append(50000 + i % 800000).append('\t').append(10000000).append('\t')
         .append(i % 10).append('\t').append(i % 900).append(".25").append('\t').append(i % 60).append('\t')
         .append("AC").append(i).append('\t').append('P').append(i % 4).append('\t').append(i % 95).append('\t')
         .append(i % 1200).append('\t').append(i * 103).append('\t')
         .append("{\"channel\":").append(i % 5).append('}').append('\t').append("Cadastro sintético ").append(i).append('\t')
         .append(0).append('\t').append(i % 7 != 0 ? 't' : 'f').append('\n');
    }
    static final String COPY_SQL = "COPY customer(id,tenant,name,email,document,phone,city,state,postcode,street,house_no,country,birth,registered,status,segment,consent,currency,credit_cents,balance,risk,rating,branch,account,plan,manager,employees,revenue,metadata,note,revision,active) FROM STDIN";

    static void importCustomers(long n, boolean warm) throws SQLException, IOException {
        String name = warm ? "warm:import" : "import";
        Connection c = conns.get(0);
        long[] snap = dbSnapshot(c);
        mark("start", name, "ops", n, "warm", warm);
        double cpu0 = cpuSeconds();
        long t0 = System.nanoTime();
        c.setAutoCommit(false);
        CopyManager cm = c.unwrap(PGConnection.class).getCopyAPI();
        CopyIn ci = cm.copyIn(COPY_SQL);
        StringBuilder b = new StringBuilder(256 * 400);
        long i = 1;
        while (i <= n) {
            b.setLength(0);
            for (int r = 0; r < 256 && i <= n; r++, i++) appendRow(b, i);
            byte[] bytes = b.toString().getBytes(StandardCharsets.UTF_8);
            ci.writeToCopy(bytes, 0, bytes.length);
        }
        long copied = ci.endCopy();
        c.commit();
        c.setAutoCommit(true);
        long elapsed = System.nanoTime() - t0;
        double cpu1 = cpuSeconds();
        mark("end", name);
        if (copied != n) fail("copy rows " + copied + " != " + n);
        Phase p = new Phase();
        p.name = name; p.kind = "import"; p.warm = warm; p.workers = 1; p.ops = n; p.rows = n; p.elapsedNs = elapsed; p.opsPerS = n / (elapsed / 1e9); p.appCpuS = cpu1 - cpu0;
        p.meanUs = elapsed / 1000.0; p.maxUs = p.p50Us = p.p95Us = p.p99Us = elapsed / 1000;
        finishDbSnapshot(c, snap, p);
        phases.add(p);
        writeResults();
        exec0(c, "ANALYZE customer"); exec0(c, "ANALYZE invoice"); exec0(c, "ANALYZE ledger"); exec0(c, "ANALYZE receipt");
        exec0(c, "CHECKPOINT");
    }

    // ---------- database counters ----------
    static long[] dbSnapshot(Connection c) throws SQLException {
        try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery("SELECT (pg_current_wal_lsn()-'0/0'::pg_lsn)::bigint, d.blks_read, d.blks_hit FROM pg_stat_database d WHERE d.datname=current_database()")) {
            rs.next(); return new long[]{rs.getLong(1), rs.getLong(2), rs.getLong(3)};
        }
    }
    static void finishDbSnapshot(Connection c, long[] s, Phase p) throws SQLException {
        for (Connection cc : conns) exec0(cc, "SELECT pg_stat_force_next_flush()");
        try { Thread.sleep(20); } catch (InterruptedException ignored) {}
        long[] e = dbSnapshot(c);
        p.walBytes = e[0] - s[0]; p.blksRead = e[1] - s[1]; p.blksHit = e[2] - s[2];
    }

    // ---------- operations ----------
    static long[] params(String op, long i, long n, boolean mixed) {
        long a = 1 + (2030 + 104729 * i) % n;
        long k = mixed ? 1000001 + i : i + 1;
        switch (op) {
            case "profile": case "edit": return new long[]{a};
            case "portfolio": return new long[]{a, Math.min(a, n - 2000)};
            case "report": { long b = Math.min(a, n - 999); return new long[]{b, b + 999}; }
            case "issue": return new long[]{a, k, a, a};
            case "settle": return new long[]{k};
            case "transfer": return new long[]{a, 1 + (a + 96) % n, k, 1 + a % 5000};
        }
        throw new IllegalArgumentException(op);
    }

    // runOp executes one operation, consumes every row; returns {rows, hashSum}.
    static long[] runOp(int w, String op, long[] p) throws SQLException {
        PreparedStatement ps = stmts.get(w).get(op);
        for (int i = 0; i < p.length; i++) ps.setLong(i + 1, p[i]);
        long count = 0, sum = 0;
        try (ResultSet rs = ps.executeQuery()) {
            while (rs.next()) {
                long h = rs.getLong(1);
                String s = rs.getString(2);
                for (int i = 0; i < s.length(); i++) h = ((31 * h + s.charAt(i)) % HASH_MOD + HASH_MOD) % HASH_MOD;
                sum += h; count++;
            }
        }
        return new long[]{count, sum};
    }

    // ---------- statistics ----------
    static long histKey(long us) {
        long step = us < 1000 ? 10 : us < 10000 ? 100 : us < 100000 ? 1000 : us < 1000000 ? 10000 : 100000;
        return (us / step + 1) * step;
    }
    static long pct(long[] sorted, int p) { long n = sorted.length; long r = (p * n + 99) / 100; if (r < 1) r = 1; return sorted[(int) (r - 1)]; }

    static void summarize(Phase p, long[] lat, byte[] opsOf) {
        int n = lat.length; p.ops = n;
        if (n == 0) return;
        if (opsOf != null) {
            Map<Byte, List<Long>> groups = new TreeMap<>();
            for (int i = 0; i < n; i++) groups.computeIfAbsent(opsOf[i], k -> new ArrayList<>()).add(lat[i]);
            p.byOp = new LinkedHashMap<>();
            for (Map.Entry<Byte, List<Long>> e : groups.entrySet()) {
                long[] g = e.getValue().stream().mapToLong(Long::longValue).sorted().toArray();
                long sum = 0; for (long v : g) sum += v;
                p.byOp.put(OP_NAMES[e.getKey()], new long[]{g.length, pct(g, 50), pct(g, 99), g[g.length - 1], Math.round(sum * 1000.0 / g.length)});
            }
        }
        long sum = 0;
        for (long v : lat) { sum += v; p.hist.merge(histKey(v), 1L, Long::sum); if (v >= 100000) p.slowGe100++; }
        long[] sorted = lat.clone(); Arrays.sort(sorted);
        p.meanUs = (double) sum / n; p.maxUs = sorted[n - 1]; p.p50Us = pct(sorted, 50); p.p95Us = pct(sorted, 95); p.p99Us = pct(sorted, 99);
    }

    interface Selector { String op(long i); }
    static Selector single(String op) { return i -> op; }
    static Selector mixed() { return i -> MIXED[(int) (i % 10)]; }
    static int opIndex(String op) { for (int i = 0; i < OP_NAMES.length; i++) if (OP_NAMES[i].equals(op)) return i; return -1; }

    static class WorkerResult { long[] lat; byte[] opsOf; int count; long rows, hash, late; String err; long end; }

    // ---------- closed loop ----------
    static Phase runClosed(String name, boolean warm, int W, long total, long offset, Selector sel, boolean isMixed, long n) throws Exception {
        connect(W);
        WorkerResult[] res = new WorkerResult[W];
        CountDownLatch start = new CountDownLatch(1), done = new CountDownLatch(W);
        Thread[] threads = new Thread[W];
        for (int w = 0; w < W; w++) {
            final int ww = w; res[w] = new WorkerResult();
            int cap = (int) (total / W + 1);
            res[w].lat = new long[cap]; if (isMixed) res[w].opsOf = new byte[cap];
            threads[w] = new Thread(() -> {
                WorkerResult r = res[ww];
                try {
                    start.await();
                    for (long j = ww; j < total; j += W) {
                        long i = j + offset; String op = sel.op(i); long[] p = params(op, i, n, isMixed);
                        long t0 = System.nanoTime();
                        long[] rr = runOp(ww, op, p);
                        long d = (System.nanoTime() - t0) / 1000;
                        if (rr[0] != EXPECTED.get(op)) { r.err = op + " i=" + i + ": rows " + rr[0] + " != " + EXPECTED.get(op); return; }
                        r.lat[r.count] = d; if (isMixed) r.opsOf[r.count] = (byte) opIndex(op); r.count++;
                        r.rows += rr[0]; r.hash += rr[1];
                    }
                    r.end = System.nanoTime();
                } catch (Exception e) { r.err = e.toString(); } finally { done.countDown(); }
            }, "w" + w);
            threads[w].start();
        }
        long[] snap = dbSnapshot(conns.get(0));
        mark("start", name, "ops", total, "workers", W, "warm", warm);
        double cpu0 = cpuSeconds();
        long t0 = System.nanoTime();
        start.countDown();
        done.await();
        long last = t0; for (WorkerResult r : res) last = Math.max(last, r.end);
        long elapsed = last - t0;
        double cpu1 = cpuSeconds();
        mark("end", name);
        Phase p = new Phase(); p.name = name; p.kind = "closed"; p.warm = warm; p.workers = W; p.offset = offset; p.elapsedNs = elapsed; p.appCpuS = cpu1 - cpu0;
        int tot = 0; for (WorkerResult r : res) { if (r.err != null) { p.errors++; phases.add(p); fail("phase " + name + ": " + r.err); } tot += r.count; p.rows += r.rows; p.hashSum += r.hash; }
        long[] all = new long[tot]; byte[] allOps = isMixed ? new byte[tot] : null; int k = 0;
        for (WorkerResult r : res) { System.arraycopy(r.lat, 0, all, k, r.count); if (isMixed) System.arraycopy(r.opsOf, 0, allOps, k, r.count); k += r.count; }
        summarize(p, all, allOps);
        p.opsPerS = p.ops / (elapsed / 1e9);
        finishDbSnapshot(conns.get(0), snap, p);
        phases.add(p); writeResults();
        return p;
    }

    // ---------- open loop ----------
    static Phase runOpen(String name, int W, long rt, double dur, long offset, Selector sel, boolean isMixed, long n) throws Exception {
        connect(W);
        long total = (long) (rt * dur);
        WorkerResult[] res = new WorkerResult[W];
        AtomicLong counter = new AtomicLong(-1);
        CountDownLatch start = new CountDownLatch(1), done = new CountDownLatch(W);
        long[] t0h = new long[1];
        double interval = 1e9 / rt;
        for (int w = 0; w < W; w++) {
            final int ww = w; res[w] = new WorkerResult();
            int cap = (int) (total / W + 16);
            res[w].lat = new long[cap]; if (isMixed) res[w].opsOf = new byte[cap];
            Thread t = new Thread(() -> {
                WorkerResult r = res[ww];
                try {
                    start.await();
                    while (true) {
                        long j = counter.incrementAndGet();
                        if (j >= total) break;
                        long sched = t0h[0] + (long) (j * interval);
                        long now = System.nanoTime();
                        if (sched > now) LockSupport.parkNanos(sched - now); else r.late++;
                        long i = j + offset; String op = sel.op(i); long[] p = params(op, i, n, isMixed);
                        long[] rr = runOp(ww, op, p);
                        long d = (System.nanoTime() - sched) / 1000;
                        if (rr[0] != EXPECTED.get(op)) { r.err = op + " i=" + i + ": rows " + rr[0] + " != " + EXPECTED.get(op); return; }
                        if (r.count == r.lat.length) { r.lat = Arrays.copyOf(r.lat, r.count * 2); if (isMixed) r.opsOf = Arrays.copyOf(r.opsOf, r.count * 2); }
                        r.lat[r.count] = d; if (isMixed) r.opsOf[r.count] = (byte) opIndex(op); r.count++;
                        r.rows += rr[0]; r.hash += rr[1];
                    }
                    r.end = System.nanoTime();
                } catch (Exception e) { r.err = e.toString(); } finally { done.countDown(); }
            }, "w" + w);
            t.start();
        }
        long[] snap = dbSnapshot(conns.get(0));
        mark("start", name, "ops", total, "workers", W, "rate", rt, "target_s", dur);
        double cpu0 = cpuSeconds();
        t0h[0] = System.nanoTime();
        start.countDown();
        done.await();
        long last = t0h[0]; for (WorkerResult r : res) last = Math.max(last, r.end);
        long elapsed = last - t0h[0];
        double cpu1 = cpuSeconds();
        mark("end", name);
        Phase p = new Phase(); p.name = name; p.kind = "open"; p.workers = W; p.rate = rt; p.targetS = dur; p.offset = offset; p.elapsedNs = elapsed; p.appCpuS = cpu1 - cpu0;
        int tot = 0; for (WorkerResult r : res) { if (r.err != null) { p.errors++; phases.add(p); fail("phase " + name + ": " + r.err); } tot += r.count; p.rows += r.rows; p.hashSum += r.hash; p.late += r.late; }
        long[] all = new long[tot]; byte[] allOps = isMixed ? new byte[tot] : null; int k = 0;
        for (WorkerResult r : res) { System.arraycopy(r.lat, 0, all, k, r.count); if (isMixed) System.arraycopy(r.opsOf, 0, allOps, k, r.count); k += r.count; }
        summarize(p, all, allOps);
        p.opsPerS = p.ops / (elapsed / 1e9);
        finishDbSnapshot(conns.get(0), snap, p);
        phases.add(p); writeResults();
        return p;
    }

    // ---------- validations ----------
    static void validate(String tag, long n, long expInvoices, long expReceipts, long expRevisions, long expLedger) throws SQLException {
        Connection c = conns.get(0);
        LinkedHashMap<String, Object> v = new LinkedHashMap<>();
        v.put("customer_hash", queryString(c, "SELECT coalesce(sum(hash_record_extended(c,2030)),0)::text FROM customer c"));
        v.put("invoice_hash", queryString(c, "SELECT coalesce(sum(hash_record_extended(i,2030)),0)::text FROM invoice i"));
        v.put("receipt_hash", queryString(c, "SELECT coalesce(sum(hash_record_extended(r,2030)),0)::text FROM receipt r"));
        v.put("ledger_hash", queryString(c, "SELECT coalesce(sum(hash_record_extended(l,2030)),0)::text FROM ledger l"));
        v.put("customers", queryLong(c, "SELECT count(*) FROM customer"));
        v.put("invoices", queryLong(c, "SELECT count(*) FROM invoice"));
        v.put("receipts", queryLong(c, "SELECT count(*) FROM receipt"));
        v.put("ledger_rows", queryLong(c, "SELECT count(*) FROM ledger"));
        v.put("revisions", queryLong(c, "SELECT coalesce(sum(revision),0) FROM customer"));
        v.put("balance_total", queryLong(c, "SELECT sum(balance) FROM customer"));
        v.put("ledger_delta_total", queryLong(c, "SELECT coalesce(sum(delta),0) FROM ledger"));
        v.put("unbalanced_tx", queryLong(c, "SELECT count(*) FROM (SELECT tx FROM ledger GROUP BY tx HAVING sum(delta)<>0 OR count(*)<>2) x"));
        v.put("unreconciled_accounts", queryLong(c, "SELECT count(*) FROM customer c LEFT JOIN (SELECT customer_id,sum(delta) d FROM ledger GROUP BY 1) l ON l.customer_id=c.id WHERE c.balance<>10000000+coalesce(l.d,0)"));
        v.put("receipts_mismatch", queryLong(c, "SELECT count(*) FROM receipt r JOIN invoice i ON i.id=r.invoice_id WHERE NOT i.paid OR i.cents<>r.cents"));
        v.put("paid_without_receipt", queryLong(c, "SELECT count(*) FROM invoice i WHERE i.paid AND NOT EXISTS(SELECT 1 FROM receipt r WHERE r.invoice_id=i.id)"));
        boolean ok = (long) v.get("customers") == n && (long) v.get("unbalanced_tx") == 0 && (long) v.get("unreconciled_accounts") == 0
            && (long) v.get("receipts_mismatch") == 0 && (long) v.get("paid_without_receipt") == 0 && (long) v.get("balance_total") == n * 10000000L
            && (long) v.get("ledger_delta_total") == 0 && (long) v.get("invoices") == expInvoices && (long) v.get("receipts") == expReceipts
            && (long) v.get("revisions") == expRevisions && (long) v.get("ledger_rows") == expLedger;
        String before = v.get("customer_hash") + "|" + v.get("ledger_hash");
        LinkedHashMap<String, Boolean> neg = new LinkedHashMap<>();
        long[] p = params("transfer", 0, n, false);
        neg.put("duplicate_key_rejected", sqlState(() -> runOp(0, "transfer", p), "23505"));
        neg.put("overdraft_rejected", sqlState(() -> runOp(0, "transfer", new long[]{p[0], p[1], 999999999L, 1000000000000L}), "23514"));
        boolean miss; try { miss = runOp(0, "transfer", new long[]{p[0], n + 1000000, 999999998L, 1})[0] == 0; } catch (SQLException e) { miss = false; }
        neg.put("missing_account_no_rows", miss);
        boolean idem; try { idem = runOp(0, "settle", new long[]{1})[0] == 0; } catch (SQLException e) { idem = false; }
        neg.put("settle_idempotent", idem);
        String after = queryString(c, "SELECT coalesce(sum(hash_record_extended(c,2030)),0)::text FROM customer c") + "|" + queryString(c, "SELECT coalesce(sum(hash_record_extended(l,2030)),0)::text FROM ledger l");
        neg.put("state_unchanged", before.equals(after));
        for (boolean b : neg.values()) if (!b) ok = false;
        StringBuilder b = new StringBuilder("{");
        for (Map.Entry<String, Object> e : v.entrySet()) Json.kv(b, e.getKey(), e.getValue());
        b.append(",\"expected\":{\"invoices\":").append(expInvoices).append(",\"receipts\":").append(expReceipts).append(",\"revisions\":").append(expRevisions).append(",\"ledger_rows\":").append(expLedger).append("}");
        b.append(",\"negative\":{"); boolean first = true;
        for (Map.Entry<String, Boolean> e : neg.entrySet()) { if (!first) b.append(','); first = false; b.append('"').append(e.getKey()).append("\":").append(e.getValue()); }
        b.append("},\"ok\":").append(ok).append("}");
        validations.put(tag, b.toString());
        writeResults();
        if (!ok) fail("validation " + tag + " failed: " + b);
    }
    interface SqlCall { void run() throws SQLException; }
    static boolean sqlState(SqlCall call, String state) {
        try { call.run(); return false; } catch (SQLException e) { return state.equals(e.getSQLState()); }
    }

    // ---------- scenarios ----------
    static void referencePhases(long n, boolean warm, long div) throws Exception {
        String pfx = warm ? "warm:" : "";
        runClosed(pfx + "profile", warm, 4, 40000 / div, 0, single("profile"), false, n);
        runClosed(pfx + "portfolio", warm, 4, 12000 / div, 0, single("portfolio"), false, n);
        runClosed(pfx + "report", warm, 4, 800 / div, 0, single("report"), false, n);
        runClosed(pfx + "issue", warm, 4, 6000 / div, 0, single("issue"), false, n);
        runClosed(pfx + "settle", warm, 4, 6000 / div, 0, single("settle"), false, n);
        runClosed(pfx + "transfer", warm, 4, 6000 / div, 0, single("transfer"), false, n);
        runClosed(pfx + "mixed", warm, 4, 30000 / div, 0, mixed(), true, n);
    }
    static void warmup() throws Exception {
        connect(4);
        recreateSchema();
        importCustomers(warm, true);
        referencePhases(warm, true, 10);
        recreateSchema();
    }
    static void modeReference() throws Exception {
        long n = scale;
        warmup();
        importCustomers(n, false);
        referencePhases(n, false, 1);
        validate("reference", n, 9000, 6000, 3000, 18000);
        connect(64);
        long offset = 30000;
        for (int W : new int[]{1, 4, 8, 16, 32, 64}) { runClosed("ramp:" + W, false, W, 30000, offset, mixed(), true, n); offset += 30000; }
        long[][] steps = {{10000, 8}, {25000, 2}, {40000, 2}, {55000, 2}, {70000, 2}, {90000, 2}};
        for (long[] st : steps) { Phase p = runOpen("open:" + st[0], 16, st[0], st[1], offset, mixed(), true, n); offset += p.ops; }
        validate("final", n, 91000, 6000, 85000, 182000);
    }
    static void modeConfirm() throws Exception {
        long n = scale, r = rate;
        warmup();
        importCustomers(n, false);
        connect(16);
        for (String op : new String[]{"profile", "portfolio", "report", "issue", "settle", "transfer"}) runOpen("iso:" + op, 16, 10000, 1, 0, single(op), false, n);
        runOpen("iso:mixed", 16, 10000, 5, 0, mixed(), true, n);
        if (r > 0) runOpen("confirm:" + r, 16, r, 30, 50000, mixed(), true, n);
        validate("final", n, 15000 + 3 * r, 10000, 5000 + 3 * r, 30000 + 6 * r);
    }

    public static void main(String[] args) throws Exception {
        for (int i = 0; i + 1 < args.length; i += 2) {
            switch (args[i]) {
                case "--dsn": dsn = args[i + 1]; break;
                case "--sqldir": sqlDir = args[i + 1]; break;
                case "--scale": scale = Long.parseLong(args[i + 1]); break;
                case "--mode": mode = args[i + 1]; break;
                case "--rate": rate = Long.parseLong(args[i + 1]); break;
                case "--out": out = args[i + 1]; break;
                case "--warm": warm = Long.parseLong(args[i + 1]); break;
            }
        }
        runtimeDesc = System.getProperty("java.vm.name") + " " + System.getProperty("java.runtime.version") + " (" + System.getProperty("java.vendor") + ") " + System.getProperty("os.name") + "/" + System.getProperty("os.arch");
        driverDesc = "pgJDBC " + org.postgresql.Driver.getVersion();
        started = java.time.OffsetDateTime.now().toString();
        loadSQL();
        connect(1);
        serverDesc = queryString(conns.get(0), "SELECT version()");
        switch (mode) {
            case "reference": modeReference(); break;
            case "confirm": modeConfirm(); break;
            default: fail("unknown mode " + mode);
        }
        mark("done", "");
        writeResults();
        System.exit(0);
    }
}
