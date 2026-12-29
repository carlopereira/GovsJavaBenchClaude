Par 3 da escala de 1 milhão (ref_1000000_p3_java e ref_1000000_p3_go), executado entre 12:10:12 e 12:11:31 de 29/12/2026,
foi invalidado por causa externa documentada: nesse intervalo o autor executou capturas de tela do relatório com Chrome
headless na mesma máquina (arquivos shot1.png 12:10:54 e shot2.png 12:11:28 e duas renderizações --dump-dom), o que
competiu por CPU e disco com o benchmark. Os dois processos do par apresentaram travamentos que não ocorreram em nenhuma
outra amostra (Java: p99 de 54 ms a 70 mil op/s; Go: p99 de 210 ms a 55 mil e 913 ms a 70 mil op/s). Os arquivos originais
ficam aqui para auditoria. O par foi refeito na mesma ordem (Java, Go) com a máquina ociosa.
