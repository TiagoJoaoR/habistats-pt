# HabiStats PT — Observatório Interativo de Habitação & Construção (308 Municípios)

**Ferramenta Interativa Online:** [https://tiagojoaor.github.io/habistats-pt/](https://tiagojoaor.github.io/habistats-pt/)

Observatório territorial *data-first* dos **308 municípios portugueses**, desenvolvido no âmbito de investigação aplicada (Mestrado em Análise de Dados e Sistemas de Apoio à Decisão) sobre carência habitacional, acessibilidade e custos técnicos de construção em Portugal.

## Experimentar a Ferramenta (`index.html`)
- **01 · Ficha Municipal (308 concelhos):** evolução histórica (2016–2025), posicionamento nacional (`#X/308`) e comparação automática face à NUTS III.
- **02 · Rankings Nacionais e Regionais:** 13 indicadores ordenáveis (preços medianos, licenciamentos, fogos concluídos, esforço habitacional, pressão turística/AL, demografia).
- **03 · Confronto Direto (VS):** comparação lado a lado entre quaisquer dois municípios.
- **04 · Custos Técnicos & Índices INE (ICCHN 2015–2026):** simulador paramétrico de viabilidade e impacto fiscal (IVA 6% vs. 23%).

## Pipeline ETL de Fontes Oficiais (`etl/`)
Recolha automatizada, normalização em SQLite (`WAL`, integridade referencial, zero imputação silenciosa) e cálculo de métricas derivadas a partir de fontes públicas oficiais:
- **INE** (Estatísticas da Construção e Habitação, Preços da Habitação ao nível local, Censos, ICCHN)
- **Banco de Portugal (BPstat)** · **Eurostat** · **RNAL / Turismo de Portugal** · **IMPIC**

Consulte [`etl/DICIONARIO_DADOS.md`](etl/DICIONARIO_DADOS.md) para a linhagem completa dos indicadores.

---
*Desenvolvido por [Tiago Rodrigues](https://tiagojoaor.github.io) · Engenharia Civil, Dados & IA para AEC*
