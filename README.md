# Benchmark Java (pgJDBC) × Go (pgx) sobre PostgreSQL 17 — replicação independente

Replicação do experimento descrito em `docs/` (PRD, PLANO, CONTRATO, CUSTO, PROMPT), executada em 29/12/2026 sem consultar os resultados originais.
Resultado principal: **`relatorio/infografico.html`** (página offline, em português, com seletor de escala, limite de p99 editável e exportação das evidências).

## Estrutura
- `docs/PROTOCOLO-EXECUCAO.md` — protocolo, hipóteses, ambiente e critérios registrados **antes** das medições.
- `java-app/Bench.java` — cliente Java (pgJDBC 42.7.15), sem frameworks. `go-app/main.go` — cliente Go (pgx v5.14.1). Mesma lógica, mesmo SQL (`sql/`).
- `orchestrator/bench.py` — executa os processos um por vez na ordem de pares, mede CPU/RSS de fora (libproc) e I/O do host (ioreg), grava um JSON por processo em `results/`.
- `orchestrator/report.py` + `template.html` — geram o infográfico a partir de `results/`.
- `results/` — evidências: `ref_<escala>_p<par>_<linguagem>.json`, `confirm_1000000_<n>_<linguagem>.json`, `environment.json`, `aws_prices.json` (fontes e SKUs), `summary.json`, `consistency.json`, `frozen_checksums.txt`, `orchestrator.log`, `invalidated/` (par refeito, com justificativa) e `confirm_40000_superseded/`.
- `toolchain/` — JDK Zulu 27.0.1.1+4 (tarball), jar do pgJDBC, binário Go compilado. `pgdata/cluster` — cluster PostgreSQL 17.12 descartável (porta 54329).

## Como reproduzir
```bash
brew install go postgresql@17                       # Go 1.27.5, PostgreSQL 17.12
# JDK: tarball zulu27.30.201-ca-jdk27.0.1.1-macosx_aarch64 extraído em toolchain/jdk
# pgJDBC: toolchain/lib/postgresql-42.7.15.jar (Maven Central)
/opt/homebrew/opt/postgresql@17/bin/pg_ctl -D pgdata/cluster -l pgdata/pg.log start
toolchain/jdk/Contents/Home/bin/javac --release 27 -d toolchain/bench-java -cp toolchain/lib/postgresql-42.7.15.jar java-app/Bench.java
(cd go-app && /opt/homebrew/opt/go/bin/go build -o ../toolchain/bench-go .)
python3 orchestrator/bench.py --scales 100000,1000000 --pairs 4   # ~25 min; retoma de onde parou
python3 orchestrator/report.py                                      # gera relatorio/infografico.html
```
Para um teste rápido: `python3 orchestrator/bench.py --smoke`.

## Regras seguidas
Código e parâmetros congelados antes de medir (`results/frozen_checksums.txt`); uma aplicação por vez; aquecimento com 20 mil cadastros em cada processo; esquema recriado por amostra; validação de assinaturas, cardinalidades, reconciliação de saldos, partidas, recebimentos, idempotência e testes negativos em todos os processos; nenhum recurso pago criado; máquina ligada à tomada durante as medições.

## Publicação como web app (Apps Script)
Mesmo padrão do Dora Watch / Code Metrics e do Incidentes 2026: web app do Apps Script restrito a `@contaazul.com` (`access: DOMAIN`, `executeAs: USER_DEPLOYING`), que serve o infográfico e registra cada acesso numa planilha privada do Drive do Carlos.
```bash
export PATH="$(ls -d ~/.nvm/versions/node/*/bin | sort -V | tail -1):$PATH"   # clasp (login já feito pelo Carlos)
node orchestrator/publish.mjs           # só monta appsscript/index.html.html (scripts em base64 para o HtmlService)
node orchestrator/publish.mjs --push    # monta, clasp push e nova versão na mesma implantação (URL fixa)
```
- Projeto Apps Script "Benchmark Java × Go (Claude)": scriptId em `appsscript/.clasp.json`; implantação e URL em `appsscript/deploy.json`.
- Registro de acessos: planilha "Benchmark Java × Go (Claude) - acessos" (id em `CFG.LOG_SHEET_ID` de `appsscript/code.gs.js`), aba `Acessos` com Data/hora, E-mail, Evento, Detalhe. Eventos: `abertura` (a cada carregamento), `escala` (troca de escala) e `exportou` (JSON/CSV). Falha no registro nunca derruba a página.
- Passo manual, uma vez: o Carlos abre a URL (ou roda `testarRegistro` no editor) para autorizar os escopos de e-mail e planilha.
- Rollback: `cd appsscript && clasp deploy -i <deploymentId> -V <versão anterior>`.
