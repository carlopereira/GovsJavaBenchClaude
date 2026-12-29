# Protocolo de execução registrado antes das medições (29/12/2026)

Replicação independente do experimento descrito em PRD.md, PLANO.md, CONTRATO.md e CUSTO.md. Os resultados do experimento original **não foram consultados** até o fim desta análise.

## Ambiente
- MacBook Pro, Apple M3 Pro, 11 núcleos (5 desempenho + 6 eficiência), 18 GiB RAM, SSD Apple Fabric APFS, macOS 27.2.1 (arm64).
- Alimentação: iniciou na bateria durante a instalação; **ligado à tomada antes de qualquer medição**. Sem afinidade de CPU, sem limites de heap, sem flags de GC.
- OpenJDK Zulu 27.0.1.1+4 (tarball Azul), pgJDBC 42.7.15 (Maven Central), Go 1.27.5 (Homebrew), pgx v5.14.1, PostgreSQL 17.12 (Homebrew), cluster descartável em `pgdata/cluster`, loopback TCP porta 54329.
- PostgreSQL: UTF-8, locale C, shared_buffers=512MB, fsync=on, synchronous_commit=on, full_page_writes=on, autovacuum=off (ANALYZE controlado), demais padrões. Igual para as duas linguagens.
- Java: `java -cp` sem flags (G1 padrão, heap padrão = 1/4 da RAM). JDBC: `currentSchema=workload&prepareThreshold=1` (prepara no servidor na primeira execução, como o pgx). Go: `go build` padrão, `pgx.Connect` padrão (cache de statements preparados).

## Hipóteses (antes de medir)
H1. A importação por COPY texto é dominada pelo PostgreSQL; a diferença entre linguagens fica abaixo de 20%.
H2. Em malha fechada com 4 conexões, as duas pilhas ficam dentro de 10% em vazão nas fases de referência, porque o custo por operação está majoritariamente no banco (caminho até o commit com fsync).
H3. O Go usa menos CPU de aplicação por operação e muito menos RSS (dezenas de MiB contra >100 MiB da JVM).
H4. O p99 do Java é maior nas primeiras fases por JIT/GC, mas converge nas fases abertas longas.
H5. A capacidade aprovada em malha aberta (p99 < 100 ms, ≥99% da oferta) é limitada pelo PostgreSQL e será igual ou muito próxima para as duas pilhas.
H6. O custo projetado por milhão é dominado pelo RDS; a diferença entre pilhas no Fargate é pequena em dinheiro absoluto.

## Critérios de exclusão / invalidação
- Qualquer erro SQL, contagem de linhas diferente da esperada, divergência de hash entre linguagens ou entre repetições, falha de reconciliação (saldo por conta, partidas, recebimentos) invalida a amostra inteira.
- Uma amostra só é refeita se falhar por causa externa documentada (ex.: processo interrompido); nunca para "melhorar" números.
- Diferenças de mediana abaixo de 5% ou com direção instável entre pares são descritas como inconclusivas.

## Congelamento
Checksums SHA-256 das fontes, binários e configuração em `results/frozen_checksums.txt`. Código e parâmetros não mudam durante as medições.

## Ordem de execução
Escala 100 mil: pares Java/Go, Go/Java, Java/Go, Go/Java. Escala 1 milhão: idem. Em seguida, confirmação em 1 milhão na maior taxa aberta aprovada em sequência pelas duas pilhas: Java, Go, Go, Java (fases isoladas a 10 mil op/s por 1 s, misto 5 s a 10 mil op/s, misto 30 s na taxa comum).
