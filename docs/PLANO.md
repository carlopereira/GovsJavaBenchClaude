# Protocolo definido antes das medições

1. Registrar hardware, SO, runtimes estáveis, drivers e PostgreSQL. Compilar antes do teste. Usar um cluster descartável local, em loopback, dados em disco, UTF-8, locale C, 512 MiB de shared_buffers, fsync, full_page_writes e synchronous_commit ligados. Desligar autovacuum só no cluster curto e executar ANALYZE controlado. Sem afinidade, limites manuais de heap ou ajuste exclusivo para uma linguagem.
2. Validar primeiro em escala reduzida. Para cada escala, quatro pares em ordem Java/Go, Go/Java, Java/Go, Go/Java. Processo novo por amostra. Aquecer cada processo com todas as fases em 20 mil clientes e recriar o esquema. Não limpar o cache do SO. Aguardar término e verificar a aplicação antes da próxima. Uma conexão por trabalhador. Usar quatro na referência, uma na importação e expandir depois para o teste de carga. Isolar cada fase com barreiras.
3. Gerar cadastro determinístico no cliente, transmitir via COPY texto em uma transação, incluindo geração e commit no tempo. Analisar e fazer checkpoint fora da medição. Executar na ordem abaixo, conservando estado dentro da amostra.

|Fase|Operações por amostra|Contrato|
|---|---:|---|
|Perfil|40.000|Ler e consumir projeção do cadastro por ID|
|Carteira|12.000|Buscar 20 clientes de uma empresa por índice composto e cursor|
|Relatório|800|Agregar risco e crédito de 1.000 cadastros|
|Emissão|6.000|Inserir título com vencimento e valor determinísticos|
|Baixa|6.000|Liquidar uma vez e registrar recebimento atomicamente|
|Transferência|6.000|Bloqueio ordenado, dois saldos e dois lançamentos em transação atômica|
|Misto|30.000|50% perfil, 20% carteira, 10% emissão, 10% transferência, 10% atualização cadastral|

4. Usar semente 2030. Para índice global i a partir de zero, cliente = 1 + (2030 + 104729 × i) mod N. Distribuir i pelo resto da divisão por 4. Preservar a sequência de parâmetros e consumir todas as linhas em ambas as implementações. Usar SQL preparado e commits automáticos por operação. Não incluir preparação das sessões, estatísticas ou validação nos tempos. Cronometrar até a última resposta, calcular percentis por posto superior. COPY é uma única observação por rodada, sem percentis de linhas.
5. Medir CPU e RSS do processo separadamente do PostgreSQL. Medir deltas de blocos e WAL do banco e contadores cumulativos de disco do host, separando leitura e escrita. Evitar atribuir cache do SO ou I/O de terceiros ao banco. Registrar janela e detalhar limitações das fases breves.
6. Conferir invariantes e assinaturas por par e entre rodadas. Preservar JSON com tempos, histogramas ou quantis, ordem e contexto. Comparar medianas por linguagem, extremos e consistência por par. Abaixo de 5% ou com direção instável, descrever como inconclusivo para decisão. Sem alegar significância estatística. Não combinar importação e transações em uma única pontuação.
7. Na mesma execução, depois das validações de referência, aplicar [o protocolo de custo e capacidade](CUSTO.md). Usar as mesmas sequências, avançando o índice e conservando estado dentro de cada processo. Armazenar os resultados das fases de concorrência e demanda separadamente. Reconciliar novamente todos os lançamentos e validar o estado final. Seguir com os dois pares complementares, a análise de sensibilidade e o relatório interativo.
8. Próxima etapa de produção, fora desta aferição local, envolve obter distribuição real de operações e SLA, implantar binários Linux ARM64 em tarefas Fargate alternadas com reservas testadas com RDS restaurado do mesmo snapshot, testar 1/4/16/64 sessões, cache quente e frio em separado e carga aberta por pelo menos 30 min por patamar. Repetir no mínimo 10 pares, incluir p99 com filas, GC, falhas, contenção de contas, backup, failover e CloudWatch ReadIOPS/WriteIOPS. Dimensionar pelo menor parque que sustente pico e SLA com folga acordada. Comparar a projeção com os valores efetivamente faturados por milhão de operações atendidas.
