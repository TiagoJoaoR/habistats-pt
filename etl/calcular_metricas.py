"""
Motor de Cálculo de Métricas Derivadas de Engenharia & Economia da Habitação.
Liga habitacao_pt.db a ../cost_ref.db (só leitura) para construir:
  1. Custo Técnico Paramétrico de Referência (€/m²) — Obra Nova, Reabilitação e Reabilitação Energética
  2. Taxa de Esforço na Compra (anuidade francesa real com juro BPstat + rendimento líquido IRS)
  3. Taxa de Esforço no Arrendamento & Price-to-Income Ratio (anos de rendimento)
  4. Barreira da Entrada Inicial (meses de rendimento líquido para 20% entrada + IMT/IS)
  5. Valor Residual Implícito do Solo (€/m² = Venda Novo INE - Custo Técnico Obra Nova)
  6. Simulação Fiscal IVA 23% vs. 6% (€ poupados por T2 de 90 m² e alívio na taxa de esforço)
  7. Yield Bruta de Arrendamento, Pressão de Alojamento Local, Rácio de Execução Concluídos/Licenciados
  8. Indicadores Macro da Construção: Índice de Envelhecimento da Mão de Obra (% >=55 vs 15-34) e Fuga Salarial
"""

import sqlite3
from collections import defaultdict

from schema import (
    PRECOS_DB_PATH,
    get_connection,
    init_db,
    now_iso,
    register_indicator,
    upsert_macro_batch,
)

# Reference dwelling for standardized affordability comparison across all 308 municipalities
AREA_T2_M2 = 90.0
LTV_RATIO = 0.80        # 80% financed by mortgage
PRAZO_ANOS = 30
CUSTOS_ENTRADA_RATIO = 0.23  # 20% down payment + ~3% IMT/IS/escritura


