"""
Gerador das 2 Vistas Analíticas (agnósticas ao modelo) + Séries Macro + Auditoria de Qualidade + Dicionário de Dados.

Gera em observatorio_habitacao/exports/:
  1. painel_anual_2011_2025.csv (& .parquet se pyarrow/pandas disponível)
  2. corte_transversal_308_municipios.csv (& .parquet) — sem interpolações censitárias
  3. series_construcao_macro.csv — envelhecimento MO, falta MO, ICCHN, BPstat juros, Eurostat UE
  4. auditoria_qualidade.md — cobertura por variável, % missing, min/mediana/max, alertas colinearidade |r|>0.85
  5. ../DICIONARIO_DADOS.md — dicionário académico completo pronto para a tese
"""

import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path

from schema import BASE_DIR, EXPORTS_DIR, get_connection, init_db, now_iso


def pearson_r(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 15:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def quantile_stats(vals: list[float]) -> tuple[float, float, float, float]:
    s = sorted(vals)
    n = len(s)
    mean = sum(s) / n
    med = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0
    return s[0], med, mean, s[-1]


def write_csv_and_parquet(path_csv: Path, fieldnames: list[str], rows: list[dict]) -> bool:
    path_csv.parent.mkdir(parents=True, exist_ok=True)
    with path_csv.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, delimiter=";")
        w.writeheader()
        for r in rows:
            out = {}
            for k in fieldnames:
                v = r.get(k)
                if isinstance(v, float):
                    out[k] = f"{v:.4f}".rstrip("0").rstrip(".")
                elif v is None:
                    out[k] = ""
                else:
                    out[k] = v
            w.writerow(out)

    # Also write .parquet if pandas+pyarrow is available
    try:
        import pandas as pd

        df = pd.DataFrame(rows, columns=fieldnames)
        df.to_parquet(path_csv.with_suffix(".parquet"), index=False)
        return True
    except Exception:
        return False


