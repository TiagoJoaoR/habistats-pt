# HabiStats PT — Observatório Interativo de Habitação & Construção (308 Municípios)

> **Edição Pública Partilhável vs. Ecossistema Completo:** O projeto de investigação interno integra uma base relacional completa (`habitacao_pt.db`), auditorias de cobertura e cruzamentos internos adicionais com dados de mercado/preçários (protegidos por PI). Esta **edição pública** disponibiliza exclusivamente o portal interativo com os dados oficiais dos 308 municípios e o pipeline ETL **100% Nível Verde** (fontes públicas abertas).

**Experimentar Online:** [https://tiagojoaor.github.io/habistats-pt/](https://tiagojoaor.github.io/habistats-pt/) · **Portfólio:** [tiagojoaor.github.io](https://tiagojoaor.github.io/)

---

## Contexto & Problema Real
A discussão sobre a crise habitacional e a viabilidade de promoção imobiliária em Portugal sofre de forte fragmentação: os dados encontram-se dispersos entre INE, Banco de Portugal, Eurostat, RNAL e IMPIC, raramente cruzados com a evolução real dos custos de construção (ICCHN) ao nível municipal (`DTMN`).

O **HabiStats PT** (desenvolvido no âmbito da dissertação de Mestrado em Análise de Dados e SAD — ISCAC) unifica estas fontes num observatório territorial *data-first*.

## Distinção Explícita: Dados Oficiais vs. Estimativas Paramétricas
Para rigor científico e transparência analítica, o sistema separa estritamente duas camadas:
1. **Dados Oficiais (Nível Verde):** recolhidos via APIs/séries oficiais do **INE**, **Banco de Portugal (BPstat)**, **Eurostat**, **RNAL / Turismo de Portugal** e **IMPIC** (2016–2025, 308 municípios + série ICCHN 2015–2026).
2. **Estimativas Paramétricas (Simulador Tab 04):** valores de referência de custo técnico por m² (obra nova, reabilitação profunda e energética) e simulação de impacto de IVA (6% vs. 23%), apresentados expressamente como **parâmetros de simulação** e não como estatística oficial.

## Metodologia, Linhagem & Limitações Conhecidas
- **Zero imputação silenciosa:** municípios ou anos sem reporte oficial (ex.: concelhos de menor dimensão sem mediana INE divulgada por segredo estatístico) permanecem `NULL` / `—`, nunca sendo preenchidos silenciosamente por médias.
- **Linhagem documentada:** todas as tabelas, chaves `DTMN`, fórmulas de indicadores derivados (taxa de esforço, rendimento bruto, valor residual do solo) e periodicidades estão detalhadas em [`etl/DICIONARIO_DADOS.md`](etl/DICIONARIO_DADOS.md).
- **Limitações conhecidas:** existe desfasamento natural entre datas de publicação das diferentes entidades (ex.: Censos/RNAL vs. preços trimestrais INE); os valores medianos por m² não substituem avaliação imobiliária local por tipologia/estado de conservação.

## Autoria, Contribuições & Uso de Agentes de IA
- **Conceção, Engenharia de Domínio, Modelação Estatística & Validação:** [Tiago Rodrigues](https://github.com/TiagoJoaoR) (Engenheiro Civil · MSc Análise de Dados e SAD) — definição do problema de investigação, escolha de fontes oficiais, desenho do schema relacional, regras de auditoria/PI e interpretação territorial.
- **Contribuidores Técnicos (Agentes de IA):** [Antigravity / Gemini](https://deepmind.google) — aceleração da escrita dos scripts ETL em Python, normalização JSON/SQLite e uniformização da interface web interativa, sob revisão e validação técnica humana.

## Execução Local
Abra `index.html` diretamente no navegador, ou reconstrua a base local a partir das APIs oficiais:
```bash
python etl/schema.py
python etl/recolher_ine.py
python etl/recolher_bpstat.py
python etl/recolher_eurostat.py
python etl/recolher_rnal.py
python etl/calcular_metricas.py
python atualizar_dados.py
```
