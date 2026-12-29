#!/usr/bin/env python3
"""Builds the offline infographic (relatorio/infografico.html) from results/*.json.
All computations that depend on the editable p99 limit run in the page itself (vanilla JS, no CDN)."""
import json, os, glob, statistics, re, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")
OUT_DIR = os.path.join(ROOT, "relatorio")
OPEN_STEPS = [10000, 25000, 40000, 55000, 70000, 90000]
REF_PHASES = ["profile", "portfolio", "report", "issue", "settle", "transfer", "mixed"]
PT = {"import": "Importação (COPY)", "profile": "Perfil", "portfolio": "Carteira", "report": "Relatório", "issue": "Emissão",
      "settle": "Baixa", "transfer": "Transferência", "edit": "Atualização cadastral", "mixed": "Misto"}


def load_runs():
    runs = []
    for f in sorted(glob.glob(os.path.join(RESULTS, "ref_*.json")) + glob.glob(os.path.join(RESULTS, "confirm_*.json"))):
        if f.endswith(".app.json"):
            continue
        with open(f) as fh:
            d = json.load(fh)
        m = re.match(r"(ref|confirm)_(\d+)_(?:p)?(\d+)_(java|go)", os.path.basename(f))
        d["label"] = os.path.basename(f)[:-5]
        d["kind"] = m.group(1)
        d["scale"] = int(m.group(2))
        d["pair"] = int(m.group(3))
        d["lang"] = m.group(4)
        for p in d.get("phases", []):
            p.pop("by_op_raw", None)
        runs.append(d)
    return runs


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def phase(run, name):
    return next((p for p in run.get("phases", []) if p["name"] == name), None)


def summarize(runs, env, prices):
    """Python-side summary used for the written analysis and for the console."""
    S = {"scales": {}}
    for scale in sorted({r["scale"] for r in runs if r["kind"] == "ref"}):
        sc = {"java": {}, "go": {}, "pairs": {}}
        for lang in ("java", "go"):
            rs = [r for r in runs if r["kind"] == "ref" and r["scale"] == scale and r["lang"] == lang and not r.get("error")]
            sc[lang]["n"] = len(rs)
            for ph in ["import"] + REF_PHASES + [f"ramp:{w}" for w in (1, 4, 8, 16, 32, 64)] + [f"open:{r}" for r in OPEN_STEPS]:
                ps = [phase(r, ph) for r in rs]
                ps = [p for p in ps if p]
                if not ps:
                    continue
                sc[lang][ph] = {
                    "ops_per_s": med([p["ops_per_s"] for p in ps]),
                    "elapsed_s": med([p["elapsed_ns"] / 1e9 for p in ps]),
                    "p50": med([p["p50_us"] for p in ps]), "p95": med([p["p95_us"] for p in ps]), "p99": med([p["p99_us"] for p in ps]),
                    "p99_all": [p["p99_us"] for p in ps], "ops_all": [p["ops_per_s"] for p in ps],
                    "max": med([p["max_us"] for p in ps]), "mean": med([p["mean_us"] for p in ps]),
                    "app_cpu_per_op_us": med([p["ext"]["app_cpu_s"] / p["ops"] * 1e6 for p in ps if p.get("ext")]),
                    "pg_cpu_per_op_us": med([p["ext"]["pg_cpu_s"] / p["ops"] * 1e6 for p in ps if p.get("ext")]),
                    "rss_peak_mib": max([p["ext"]["app_rss_peak"] / 2**20 for p in ps if p.get("ext")] or [0]),
                    "wal_per_op": med([p["wal_bytes"] / p["ops"] for p in ps]),
                    "slow": sum(p["slow_ge_100ms"] for p in ps),
                    "hash_sums": sorted({p["hash_sum"] for p in ps}),
                }
            sc[lang]["approved"] = {}
            for rate in OPEN_STEPS:
                ps = [phase(r, f"open:{rate}") for r in rs]
                sc[lang]["approved"][rate] = bool(ps) and all(p and p["errors"] == 0 and p["p99_us"] < 100000 and p["ops_per_s"] >= 0.99 * rate for p in ps)
        S["scales"][scale] = sc
    return S