def build_annual_panel(conn) -> tuple[list[str], list[dict]]:
    munis = {
        r["dtmn"]: dict(r)
        for r in conn.execute("SELECT dtmn, nome, nuts2_2024, nuts3_2024, regiao_grupo FROM municipios ORDER BY dtmn").fetchall()
    }

    # Annualize observacoes_municipais for Total (and key subcategories like Obra Nova / Existente / Estrangeiro)
    panel = defaultdict(dict)

    # Core Total municipal indicators
    for r in conn.execute(
        """
        SELECT dtmn, indicador_id, substr(periodo,1,4) AS ano, AVG(valor) AS val
        FROM observacoes_municipais
        WHERE subcategoria = 'Total'
        GROUP BY dtmn, indicador_id, substr(periodo,1,4)
        """
    ).fetchall():
        if r["ano"].isdigit():
            yr = int(r["ano"])
            if 2011 <= yr <= 2026:
                panel[(r["dtmn"], yr)][r["indicador_id"]] = round(r["val"], 4)

    # Selected high-value subcategories (Novo vs Existente, Estrangeiro vs Portugal, Reabilitacao, Apartamentos vs Moradias)
    sub_mappings = [
        ("ine_vendas_mediana_m2", "nov", "ine_vendas_novos_m2"),
        ("ine_vendas_mediana_m2", "exist", "ine_vendas_existentes_m2"),
        ("ine_vendas_domicilio_fiscal", "estrangeiro", "ine_vendas_estrangeiro_m2"),
        ("ine_vendas_domicilio_fiscal", "portugal", "ine_vendas_portugal_m2"),
        ("ine_avaliacao_bancaria_m2", "apartamento", "ine_aval_apartamentos_m2"),
        ("ine_avaliacao_bancaria_m2", "moradia", "ine_aval_moradias_m2"),
        ("ine_edif_concluidos", "reabilit", "ine_edif_concluidos_reab"),
        ("ine_edif_concluidos", "construção nova", "ine_edif_concluidos_nova"),
        ("ine_edif_licenciados", "reabilit", "ine_edif_licenciados_reab"),
        ("ine_edif_licenciados", "construção nova", "ine_edif_licenciados_nova"),
        ("ine_pessoal_empresas_cae", "construção", "ine_pessoal_construcao"),
        ("ine_pessoal_empresas_cae", "alojamento", "ine_pessoal_alojamento_rest"),
        ("ine_alojamentos_classicos", "habitual", "ine_aloj_residencia_habitual"),
        ("ine_alojamentos_classicos", "venda", "ine_aloj_vago_venda_arrend"),
        ("ine_alojamentos_classicos", "outros motivos", "ine_aloj_vago_outros_motivos"),
        ("ine_regime_ocupacao_21", "propriet", "ine_aloj_proprietario"),
        ("ine_regime_ocupacao_21", "arrendat", "ine_aloj_arrendatario"),
    ]
    for ind_id, kw, col_name in sub_mappings:
        rows = conn.execute(
            """
            SELECT dtmn, substr(periodo,1,4) AS ano, AVG(valor) AS val
            FROM observacoes_municipais
            WHERE indicador_id = ? AND LOWER(subcategoria) LIKE ?
            GROUP BY dtmn, substr(periodo,1,4)
            """,
            (ind_id, f"%{kw}%"),
        ).fetchall()
        for r in rows:
            if r["ano"].isdigit():
                yr = int(r["ano"])
                if 2011 <= yr <= 2026:
                    panel[(r["dtmn"], yr)][col_name] = round(r["val"], 4)

    # Add derived metrics
    for r in conn.execute("SELECT dtmn, ano, indicador_id, valor FROM metricas_derivadas").fetchall():
        if 2011 <= r["ano"] <= 2026:
            panel[(r["dtmn"], r["ano"])][r["indicador_id"]] = round(r["valor"], 4)

    # Collect all data columns present
    data_cols = sorted({k for d in panel.values() for k in d.keys()})
    fieldnames = ["dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo", "ano"] + data_cols

    out_rows = []
    for dtmn, m in sorted(munis.items()):
        for yr in range(2011, 2027):
            vals = panel.get((dtmn, yr), {})
            row = {
                "dtmn": dtmn,
                "municipio": m["nome"],
                "nuts2_2024": m["nuts2_2024"],
                "nuts3_2024": m["nuts3_2024"],
                "regiao_grupo": m["regiao_grupo"],
                "ano": yr,
            }
            row.update(vals)
            out_rows.append(row)

    return fieldnames, out_rows


