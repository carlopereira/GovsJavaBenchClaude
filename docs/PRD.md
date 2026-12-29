# Benchmark de ERP e banking | PRD

## Decisão
Comparar dois clientes transacionais PostgreSQL equivalentes para orientar testes de arquitetura até 2030. Medir quanto muda a importação, a latência de uma operação de negócio e o uso de recursos com 100 mil e 1 milhão de cadastros. A unidade de escala é cliente cadastrado. Usuários ativos, taxa de chegada, simultaneidade de produção e SLA precisam de dados de tráfego separados.

## Entrega
- Duas aplicações de linha de comando, uma em Java com pgJDBC e outra em Go com pgx. Um orquestrador controla experimentos, valida estado e retém evidências por execução.
- Página em português, autônoma, com números-chave, comparação por operação, variação entre rodadas, memória, CPU, I/O, estimativa AWS e metodologia. Números devem ser rastreáveis aos dados exportáveis.
- Dados integralmente sintéticos com tipos de cadastro, crédito, endereço, datas, consentimento e metadados. Valores monetários em centavos inteiros. Esquema, SQL, parâmetros, ordem de oferta, volume, índices, durabilidade e paralelismo comuns.
- Cenários de importação em massa, consulta por chave, carteira paginada, agregação, emissão e baixa de título, transferência com partidas dobradas e tráfego misto. Separar ingestão em lote de escritas unitárias confirmadas.
- Medir a aplicação e o caminho até o commit no banco. Excluir HTTP, ORM, autenticação, integração bancária externa, replicação e geração de tráfego pela rede pública.

## Aceite
1. Executar as escalas completas em série, sem sobreposição entre as linguagens, recriando tabelas por amostra. Descartar aquecimento e identificar versões reais.
2. Conferir cardinalidade, conteúdo, contagens e somas de retorno determinísticas, baixas, conservação de saldo, reconciliação por conta, lançamentos e rejeição de duplicidade. Interromper se falhar. Erros não podem ser descartados para aumentar vazão.
3. Registrar tempo monotônico, operações/s, média, máximo, p50/p95/p99, CPU, RSS, WAL, blocos e IOPS observado no dispositivo com escopo claro. Preservar resultados individuais e protocolo para auditoria.
4. Medir a capacidade com p99 abaixo de 100 ms e comparar o custo unitário para o mesmo tráfego aprovado. Usar tarifas regionais com fontes e data, cálculo por camada, análise de sensibilidade e diferença percentual com base explícita. Manter medição local e projeção de AWS separadas. Não criar recursos pagos.
5. Publicar limitações, inclusive efeitos do cache, concorrência local, trabalhos delegados ao PostgreSQL, amostra pequena e impossibilidade de prever capacidade em produção a partir do número de cadastros.

6. Documentar o ambiente real, a memória livre e disponível, o sistema operacional e as versões dos runtimes, drivers e banco. Explicar cada gráfico, concluir sobre desempenho e custo e apresentar dez perguntas antes de uma migração.