def analysis_blocks(S, runs):
    """Written analysis; numbers come from the summary so they are traceable to the JSON."""
    blocks = []
    for scale, sc in S["scales"].items():
        j, g = sc["java"], sc["go"]
        if "import" not in j or "import" not in g:
            continue
        def pct(a, b):
            return (b / a - 1) * 100
        label = "100 mil" if scale == 100000 else "1 milhão"
        imp = pct(j["import"]["elapsed_s"], g["import"]["elapsed_s"])
        mixed = pct(j["mixed"]["ops_per_s"], g["mixed"]["ops_per_s"])
        p99m = pct(j["mixed"]["p99"], g["mixed"]["p99"])
        best = {}
        for lang in ("java", "go"):
            best[lang] = max((sc[lang][f"ramp:{w}"]["ops_per_s"], w) for w in (1, 4, 8, 16, 32, 64) if f"ramp:{w}" in sc[lang])
        appr = {lang: [r for r in OPEN_STEPS if sc[lang]["approved"][r]] for lang in ("java", "go")}
        cpu = pct(j["open:10000"]["app_cpu_per_op_us"], g["open:10000"]["app_cpu_per_op_us"]) if "open:10000" in j and "open:10000" in g else None
        rss = (j["open:10000"]["rss_peak_mib"], g["open:10000"]["rss_peak_mib"]) if "open:10000" in j else (0, 0)
        blocks.append({"scale": scale, "label": label, "import_pct": imp, "mixed_pct": mixed, "p99_mixed_pct": p99m, "best": best,
                       "approved": appr, "cpu_pct": cpu, "rss": rss,
                       "import_s": (j["import"]["elapsed_s"], g["import"]["elapsed_s"]),
                       "mixed_ops": (j["mixed"]["ops_per_s"], g["mixed"]["ops_per_s"]),
                       "mixed_p99": (j["mixed"]["p99"], g["mixed"]["p99"])})
    return blocks


def cost(prices, cpu_per_op, rss_bytes, pg_per_op, rate, factor=1.0, occ=0.7, avg=0.5):
    """Same model as the page (JS): smallest Fargate ARM64 task and db.m7g class."""
    fg = prices["fargate_arm64"]
    out = {}
    for lang in ("java", "go"):
        vc = cpu_per_op[lang] * rate * factor / occ
        gb = rss_bytes[lang] / 2**30 / occ
        best = None
        for t in fg["task_sizes"]:
            for g in t["gb"]:
                if t["vcpu"] >= vc and g >= gb:
                    pr = t["vcpu"] * fg["vcpu_hour"] + g * fg["gb_hour"]
                    if best is None or pr < best[2]:
                        best = (t["vcpu"], g, pr)
        out[lang] = {"vcpu_needed": vc, "gb_needed": gb, "task": best}
    rds = prices["rds_postgresql_single_az"]
    dbv = max(pg_per_op.values()) * rate * factor / occ
    cls = next((c for c in rds["classes"] if c["vcpu"] >= dbv), None)
    db_hour = cls["hour"] + rds["storage_gb"] * rds["gp3_gb_month"] / rds["hours_per_month"]
    for lang in ("java", "go"):
        hourly = out[lang]["task"][2] + db_hour
        out[lang]["per_million"] = 1e6 * hourly / (3600 * rate * avg)
        out[lang]["db_share"] = db_hour / hourly
    out["db"] = {"class": cls["class"], "vcpu_needed": dbv, "hour": db_hour}
    out["diff_pct"] = (out["go"]["per_million"] / out["java"]["per_million"] - 1) * 100
    return out