def compute_technical_cost_m2_from_precos_db() -> dict:
    """
    Build transparent, reproducible parametric m² construction cost baselines (2026 prices,
    direct cost without VAT) from real unit prices in ../cost_ref.db.
    """
    if not PRECOS_DB_PATH.exists():
        # Conservative fallback if cost_ref.db is absent
        return {
            "obra_nova_direto_m2": 1150.0,
            "reabilitacao_direto_m2": 820.0,
            "reab_energetica_direto_m2": 290.0,
            "icchn_base_2026": 136.16,
            "detalhes": "Fallback (cost_ref.db não encontrada)",
        }

    pconn = sqlite3.connect(f"file:{PRECOS_DB_PATH}?mode=ro", uri=True)
    pconn.row_factory = sqlite3.Row

    def item_price(area: str, codigo: str, fallback: float) -> float:
        row = pconn.execute(
            "SELECT preco FROM artigos WHERE area = ? AND codigo = ? AND preco > 0",
            (area, codigo),
        ).fetchone()
        return float(row["preco"]) if row else fallback

    # 1. Obra Nova — Mapa de Quantidades Paramétrico (T2 tipo 90 m² ABC, custos reais cost_ref.db 2026)
    p_escav = item_price("obra_nova", "ADE002", 7.58)
    p_limp = item_price("obra_nova", "CHH005", 84.78)
    p_sapat = item_price("obra_nova", "CHH035", 103.42)
    p_laje = item_price("obra_nova", "EHU025", 66.17)
    p_pilar = item_price("obra_nova", "EHS010", 720.27)
    p_etics = item_price("obra_nova", "FSR010", 67.49)
    p_div = item_price("obra_nova", "FFP020", 25.78)
    p_cob = item_price("obra_nova", "QDD010", 67.51)
    p_reb = item_price("obra_nova", "RPR011", 26.97)
    p_porta_ent = item_price("obra_nova", "LEM010", 430.05)

    # Median realistic residential finishings/openings from cost_ref.db
    def band_median(area: str, cap_like: str, ud: str, lo: float, hi: float, fb: float) -> float:
        rows = pconn.execute(
            "SELECT preco FROM artigos WHERE area=? AND capitulo LIKE ? AND unidade=? AND preco BETWEEN ? AND ? ORDER BY preco",
            (area, cap_like, ud, lo, hi),
        ).fetchall()
        return float(rows[len(rows) // 2]["preco"]) if rows else fb

    p_caix = band_median("obra_nova", "Vaos%", "m²", 220, 550, 360.0)
    p_pav = band_median("obra_nova", "Revestiment%", "m²", 35, 85, 55.0)
    p_pint = band_median("obra_nova", "Revestiment%", "m²", 8, 22, 12.5)

    c_fund = p_escav * 0.65 + p_limp * 0.10 + p_sapat * 0.25 + 48.0  # inclui armadura/cofragem fundação
    c_estr = p_laje * 1.15 + p_pilar * 0.16
    c_env = p_etics * 1.05 + p_div * 1.35 + p_cob * 0.45
    c_vaos = p_caix * 0.22 + (p_porta_ent + 6 * 310.0) / AREA_T2_M2
    c_rev = p_reb * 3.10 + p_pav * 1.45 + p_pint * 3.10
    # Instalações técnicas completas (elétrica, águas, esgotos, ITED, AVAC/AQS) + cozinha/sanitários (~38% sobre civil)
    c_civil = c_fund + c_estr + c_env + c_vaos + c_rev
    c_inst_equip = c_civil * 0.38
    custo_direto_nova = c_civil + c_inst_equip
    # +26% estaleiro, segurança, gestão de resíduos, custos indiretos e margem técnica de empreitada (s/IVA)
    obra_nova_total_sem_iva = round(custo_direto_nova * 1.26, 2)

    # 2. Reabilitação Profunda (demolições + envolvente/ETICS + vãos + revestimentos + instalações completas)
    p_dem = band_median("reabilitacao", "Demolic%", "m²", 12, 50, 24.0)
    c_reab_dir = (p_dem * 1.60 + c_env * 0.65 + c_vaos * 0.95 + c_rev * 0.95) * 1.35
    reab_total_sem_iva = round(c_reab_dir * 1.26, 2)

    # 3. Reabilitação Energética (capítulo Reabilitacao energetica da cost_ref.db: ETICS + cobertura + vãos + AQS)
    p_z_cob = item_price("reabilitacao", "ZHA022", 53.46)
    p_z_fach = band_median("reabilitacao", "Reabilitacao energet%", "m²", 55, 160, 88.0)
    reab_energ_m2 = round((p_z_fach * 1.05 + p_z_cob * 0.45 + p_caix * 0.20 + 42.0) * 1.22, 2)

    last_icchn = pconn.execute("SELECT total FROM indices_ine ORDER BY periodo DESC LIMIT 1").fetchone()
    icchn_ref = float(last_icchn["total"]) if last_icchn else 136.16
    pconn.close()

    return {
        "obra_nova_direto_m2": obra_nova_total_sem_iva,
        "reabilitacao_direto_m2": reab_total_sem_iva,
        "reab_energetica_direto_m2": reab_energ_m2,
        "icchn_base_2026": icchn_ref,
        "detalhes": (
            f"Obra Nova={obra_nova_total_sem_iva:.2f}€/m² s/IVA (Ref. Paramétrica + INE ICCHN | "
            f"Reabilitação Profunda={reab_total_sem_iva:.2f}€/m² | Reab. Energética={reab_energ_m2:.2f}€/m² (base cost_ref.db 2026)"
        ),
    }


def annual_average_from_obs(conn: sqlite3.Connection, table: str, ind_id: str, subcat: str | None = None, geo: str | None = None) -> dict:
    """Aggregate monthly/quarterly/annual observations to annual means."""
    if table == "observacoes_macro":
        sql = "SELECT substr(periodo,1,4) AS ano, AVG(valor) AS val FROM observacoes_macro WHERE indicador_id = ?"
        params = [ind_id]
        if geo:
            sql += " AND geo = ?"
            params.append(geo)
        if subcat:
            sql += " AND subcategoria = ?"
            params.append(subcat)
        sql += " GROUP BY substr(periodo,1,4)"
        return {int(r["ano"]): r["val"] for r in conn.execute(sql, params).fetchall() if r["ano"].isdigit()}
    else:
        sql = "SELECT dtmn, substr(periodo,1,4) AS ano, AVG(valor) AS val FROM observacoes_municipais WHERE indicador_id = ?"
        params = [ind_id]
        if subcat:
            sql += " AND subcategoria = ?"
            params.append(subcat)
        sql += " GROUP BY dtmn, substr(periodo,1,4)"
        out = defaultdict(dict)
        for r in conn.execute(sql, params).fetchall():
            if r["ano"].isdigit():
                out[r["dtmn"]][int(r["ano"])] = r["val"]
        return out


def monthly_annuity(principal: float, annual_rate_pct: float, years: int = PRAZO_ANOS) -> float:
    r = (annual_rate_pct / 100.0) / 12.0
    n = years * 12
    if r <= 0:
        return principal / n
    return principal * (r * (1 + r) ** n) / (((1 + r) ** n) - 1)


def compute_macro_construction_aging(conn: sqlite3.Connection, ts: str) -> int:
    """Compute Construction workforce aging metrics & Construction-vs-Tourism ratio from Eurostat lfsa_egan2."""
    rows = conn.execute(
        """
        SELECT geo, periodo, subcategoria, valor
        FROM observacoes_macro
        WHERE indicador_id = 'eu_emprego_const_idade'
        """
    ).fetchall()

    grid = defaultdict(dict)
    for r in rows:
        grid[(r["geo"], r["periodo"])][r["subcategoria"]] = r["valor"]

    batch = []
    for (geo, per), d in sorted(grid.items()):
        tot_f = d.get("nace_r2=F|age=TOTAL") or d.get("nace_r2=F|age=Y15-64")
        y15_24 = d.get("nace_r2=F|age=Y15-24", 0.0)
        y25_34 = d.get("nace_r2=F|age=Y25-34", 0.0)
        y55_64 = d.get("nace_r2=F|age=Y55-64", 0.0)
        y65p = d.get("nace_r2=F|age=Y_GE65", 0.0)
        jovens = y15_24 + y25_34
        seniores = y55_64 + y65p

        if tot_f and tot_f > 0:
            batch.append((geo, "calc_quota_mo_const_55mais_pct", per, "NACE_F", round((seniores / tot_f) * 100, 2), "lfsa_egan2", ts))
            batch.append((geo, "calc_quota_mo_const_jovens_pct", per, "NACE_F", round((jovens / tot_f) * 100, 2), "lfsa_egan2", ts))
            if jovens > 0:
                batch.append((geo, "calc_indice_envelhecimento_mo_const", per, "NACE_F", round((seniores / jovens) * 100, 2), "lfsa_egan2", ts))

        tot_i = d.get("nace_r2=I|age=TOTAL") or d.get("nace_r2=I|age=Y15-64")
        if tot_f and tot_i and tot_i > 0:
            batch.append((geo, "calc_racio_emprego_const_vs_turismo", per, "F_over_I", round(tot_f / tot_i, 3), "lfsa_egan2", ts))

    register_indicator(conn, "calc_quota_mo_const_55mais_pct", "Quota de Trabalhadores com ≥55 Anos na Construção (%)", "4. Mão de Obra & Envelhecimento", "Derivada (Eurostat)", "lfsa_egan2", "%", "Anual", "", "Testa o envelhecimento da mão de obra na Construção (NACE F).", camada=2)
    register_indicator(conn, "calc_quota_mo_const_jovens_pct", "Quota de Trabalhadores Jovens (15-24 Anos) na Construção (%)", "4. Mão de Obra & Envelhecimento", "Derivada (Eurostat)", "lfsa_egan2", "%", "Anual", "", "Renovação geracional (faixa Y15-24 Eurostat) no setor da Construção.", camada=2)
    register_indicator(conn, "calc_indice_envelhecimento_mo_const", "Índice de Envelhecimento da Mão de Obra na Construção (≥55 / 15-24 × 100)", "4. Mão de Obra & Envelhecimento", "Derivada (Eurostat)", "lfsa_egan2", "Índice", "Anual", "", "Rácio entre trabalhadores ≥55 anos e jovens 15-24 anos na construção (NACE F).", camada=2)
    register_indicator(conn, "calc_racio_emprego_const_vs_turismo", "Rácio Emprego Construção (F) / Alojamento e Restauração (I)", "4. Mão de Obra & Envelhecimento", "Derivada (Eurostat)", "lfsa_egan2", "Rácio", "Anual", "", "Mede a perda relativa de mão de obra da Construção face ao Turismo.", camada=2)

    return upsert_macro_batch(conn, batch)


def main():
    init_db()
    ts = now_iso()
    tech = compute_technical_cost_m2_from_precos_db()
    print("Custos técnicos paramétricos (cost_ref.db):", tech["detalhes"])

    with get_connection() as conn:
        # 1. Macro construction aging metrics
        n_age = compute_macro_construction_aging(conn, ts)

        # 2. Annual macro series: ICCHN & BPstat interest rate
        icchn_anual = annual_average_from_obs(conn, "observacoes_macro", "ine_icchn_mensal", "Total", "PT")
        # BPstat new housing loan interest rate (TAA, "Todos(as)")
        juros_anual = annual_average_from_obs(conn, "observacoes_macro", "bp_taxa_juro_novas_hab", "Todos(as)", "PT")
        if not juros_anual:
            juros_anual = annual_average_from_obs(conn, "observacoes_macro", "bp_taxa_juro_novas_hab", None, "PT")

        # Save parametric technical cost historical time series (2011-2026) in observacoes_macro
        cost_macro = []
        custo_nova_por_ano = {}
        custo_reab_por_ano = {}
        custo_energ_por_ano = {}
        for yr in range(2011, 2027):
            idx_yr = icchn_anual.get(yr, tech["icchn_base_2026"])
            ratio = idx_yr / tech["icchn_base_2026"] if tech["icchn_base_2026"] else 1.0
            cn = round(tech["obra_nova_direto_m2"] * ratio, 2)
            cr = round(tech["reabilitacao_direto_m2"] * ratio, 2)
            ce = round(tech["reab_energetica_direto_m2"] * ratio, 2)
            custo_nova_por_ano[yr] = cn
            custo_reab_por_ano[yr] = cr
            custo_energ_por_ano[yr] = ce
            cost_macro.append(("PT", "ref_custo_tecnico_m2", str(yr), "Obra_Nova_sem_IVA", cn, "ref_param+ICCHN", ts))
            cost_macro.append(("PT", "ref_custo_tecnico_m2", str(yr), "Obra_Nova_IVA23", round(cn * 1.23, 2), "ref_param+ICCHN", ts))
            cost_macro.append(("PT", "ref_custo_tecnico_m2", str(yr), "Obra_Nova_IVA6", round(cn * 1.06, 2), "ref_param+ICCHN", ts))
            cost_macro.append(("PT", "ref_custo_tecnico_m2", str(yr), "Reabilitacao_sem_IVA", cr, "ref_param+ICCHN", ts))
            cost_macro.append(("PT", "ref_custo_tecnico_m2", str(yr), "Reab_Energetica_sem_IVA", ce, "ref_param+ICCHN", ts))

        register_indicator(
            conn, "ref_custo_tecnico_m2",
            "Custo Técnico Paramétrico de Construção e Reabilitação (€/m²)",
            "5. Custos de Construção & Materiais", "Referência Paramétrica + INE ICCHN",
            "cost_ref.db+0011748", "€/m²", "Anual", "", tech["detalhes"], camada=2,
        )
        upsert_macro_batch(conn, cost_macro)

        # 3. Load municipal series into memory for fast vectorized-like calculation
        vendas_tot = annual_average_from_obs(conn, "observacoes_municipais", "ine_vendas_mediana_m2", "Total")
        vendas_novo = annual_average_from_obs(conn, "observacoes_municipais", "ine_vendas_mediana_m2", "Alojamentos novos")
        # Check alternative label if INE named it differently
        if not vendas_novo:
            for (sc,) in conn.execute("SELECT DISTINCT subcategoria FROM observacoes_municipais WHERE indicador_id='ine_vendas_mediana_m2'").fetchall():
                if "nov" in sc.lower():
                    vendas_novo = annual_average_from_obs(conn, "observacoes_municipais", "ine_vendas_mediana_m2", sc)
                    break

        vendas_pt = {}
        vendas_est = {}
        for (sc,) in conn.execute("SELECT DISTINCT subcategoria FROM observacoes_municipais WHERE indicador_id='ine_vendas_domicilio_fiscal'").fetchall():
            if "estrangeiro" in sc.lower():
                vendas_est = annual_average_from_obs(conn, "observacoes_municipais", "ine_vendas_domicilio_fiscal", sc)
            elif "portugal" in sc.lower():
                vendas_pt = annual_average_from_obs(conn, "observacoes_municipais", "ine_vendas_domicilio_fiscal", sc)

        rendas = annual_average_from_obs(conn, "observacoes_municipais", "ine_rendas_mediana_m2", "Total")
        aval = annual_average_from_obs(conn, "observacoes_municipais", "ine_avaliacao_bancaria_m2", "Total")
        irs_liq = annual_average_from_obs(conn, "observacoes_municipais", "ine_rendimento_liquido_irs", "Total")
        irs_bruto = annual_average_from_obs(conn, "observacoes_municipais", "ine_rendimento_bruto_irs", "Total")
        pop = annual_average_from_obs(conn, "observacoes_municipais", "ine_pop_residente", "Total")
        fogos_lic = annual_average_from_obs(conn, "observacoes_municipais", "ine_fogos_licenciados_novos", "Total")
        fogos_conc = annual_average_from_obs(conn, "observacoes_municipais", "ine_fogos_concluidos_novos", "Total")
        al_est = annual_average_from_obs(conn, "observacoes_municipais", "rnal_al_estabelecimentos", "Total")

        # Static/census stock (latest available alojamentos_classicos per dtmn)
        aloj_stock = {}
        for r in conn.execute(
            """
            SELECT dtmn, valor FROM observacoes_municipais
            WHERE indicador_id = 'ine_alojamentos_classicos' AND subcategoria = 'Total'
            ORDER BY periodo ASC
            """
        ).fetchall():
            aloj_stock[r["dtmn"]] = r["valor"]

        dtmns = [r["dtmn"] for r in conn.execute("SELECT dtmn FROM municipios ORDER BY dtmn").fetchall()]

        # Register derived indicators
        derived_meta = [
            ("taxa_esforco_compra_pct", "Taxa de Esforço na Compra de Habitação T2 90m² (%)", "7. Rendimento & Financiamento", "%", "Anuidade 30a, LTV 80%, juro BPstat / Rendimento líquido mensal IRS"),
            ("taxa_esforco_renda_pct", "Taxa de Esforço no Arrendamento T2 90m² (%)", "7. Rendimento & Financiamento", "%", "(Renda mediana €/m² * 90) / Rendimento líquido mensal IRS"),
            ("price_to_income_anos", "Anos de Rendimento Líquido para Comprar T2 90m² (Price-to-Income)", "7. Rendimento & Financiamento", "Anos", "(Venda mediana €/m² * 90) / Rendimento líquido anual IRS"),
            ("barreira_entrada_meses", "Barreira da Entrada Inicial (Meses de Rendimento para 20% + IMT/IS)", "7. Rendimento & Financiamento", "Meses", "(Venda mediana €/m² * 90 * 0.23) / Rendimento líquido mensal IRS"),
            ("valor_residual_solo_m2", "Valor Residual Implícito do Solo + Margem (€/m²)", "6. Mercado Imobiliário", "€/m²", "Venda Nova €/m² (ou Total) - Custo Técnico Obra Nova s/IVA (cost_ref.db)"),
            ("simulacao_poupanca_iva_6_vs_23_eur", "Poupança Fiscal Simulada IVA 6% vs 23% em Obra Nova T2 90m² (€)", "5. Custos de Construção & Materiais", "€", "Custo Técnico Obra Nova * 90 * (0.23 - 0.06)"),
            ("yield_bruta_arrendamento_pct", "Rentabilidade Bruta do Arrendamento (Yield %)", "6. Mercado Imobiliário", "%", "(Renda €/m² * 12) / Venda €/m² * 100"),
            ("pressao_al_pct", "Pressão de Alojamento Local sobre o Parque Habitacional (%)", "7. Pressão Externa & Turismo", "%", "(Estabelecimentos RNAL / Alojamentos Clássicos) * 100"),
            ("racio_execucao_obra_lag2", "Rácio de Execução de Obras (Concluídos t / Licenciados t-2)", "3. Oferta & Construção", "Rácio", "Fogos Concluídos (t) / Fogos Licenciados (t-2)"),
            ("fogos_concluidos_por_1000_hab", "Fogos Concluídos por 1.000 Habitantes", "3. Oferta & Construção", "Fogos/1000 hab", "(Fogos Concluídos / População Residente) * 1000"),
            ("premio_nao_residentes_pct", "Prémio de Preço Pago por Compradores Não Residentes (%)", "6. Mercado Imobiliário", "%", "((Venda Estrangeiro €/m² / Venda Portugal €/m²) - 1) * 100"),
        ]
        for ind_id, nome, dim, unid, form in derived_meta:
            register_indicator(conn, ind_id, nome, dim, "Derivada (Observatório + cost_ref.db)", "calc", unid, "Anual", "", form, camada=1)

        m_rows = []
        for dtmn in dtmns:
            for yr in range(2011, 2027):
                # Price per m² (prefer actual sales median; fallback to bank appraisal only where needed for residual/effort? Keep clean: use sales!)
                v_m2 = vendas_tot[dtmn].get(yr)
                v_nov = vendas_novo[dtmn].get(yr)
                r_m2 = rendas[dtmn].get(yr)
                rend_ano = irs_liq[dtmn].get(yr) or (irs_bruto[dtmn].get(yr) * 0.88 if irs_bruto[dtmn].get(yr) else None)
                juro = juros_anual.get(yr, 3.0)

                if v_m2 and rend_ano and rend_ano > 0:
                    preco_t2 = v_m2 * AREA_T2_M2
                    rend_mes = rend_ano / 12.0
                    prest = monthly_annuity(preco_t2 * LTV_RATIO, juro, PRAZO_ANOS)
                    m_rows.append((dtmn, yr, "taxa_esforco_compra_pct", round((prest / rend_mes) * 100, 2), "anuidade_30a_80ltv", ts))
                    m_rows.append((dtmn, yr, "price_to_income_anos", round(preco_t2 / rend_ano, 2), "t2_90m2_over_irs_liq", ts))
                    m_rows.append((dtmn, yr, "barreira_entrada_meses", round((preco_t2 * CUSTOS_ENTRADA_RATIO) / rend_mes, 1), "23pct_t2_over_irs_mes", ts))

                if r_m2 and rend_ano and rend_ano > 0:
                    rend_mes = rend_ano / 12.0
                    m_rows.append((dtmn, yr, "taxa_esforco_renda_pct", round(((r_m2 * AREA_T2_M2) / rend_mes) * 100, 2), "renda_t2_over_irs_mes", ts))

                if r_m2 and v_m2 and v_m2 > 0:
                    m_rows.append((dtmn, yr, "yield_bruta_arrendamento_pct", round(((r_m2 * 12.0) / v_m2) * 100, 2), "renda12_over_venda", ts))

                # Residual land value (prefer new-build median sales; fallback to total sales if new-build masked by INE confidentiality)
                v_for_res = v_nov or v_m2
                cn = custo_nova_por_ano.get(yr)
                if v_for_res and cn:
                    m_rows.append((dtmn, yr, "valor_residual_solo_m2", round(v_for_res - cn, 2), "venda_m2_minus_ref_nova", ts))
                    poup_iva = round(cn * AREA_T2_M2 * 0.17, 2)
                    m_rows.append((dtmn, yr, "simulacao_poupanca_iva_6_vs_23_eur", poup_iva, "ref_nova_90m2_x_17pct", ts))

                al_n = al_est[dtmn].get(yr)
                st = aloj_stock.get(dtmn)
                if al_n is not None and st and st > 0:
                    m_rows.append((dtmn, yr, "pressao_al_pct", round((al_n / st) * 100, 3), "rnal_over_aloj_classicos", ts))

                fc = fogos_conc[dtmn].get(yr)
                fl_lag2 = fogos_lic[dtmn].get(yr - 2)
                if fc is not None and fl_lag2 and fl_lag2 > 0:
                    m_rows.append((dtmn, yr, "racio_execucao_obra_lag2", round(fc / fl_lag2, 3), "concluidos_t_over_lic_t2", ts))

                p_hab = pop[dtmn].get(yr)
                if fc is not None and p_hab and p_hab > 0:
                    m_rows.append((dtmn, yr, "fogos_concluidos_por_1000_hab", round((fc / p_hab) * 1000.0, 2), "concluidos_per_1000hab", ts))

                vpt = vendas_pt.get(dtmn, {}).get(yr)
                vest = vendas_est.get(dtmn, {}).get(yr)
                if vpt and vest and vpt > 0:
                    m_rows.append((dtmn, yr, "premio_nao_residentes_pct", round(((vest / vpt) - 1.0) * 100, 2), "estrangeiro_over_pt", ts))

        conn.executemany(
            """
            INSERT INTO metricas_derivadas (dtmn, ano, indicador_id, valor, formula, calculado_em)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(dtmn, ano, indicador_id) DO UPDATE SET
                valor=excluded.valor,
                formula=excluded.formula,
                calculado_em=excluded.calculado_em
            """,
            m_rows,
        )
        conn.commit()

    print(f"Concluído! Calculadas {len(m_rows):,} métricas derivadas municipais + {n_age} métricas macro de envelhecimento da MO.")


if __name__ == "__main__":
    main()
