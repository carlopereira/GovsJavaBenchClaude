# Contrato de dados para reprodução independente

Use os arquivos sql/schema.sql e sql/operations.sql sem mudar a estrutura das consultas. Os blocos começam com dois hífens seguidos do nome da operação. As marcações $1, $2 etc. indicam parâmetros inteiros de 64 bits em ordem. Para JDBC, substitua cada marcação por ?. As sessões usam search_path=workload, UTF-8 e commit automático. Na preparação de cada execução use o esquema descartável, um checkpoint inicial e um novo checkpoint após analisar a tabela carregada.

## Dados da importação

Para cada inteiro i de 1 a N, gere uma linha na ordem física de customer. A notação abaixo usa % para resto, + entre strings para concatenação e inteiros decimais sem preenchimento. Datas podem usar dias de um ou dois dígitos. Envie grupos de 256 linhas por um único fluxo COPY texto, com tabulações, LF e UTF-8.

|Campos|Valores na mesma ordem|
|---|---|
|id, tenant, name|i, i%100, "Cliente "+i|
|email, document, phone|"c"+i+"@erp.test", "DOC"+i, "5511"+(10000000+i)|
|city, state, postcode|"Cidade "+(i%300), SP se par ou SC se ímpar, 10000000+i|
|street, house_no, country|"Rua "+(i%900), i%500, BR|
|birth, registered|dia 1+i%28 de maio de 1985 e de março de 2025|
|status, segment, consent|pending se i%7=0 ou active, "S"+(i%13), verdadeiro se par|
|currency, credit_cents, balance|BRL, 50000+i%800000, 10000000|
|risk, rating, branch|i%10, (i%900)+0,25, i%60|
|account, plan, manager|"AC"+i, "P"+(i%4), i%95|
|employees, revenue|i%1200, i×103|
|metadata, note|objeto JSON com a chave channel e o número i%5, "Cadastro sintético "+i|
|revision, active|0, verdadeiro se i%7 for diferente de 0|

## Sequência de transações

Reinicie o índice i em zero por fase. A conexão w processa i = w, w+4, w+8 etc., com w de 0 a 3. Não compartilhe uma conexão concorrente. Para cada i, calcule a = 1+(2030+104729×i)%N, k = i+1 fora do misto e k = 1000001+i no misto.

|Operação|Parâmetros em ordem|Linhas esperadas|
|---|---|---:|
|profile|a|1|
|portfolio|a, mínimo(a,N−2000)|20|
|report|b = mínimo(a,N−999), b+999|10|
|issue|a, k, a, a|1|
|settle|k|1|
|transfer|a, 1+(a+96)%N, k, 1+a%5000|2|
|edit|a|1|

No misto, i%10 seleciona, em ordem, profile, portfolio, profile, issue, profile, portfolio, profile, transfer, profile e edit. Dois trabalhadores fazem leituras de perfil e dois intercalam páginas e escritas. A distribuição é uniforme e repetível, com correlações entre empresa, risco e localização. Não modela clientes muito disputados. O aquecimento executa o mesmo contrato com 20 mil linhas e um décimo das operações de cada fase. Descarte o conteúdo e recrie o esquema mantendo o processo e as conexões.

A primeira coluna de retorno é um inteiro h. Para cada caractere da segunda, recalcule h = (31×h + código do caractere) módulo 2147483648. Some h para todas as linhas da fase em 64 bits. Confira a mesma soma para os dois clientes e todas as repetições da mesma escala. Não inclua no retorno campos que variam com a concorrência. Fora da medição, compare também somas de hash_record_extended(linha,2030) das tabelas customer, invoice e ledger, conferindo recebimentos título a título e os lançamentos por transferência e conta. Force uma chave duplicada com os mesmos participantes, uma tentativa de saque acima do saldo e uma conta de destino ausente. Confirme que os saldos e o total de lançamentos permaneceram inalterados.

## Extensão de capacidade

A referência usa conexões 0–3. Após validá-la, expanda o pool para 64 conexões. Na mistura de concorrência, use trabalhador w com índice local j = w, w+W, w+2W etc. Na mistura de chegadas, use um contador atômico global por fase que distribui j a partir de zero e 16 trabalhadores. A ordem física de término pode variar. Um trabalhador aguarda a chegada programada em início + j/taxa. Se já estiver atrasado, despacha imediatamente e computa a latência a partir do horário programado. O desvio do temporizador entra na métrica. Drene todas as requisições. Guarde a média, máximo, percentis pelo posto superior e número com duração ≥ 100 ms. Toda divergência encerra a amostra.

Use i = j + deslocamento para o cálculo de parâmetros. A primeira mistura da referência começa em 0, as seis seguintes começam em 30 mil, 60 mil, 90 mil, 120 mil, 150 mil e 180 mil. A primeira mistura aberta começa em 210 mil, avançando o deslocamento pelo número de operações efetivadas a cada patamar. Por execução completa, são 91 mil títulos, 6 mil recebimentos, 85 mil revisões e 182 mil lançamentos.

Na confirmação, use processo novo, o mesmo aquecimento e a mesma importação. Expanda o pool diretamente após o ANALYZE e checkpoint. Cada fase isolada começa com i = 0 e usa 16 trabalhadores a 10 mil operações/s. A mistura de 30 segundos retoma o índice em 50 mil logo após a mistura de 5 segundos. Se a taxa comum for R, no final existem 15.000 + 3R títulos, 10.000 recebimentos, 5.000 + 3R revisões e 30.000 + 6R lançamentos.