def conclusion_html(S, runs, prices):
    """Final written assessment (fixed p99 limit of 100 ms, factor 1, occupancy 70%, average 50% of peak)."""
    sc1, sc2 = S["scales"].get(100000), S["scales"].get(1000000)
    def c10(sc, rate=10000):
        n = f"open:{rate}"
        return cost(prices, {l: sc[l][n]["app_cpu_per_op_us"] / 1e6 for l in ("java", "go")}, {l: sc[l][n]["rss_peak_mib"] * 2**20 for l in ("java", "go")}, {l: sc[l][n]["pg_cpu_per_op_us"] / 1e6 for l in ("java", "go")}, rate)
    k1, k2 = c10(sc1), c10(sc2)
    k1b, k2b = c10(sc1, 70000), c10(sc2, 55000)
    conf = [r for r in runs if r["kind"] == "confirm"]
    confp = {r["label"]: next(p for p in r["phases"] if p["name"].startswith("confirm:")) for r in conf}
    def f(x, d=0):
        return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    html = []
    html.append("<h3>Veredito</h3>")
    html.append(f"<p><b>Desempenho.</b> Nas operações de negócio as duas pilhas são praticamente equivalentes: com 4 conexões, a vazão mediana do misto ficou em {f(sc1['java']['mixed']['ops_per_s'])} (Java) contra {f(sc1['go']['mixed']['ops_per_s'])} op/s (Go) em 100 mil e {f(sc2['java']['mixed']['ops_per_s'])} contra {f(sc2['go']['mixed']['ops_per_s'])} op/s em 1 milhão. Em 1 milhão, seis das sete fases ficaram dentro de ±5% (Relatório, +5,7% para o Go, foi a exceção) e só em Perfil a direção se repetiu nos quatro pares (Java à frente por 1,2% na mediana). Em 100 mil, o misto foi a única fase com diferença acima de 5% e a mesma direção nos quatro pares (Go {f(sc1['go']['mixed']['ops_per_s'] / sc1['java']['mixed']['ops_per_s'] * 100 - 100, 1)}%); em 1 milhão ela caiu para {f(sc2['go']['mixed']['ops_per_s'] / sc2['java']['mixed']['ops_per_s'] * 100 - 100, 1)}% e perdeu a consistência. Emissão em 100 mil (Go +16,8% na mediana) alternou de sinal entre os pares e é inconclusiva. O gargalo é o PostgreSQL: a CPU do banco por operação ({f(sc2['java']['open:10000']['pg_cpu_per_op_us'], 0)} a {f(sc2['java']['report']['pg_cpu_per_op_us'], 0)} µs conforme a operação) supera a CPU de qualquer um dos clientes.</p>")
    html.append(f"<p><b>Importação.</b> Em 100 mil o Go foi {f(abs(sc1['go']['import']['elapsed_s'] / sc1['java']['import']['elapsed_s'] * 100 - 100), 1)}% mais rápido na mediana; em 1 milhão o Java foi mais rápido ({f(sc2['java']['import']['elapsed_s'], 2)} s contra {f(sc2['go']['import']['elapsed_s'], 2)} s, Go +{f(sc2['go']['import']['elapsed_s'] / sc2['java']['import']['elapsed_s'] * 100 - 100, 1)}%). Nas duas escalas o sinal alternou entre os pares (em 1 milhão, dois pares para cada lado), portanto a importação é <b>inconclusiva</b> para decisão. O cliente Go gastou cerca do dobro de CPU por linha na geração do texto do COPY ({f(sc2['go']['import']['app_cpu_per_op_us'], 2)} contra {f(sc2['java']['import']['app_cpu_per_op_us'], 2)} µs por linha), o que aponta para a formatação por fmt.Appendf como custo evitável da implementação; o tempo total, porém, é dominado pela escrita no PostgreSQL ({f(sc2['java']['import']['pg_cpu_per_op_us'], 1)} µs de CPU de banco por linha).</p>")
    html.append(f"<p><b>Capacidade com p99 &lt; 100 ms.</b> Em 100 mil as duas pilhas aprovaram até 70 mil op/s e reprovaram 90 mil. Em 1 milhão as duas aprovaram até 55 mil op/s e reprovaram 70 mil, isto é, o limite é o mesmo para as duas e é definido pelo banco e pela máquina, não pelo cliente. A latência mediana em malha aberta foi maior no Java a taxas baixas (p50 de {f(sc2['java']['open:10000']['p50'])} µs contra {f(sc2['go']['open:10000']['p50'])} µs a 10 mil op/s) por uma razão de runtime, não de banco: em medição separada nesta máquina, LockSupport.parkNanos(1 ms) acordou em mediana após 1,52 ms e time.Sleep(1 ms) após 1,28 ms; o atraso do temporizador entra na latência, como manda o contrato, e desaparece conforme a taxa sobe e os trabalhadores passam a despachar sem dormir.</p>")
    j1, j4, g2, g3 = confp["confirm_1000000_1_java"], confp["confirm_1000000_4_java"], confp["confirm_1000000_2_go"], confp["confirm_1000000_3_go"]
    html.append(f"<p><b>Confirmação de 30 s a 55 mil op/s (1 milhão).</b> Java confirmou nas duas repetições (p99 de {f(j1['p99_us'] / 1000, 1)} ms e {f(j4['p99_us'] / 1000, 1)} ms, máximo de {f(j1['max_us'] / 1000, 1)} ms, nenhuma resposta acima de 100 ms). Go aprovou a primeira repetição (p99 {f(g2['p99_us'] / 1000, 1)} ms) e reprovou a segunda: p99 de {f(g3['p99_us'] / 1000)} ms, {f(g3['slow_ge_100ms'])} respostas acima de 100 ms, com vazão de 100%. As quatro janelas geraram os mesmos 804 MiB de WAL e escreveram cerca de 265 MiB/s no disco; com max_wal_size de 1 GB, o PostgreSQL executou checkpoints disparados por volume dentro de cada janela. O travamento ocorreu em uma janela de quatro e não se repetiu na outra repetição Go nem nas duas de Java; a causa não foi identificada (o cluster não registrava checkpoints). Pelo protocolo, 55 mil op/s fica <b>confirmado para Java e não confirmado para Go</b>; o resultado sinaliza sensibilidade a pausas de I/O nessa taxa, não uma diferença estrutural de linguagem, e deve ser retestado em janelas mais longas antes de qualquer conclusão.</p>")
    html.append(f"<p><b>Recursos.</b> O Go usou entre {f(sc2['go']['open:10000']['app_cpu_per_op_us'] / sc2['java']['open:10000']['app_cpu_per_op_us'] * 100 - 100)}% e {f(sc2['go']['transfer']['app_cpu_per_op_us'] / sc2['java']['transfer']['app_cpu_per_op_us'] * 100 - 100)}% mais CPU de aplicação por operação do que o Java nas fases de referência e abertas, com direção repetida nos quatro pares e nas duas escalas; a hipótese H3 (Go com menos CPU) foi <b>refutada</b> nesta implementação com pgx. Em memória a hipótese se confirmou: pico de RSS de {f(sc2['go']['open:10000']['rss_peak_mib'])} MiB (Go) contra {f(sc2['java']['open:10000']['rss_peak_mib'])} MiB (Java, heap padrão sem limite).</p>")
    html.append(f"<p><b>Custo projetado.</b> No cenário inicial (10 mil op/s de pico, 50% em média, fator 1, ocupação 70%) o modelo dimensiona Java em {k2['java']['task'][0]} vCPU/{k2['java']['task'][1]} GB e Go em {k2['go']['task'][0]} vCPU/{k2['go']['task'][1]} GB, com o mesmo RDS {k2['db']['class']} (piso comum): US$ {f(k2['java']['per_million'], 4)} por milhão para Java e US$ {f(k2['go']['per_million'], 4)} para Go em 1 milhão (diferença {'+' if k2['diff_pct'] >= 0 else ''}{f(k2['diff_pct'], 1)}%, base Java; o mesmo valor em 100 mil), com o banco respondendo por {f(k2['java']['db_share'] * 100)}% do total da pilha Java. Essa diferença é artefato de arredondamento: o Java precisa de {f(k2['java']['vcpu_needed'], 3)} vCPU e fica logo abaixo do degrau de 0,5 vCPU, enquanto o Go precisa de {f(k2['go']['vcpu_needed'], 3)} vCPU e sobe para 1 vCPU; uma variação de 1% na CPU medida inverte o resultado, como mostra a tabela por par. Nos maiores degraus comuns (70 mil op/s em 100 mil e 55 mil op/s em 1 milhão) as duas pilhas caem na mesma tarefa e no mesmo RDS: US$ {f(k1b['java']['per_million'], 4)} e US$ {f(k2b['java']['per_million'], 4)} por milhão, diferença de 0,0%. <b>Conclusão de custo:</b> para o mesmo tráfego aprovado não há economia projetada ao trocar Java por Go; a única diferença que aparece (+11,9% contra o Go a 10 mil op/s) vem da quantização das tarefas Fargate e do fato de o cliente Go ter gasto mais CPU por operação, enquanto a memória adicional da JVM não chegou a mudar o degrau de reserva. A análise de sensibilidade mostra que o fator CPU local → vCPU move as duas pilhas juntas e que o RDS domina o preço em todos os cenários.</p>")
    html.append("<h3>Hipóteses registradas antes de medir</h3><ul>")
    html.append(f"<li><b>H1</b> (importação dentro de 20%): confirmada; diferença de medianas de {f(sc2['go']['import']['elapsed_s'] / sc2['java']['import']['elapsed_s'] * 100 - 100, 1)}% no máximo, com sinal instável entre pares.</li>")
    html.append("<li><b>H2</b> (fases de referência dentro de 10%): confirmada, com exceção pontual de Emissão em 100 mil (Go +16,8%, sem repetição em 1 milhão) e Baixa em 1 milhão (Go −10,8%).</li>")
    html.append("<li><b>H3</b> (Go com menos CPU e muito menos RSS): metade refutada (CPU maior no Go, +8% a +50% conforme a fase), metade confirmada (RSS 3 a 6 vezes menor).</li>")
    html.append("<li><b>H4</b> (p99 do Java maior no início, convergindo depois): não confirmada; o p99 de referência foi equivalente, e em malha aberta a diferença de latência do Java veio do temporizador, não de JIT ou GC.</li>")
    html.append("<li><b>H5</b> (capacidade aprovada igual, limitada pelo banco): confirmada na triagem (70 mil em 100 mil, 55 mil em 1 milhão para as duas); na janela de 30 s só o Java confirmou.</li>")
    html.append("<li><b>H6</b> (custo dominado pelo RDS, diferença pequena): confirmada; o banco é 79% a 88% do custo no cenário inicial e a diferença entre pilhas é zero nos degraus comuns ou +11,9% contra o Go por arredondamento a 10 mil op/s.</li></ul>")
    html.append("<h3>Observações de auditoria</h3><ul>")
    html.append("<li>Todas as 20 execuções válidas terminaram sem erro; as somas de assinatura de cada fase e os hashes das tabelas foram idênticos entre Java e Go e entre repetições em todas as 73 combinações de escala e fase (results/consistency.json).</li>")
    html.append("<li>O par 3 de 1 milhão foi invalidado e refeito por interferência externa documentada (capturas de tela do próprio relatório executadas na mesma máquina durante a medição); os arquivos originais estão em results/invalidated. A confirmação feita antes dessa refeitura, a 40 mil op/s, está preservada em results/confirm_40000_superseded (as quatro janelas aprovaram).</li>")
    html.append("<li>Diferenças abaixo de 5% ou com direção instável entre pares foram descritas como inconclusivas; nenhuma alegação estatística é feita com quatro pares.</li></ul>")
    return "".join(html)