def build_cross_section_308(conn, panel_rows: list[dict], panel_cols: list[str]) -> tuple[list[str], list[dict]]:
    """
    Build the Rich Cross-Section (308 rows, 1 per municipality) using the latest available
    non-null observation for each variable (2021-2026 without census interpolation), plus
    IHRU external validation and land-sample median €/m² if imported.
    """
    by_dtmn = defaultdict(dict)
    for r in panel_rows:
        dtmn = r["dtmn"]
        yr = r["ano"]
        if "municipio" not in by_dtmn[dtmn]:
            for k in ("dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo"):
                by_dtmn[dtmn][k] = r[k]
        for col in panel_cols:
            if col in ("dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo", "ano"):
                continue
            val = r.get(col)
            if val is not None:
                # Keep latest non-null value (panel_rows iterates yr ascending 2011..2026)
                by_dtmn[dtmn][col] = val

    # Attach IHRU external validation if populated
    ihru_cols = ["ihru_agregados_indignos_2018", "ihru_agregados_elh_1direito", "ihru_investimento_elh_eur", "enipssa_sem_abrigo"]
    for r in conn.execute("SELECT * FROM validacao_externa_ihru").fetchall():
        d = by_dtmn[r["dtmn"]]
        d["ihru_agregados_indignos_2018"] = r["agregados_indignos_2018"]
        d["ihru_agregados_elh_1direito"] = r["agregados_elh_1direito"]
        d["ihru_investimento_elh_eur"] = r["investimento_elh_eur"]
        d["enipssa_sem_abrigo"] = r["sem_abrigo_enipssa"]

    # Attach land market sample median €/m² if populated
    land_cols = ["terrenos_amostra_n", "terrenos_amostra_mediana_m2"]
    land_by_m = defaultdict(list)
    for r in conn.execute("SELECT dtmn, preco_m2 FROM terrenos_amostra WHERE preco_m2 > 0").fetchall():
        land_by_m[r["dtmn"]].append(r["preco_m2"])
    for dtmn, vals in land_by_m.items():
        s = sorted(vals)
        by_dtmn[dtmn]["terrenos_amostra_n"] = len(s)
        by_dtmn[dtmn]["terrenos_amostra_mediana_m2"] = round(s[len(s) // 2], 2)

    data_cols = [c for c in panel_cols if c not in ("dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo", "ano")]
    fieldnames = ["dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo"] + data_cols + ihru_cols + land_cols
    rows = [by_dtmn[dtmn] for dtmn in sorted(by_dtmn.keys())]
    return fieldnames, rows


def build_macro_series(conn) -> tuple[list[str], list[dict]]:
    rows = conn.execute(
        """
        SELECT o.geo, c.dimensao, o.indicador_id, c.nome, o.periodo, o.subcategoria, o.valor, c.unidade, c.fonte
        FROM observacoes_macro o
        LEFT JOIN catalogo_indicadores c ON c.indicador_id = o.indicador_id
        ORDER BY o.indicador_id, o.geo, o.periodo, o.subcategoria
        """
    ).fetchall()
    fieldnames = ["geo", "dimensao", "indicador_id", "nome", "periodo", "subcategoria", "valor", "unidade", "fonte"]
    return fieldnames, [dict(r) for r in rows]


def generate_audit_report(conn, cs_cols: list[str], cs_rows: list[dict], panel_rows: list[dict]) -> Path:
    n_mun = len(cs_rows)
    num_cols = [c for c in cs_cols if c not in ("dtmn", "municipio", "nuts2_2024", "nuts3_2024", "regiao_grupo")]

    lines = [
        "# Auditoria de Qualidade dos Dados — Observatório da Habitação e Construção",
        f"\n*Gerado automaticamente em {now_iso()[:19]} UTC*\n",
        f"- **Municípios na base canónica (`DTMN`)**: **{n_mun}**",
        f"- **Linhas no Painel Anual (2011–2026)**: **{len(panel_rows):,}**",
        f"- **Indicadores catalogados**: **{conn.execute('SELECT COUNT(*) FROM catalogo_indicadores').fetchone()[0]}**",
        f"- **Observações municipais brutas**: **{conn.execute('SELECT COUNT(*) FROM observacoes_municipais').fetchone()[0]:,}**",
        f"- **Observações macro (Eurostat + BPstat + INE + Ref. Paramétrica)**: **{conn.execute('SELECT COUNT(*) FROM observacoes_macro').fetchone()[0]:,}**",
        f"- **Métricas derivadas calculadas**: **{conn.execute('SELECT COUNT(*) FROM metricas_derivadas').fetchone()[0]:,}**\n",
        "---\n",
        "## 1. Cobertura e Estatísticas Descritivas — Corte Transversal (308 Municípios)\n",
        "| Variável | Preenchidos | Cobertura (%) | Mínimo | Mediana | Média | Máximo |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]

    populated_cols = []
    for col in num_cols:
        vals = [float(r[col]) for r in cs_rows if r.get(col) is not None]
        cov = (len(vals) / n_mun) * 100.0 if n_mun else 0.0
        if vals:
            mn, md, av, mx = quantile_stats(vals)
            lines.append(f"| `{col}` | {len(vals)}/{n_mun} | {cov:.1f}% | {mn:,.2f} | {md:,.2f} | {av:,.2f} | {mx:,.2f} |")
            if len(vals) >= 100:
                populated_cols.append(col)
        else:
            lines.append(f"| `{col}` | 0/{n_mun} | 0.0% | — | — | — | — |")

    # Multicollinearity check (|r| > 0.85) on cross-section variables with >=100 municipalities
    lines.append("\n---\n")
    lines.append("## 2. Alertas de Multicolinearidade (|r| ≥ 0,85 no Corte Transversal)\n")
    lines.append("*(Pares altamente correlacionados a considerar na seleção de variáveis para PCA / TOPSIS / Regressão)*\n")
    lines.append("| Variável A | Variável B | N comum | Correlação Pearson (r) |")
    lines.append("|---|---|---:|---:|")

    high_corr = []
    for i in range(len(populated_cols)):
        for j in range(i + 1, len(populated_cols)):
            ca, cb = populated_cols[i], populated_cols[j]
            xs, ys = [], []
            for r in cs_rows:
                va, vb = r.get(ca), r.get(cb)
                if va is not None and vb is not None:
                    xs.append(float(va))
                    ys.append(float(vb))
            r_val = pearson_r(xs, ys)
            if r_val is not None and abs(r_val) >= 0.85:
                high_corr.append((abs(r_val), r_val, len(xs), ca, cb))

    high_corr.sort(reverse=True)
    if high_corr:
        for _, rv, n_c, ca, cb in high_corr[:35]:
            lines.append(f"| `{ca}` | `{cb}` | {n_c} | **{rv:+.3f}** |")
    else:
        lines.append("| *(Nenhum par acima de 0,85)* | — | — | — |")

    # Anchor municipalities sanity check (Lisboa, Porto, Viseu, Coimbra, Bragança, Albufeira)
    lines.append("\n---\n")
    lines.append("## 3. Verificação em Municípios-Âncora (Últimos Valores Disponíveis)\n")
    anchor_dtmns = ["1106", "1312", "1823", "0603", "0402", "0801"]
    check_cols = [
        "ine_pop_residente", "ine_vendas_mediana_m2", "ine_rendas_mediana_m2",
        "ine_rendimento_liquido_irs", "taxa_esforco_compra_pct", "taxa_esforco_renda_pct",
        "barreira_entrada_meses", "valor_residual_solo_m2", "rnal_al_estabelecimentos", "pressao_al_pct",
    ]
    cs_map = {r["dtmn"]: r for r in cs_rows}
    header = "| Município | " + " | ".join(f"`{c}`" for c in check_cols) + " |"
    sep = "|---|" + "---:|" * len(check_cols)
    lines.append(header)
    lines.append(sep)
    for dt in anchor_dtmns:
        r = cs_map.get(dt)
        if not r:
            continue
        vals_s = []
        for c in check_cols:
            v = r.get(c)
            vals_s.append(f"{v:,.2f}" if isinstance(v, (int, float)) else "—")
        lines.append(f"| **{r['municipio']}** (`{dt}`) | " + " | ".join(vals_s) + " |")

    # Workforce aging summary (Portugal — Construction NACE F)
    lines.append("\n---\n")
    lines.append("## 4. Evidência Macro — Envelhecimento da Mão de Obra na Construção (Portugal, Eurostat `lfsa_egan2`)\n")
    lines.append("| Ano | Quota ≥55 Anos (%) | Quota 15-24 Anos (%) | Índice Envelhecimento (≥55/15-24×100) | Rácio Emprego Const./Turismo |")
    lines.append("|---|---:|---:|---:|---:|")
    age_grid = defaultdict(dict)
    for r in conn.execute(
        """
        SELECT periodo, indicador_id, valor FROM observacoes_macro
        WHERE geo = 'PT' AND indicador_id IN (
            'calc_quota_mo_const_55mais_pct', 'calc_quota_mo_const_jovens_pct',
            'calc_indice_envelhecimento_mo_const', 'calc_racio_emprego_const_vs_turismo'
        )
        ORDER BY periodo
        """
    ).fetchall():
        age_grid[r["periodo"]][r["indicador_id"]] = r["valor"]

    for per in sorted(age_grid.keys()):
        d = age_grid[per]
        f = lambda k: f"{d[k]:.1f}" if k in d else "—"
        lines.append(
            f"| {per} | {f('calc_quota_mo_const_55mais_pct')} | {f('calc_quota_mo_const_jovens_pct')} | "
            f"{f('calc_indice_envelhecimento_mo_const')} | {f('calc_racio_emprego_const_vs_turismo')} |"
        )

    out_path = EXPORTS_DIR / "auditoria_qualidade.md"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def generate_data_dictionary(conn) -> Path:
    inds = conn.execute(
        "SELECT * FROM catalogo_indicadores ORDER BY camada, dimensao, indicador_id"
    ).fetchall()

    lines = [
        "# Dicionário de Dados — Observatório da Habitação e Construção (Portugal)",
        f"\n*Última atualização: {now_iso()[:10]}*\n",
        "Base de dados relacional SQLite (`habitacao_pt.db`) e vistas exportadas (`exports/`) construídas para modelação da **Carência Habitacional em Portugal** (308 municípios, chave canónica DGT `DTMN` de 4 dígitos).\n",
        "## Ficheiros Exportados Prontos para Modelação",
        "- **`exports/painel_anual_2011_2025.csv`** (e `.parquet`): painel `308 municípios × 2011–2026` com variáveis anuais e métricas derivadas (sem imputação silenciosa).",
        "- **`exports/corte_transversal_308_municipios.csv`** (e `.parquet`): fotografia rica dos 308 municípios com os últimos dados disponíveis (Censos 2021 + 2021–2026 + RNAL + métricas de engenharia).",
        "- **`exports/series_construcao_macro.csv`**: séries temporais nacionais e europeias (PT vs. ES vs. UE-27) de envelhecimento da mão de obra, obstáculos à construção, empresas, materiais/ICCHN e crédito habitação.",
        "- **`exports/auditoria_qualidade.md`**: cobertura por indicador, estatísticas descritivas e alertas de multicolinearidade (`|r| ≥ 0,85`).\n",
        "## Catálogo Completo de Indicadores\n",
        "| Camada | Dimensão | ID Indicador | Designação | Fonte | Código Oficial | Unidade | Periodicidade | Notas / Fórmula |",
        "|---:|---|---|---|---|---|---|---|---|",
    ]
    for r in inds:
        notas = (r["notas"] or "").replace("|", "/").replace("\n", " ")
        lines.append(
            f"| {r['camada']} | {r['dimensao']} | `{r['indicador_id']}` | {r['nome']} | {r['fonte']} | "
            f"`{r['codigo_externo']}` | {r['unidade']} | {r['periodicidade']} | {notas} |"
        )

    out_path = BASE_DIR / "DICIONARIO_DADOS.md"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Exportar vistas analíticas, auditoria de qualidade e dicionário de dados")
    parser.add_argument("--auditar", action="store_true", help="Imprimir resumo da auditoria no terminal")
    args = parser.parse_args()

    init_db()
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

    with get_connection() as conn:
        p_cols, p_rows = build_annual_panel(conn)
        cs_cols, cs_rows = build_cross_section_308(conn, p_rows, p_cols)
        m_cols, m_rows = build_macro_series(conn)

        pq1 = write_csv_and_parquet(EXPORTS_DIR / "painel_anual_2011_2025.csv", p_cols, p_rows)
        pq2 = write_csv_and_parquet(EXPORTS_DIR / "corte_transversal_308_municipios.csv", cs_cols, cs_rows)
        write_csv_and_parquet(EXPORTS_DIR / "series_construcao_macro.csv", m_cols, m_rows)

        audit_path = generate_audit_report(conn, cs_cols, cs_rows, p_rows)
        dict_path = generate_data_dictionary(conn)

    print(f"Exportação concluída em: {EXPORTS_DIR}")
    print(f"  1. painel_anual_2011_2025.csv ({len(p_rows):,} linhas × {len(p_cols)} colunas)" + (" + .parquet" if pq1 else ""))
    print(f"  2. corte_transversal_308_municipios.csv ({len(cs_rows)} linhas × {len(cs_cols)} colunas)" + (" + .parquet" if pq2 else ""))
    print(f"  3. series_construcao_macro.csv ({len(m_rows):,} linhas)")
    print(f"  4. {audit_path.name}")
    print(f"  5. {dict_path.name}")

    if args.auditar:
        print("\n" + audit_path.read_text(encoding="utf-8")[:2600])


if __name__ == "__main__":
    main()