def build():
    runs = load_runs()
    with open(os.path.join(RESULTS, "environment.json")) as f:
        env = json.load(f)
    with open(os.path.join(RESULTS, "aws_prices.json")) as f:
        prices = json.load(f)
    summary_file = os.path.join(RESULTS, "summary.json")
    summary = json.load(open(summary_file)) if os.path.exists(summary_file) else {}
    protocol = open(os.path.join(ROOT, "docs", "PROTOCOLO-EXECUCAO.md"), encoding="utf-8").read()
    S = summarize(runs, env, prices)
    blocks = analysis_blocks(S, runs)
    cons_file = os.path.join(RESULTS, "consistency.json")
    consistency = json.load(open(cons_file)) if os.path.exists(cons_file) else {}
    data = {"env": env, "prices": prices, "runs": runs, "summary": summary, "protocol": protocol, "generated": datetime.datetime.now().astimezone().isoformat(),
            "analysis": blocks, "pt": PT, "open_steps": OPEN_STEPS, "consistency": consistency, "conclusion": conclusion_html(S, runs, prices)}
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(ROOT, "orchestrator", "template.html"), encoding="utf-8") as f:
        tpl = f.read()
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = tpl.replace("/*__DATA__*/null", payload)
    out = os.path.join(OUT_DIR, "infografico.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(OUT_DIR, "dados.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", out, len(html) // 1024, "KiB")
    print(json.dumps(blocks, indent=1, ensure_ascii=False, default=str))
    return S


if __name__ == "__main__":
    build()
