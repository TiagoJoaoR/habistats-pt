import argparse
import csv
from pathlib import Path

from schema import (
    BASE_DIR,
    get_connection,
    get_name_to_dtmn_map,
    get_valid_dtmns,
    init_db,
    normalize_name,
    now_iso,
    register_indicator,
    upsert_municipal_batch,
)

TEMPLATES_DIR = BASE_DIR / "templates_externos"


def parse_num(val) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace("€", "").replace("%", "").replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def gerar_templates() -> None:
    """Create 3 ready-to-fill Excel CSV templates pre-populated with all 308 DTMN municipalities."""
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        munis = conn.execute(
            "SELECT dtmn, nome, nuts2_2024, nuts3_2024, regiao_grupo FROM municipios ORDER BY dtmn"
        ).fetchall()

    # 1. Validação Externa: IHRU (1.º Direito / ELH) + ENIPSSA (Sem-abrigo)
    p1 = TEMPLATES_DIR / "template_ihru_1direito_enipssa.csv"
    with p1.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow([
            "dtmn", "municipio", "nuts2_2024", "nuts3_2024",
            "agregados_indignos_2018", "agregados_elh_1direito", "investimento_elh_eur",
            "sem_abrigo_enipssa", "estado_elh", "fonte_doc",
        ])
        for m in munis:
            w.writerow([m["dtmn"], m["nome"], m["nuts2_2024"], m["nuts3_2024"], "", "", "", "", "", ""])

    # 2. Fontes Setoriais: ADENE (Cert. Energéticos), DGEEC (Estudantes), DGT/COS (Solo), AT/SIGIMI, DGAL (IMT/IMI), DGPJ (Despejos)
    p2 = TEMPLATES_DIR / "template_setoriais_municipios.csv"
    with p2.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow([
            "dtmn", "municipio", "nuts2_2024", "nuts3_2024", "ano",
            "adene_pct_classes_ef", "dgeec_estudantes_deslocados", "dgeec_camas_residencias",
            "dgt_pct_solo_urbano", "at_sigimi_cl_medio", "dgal_receita_imt_eur",
            "dgal_receita_imi_eur", "dgpj_despejos_bna",
        ])
        for m in munis:
            w.writerow([m["dtmn"], m["nome"], m["nuts2_2024"], m["nuts3_2024"], "2024", "", "", "", "", "", "", "", ""])

    # 3. Amostra Empírica de Mercado — Terrenos Urbanos para Construção (€/m²)
    p3 = TEMPLATES_DIR / "template_terrenos_amostra.csv"
    with p3.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["dtmn", "municipio", "data_recolha", "area_m2", "preco_eur", "fonte_portal", "notas"])
        # Example row commented/sample format
        w.writerow(["1823", "Viseu", "2026-12-16", "", "", "Idealista/Imovirtual", "Exemplo: preencher area_m2 e preco_eur"])

    print(f"Templates Excel (.csv) criados em: {TEMPLATES_DIR}")
    print(f"  1. {p1.name} (IHRU 1.º Direito / ELH + ENIPSSA — 308 municípios)")
    print(f"  2. {p2.name} (ADENE + DGEEC + DGT/COS + AT SIGIMI + DGAL + DGPJ — 308 municípios)")
    print(f"  3. {p3.name} (Amostra de mercado de terrenos urbanos para construção)")


def read_csv_rows(path: Path) -> list[dict]:
    raw = path.read_text(encoding="utf-8-sig")
    first = raw.splitlines()[0] if raw.splitlines() else ""
    delim = ";" if first.count(";") >= first.count(",") else ","
    return list(csv.DictReader(raw.splitlines(), delimiter=delim))


def resolve_dtmn(row: dict, valid_dtmns: set[str], name_map: dict[str, str]) -> str | None:
    dtmn = str(row.get("dtmn") or "").strip().zfill(4)
    if dtmn in valid_dtmns:
        return dtmn
    m_name = normalize_name(row.get("municipio") or row.get("concelho") or "")
    return name_map.get(m_name)


def importar_ihru(path: Path) -> None:
    rows = read_csv_rows(path)
    ts = now_iso()
    count = 0
    with get_connection() as conn:
        valid = get_valid_dtmns(conn)
        nmap = get_name_to_dtmn_map(conn)
        for row in rows:
            dtmn = resolve_dtmn(row, valid, nmap)
            if not dtmn:
                continue
            v18 = parse_num(row.get("agregados_indignos_2018"))
            velh = parse_num(row.get("agregados_elh_1direito"))
            inv = parse_num(row.get("investimento_elh_eur"))
            sa = parse_num(row.get("sem_abrigo_enipssa"))
            if all(v is None for v in (v18, velh, inv, sa)):
                continue
            conn.execute(
                """
                INSERT INTO validacao_externa_ihru (
                    dtmn, agregados_indignos_2018, agregados_elh_1direito,
                    investimento_elh_eur, sem_abrigo_enipssa, estado_elh, fonte_doc, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dtmn) DO UPDATE SET
                    agregados_indignos_2018=COALESCE(excluded.agregados_indignos_2018, agregados_indignos_2018),
                    agregados_elh_1direito=COALESCE(excluded.agregados_elh_1direito, agregados_elh_1direito),
                    investimento_elh_eur=COALESCE(excluded.investimento_elh_eur, investimento_elh_eur),
                    sem_abrigo_enipssa=COALESCE(excluded.sem_abrigo_enipssa, sem_abrigo_enipssa),
                    estado_elh=excluded.estado_elh,
                    fonte_doc=excluded.fonte_doc,
                    atualizado_em=excluded.atualizado_em
                """,
                (
                    dtmn,
                    int(v18) if v18 is not None else None,
                    int(velh) if velh is not None else None,
                    inv,
                    int(sa) if sa is not None else None,
                    (row.get("estado_elh") or "").strip(),
                    (row.get("fonte_doc") or path.name).strip(),
                    ts,
                ),
            )
            count += 1
        conn.commit()
    print(f"Importados {count} municípios de validação externa (IHRU / ENIPSSA).")


def importar_setoriais(path: Path) -> None:
    meta = {
        "adene_pct_classes_ef": ("Certificados Energéticos Classes E e F (%)", "2. Parque Habitacional & Carência", "ADENE (SCE)", "%"),
        "dgeec_estudantes_deslocados": ("Estudantes Deslocados no Ensino Superior", "1. Demografia & Agregados", "DGEEC", "N.º"),
        "dgeec_camas_residencias": ("Camas em Residências Universitárias Públicas", "1. Demografia & Agregados", "DGEEC", "N.º"),
        "dgt_pct_solo_urbano": ("Proporção de Solo Urbano / Artificializado (%)", "6. Mercado Imobiliário", "DGT (COS)", "%"),
        "at_sigimi_cl_medio": ("Coeficiente de Localização Médio (IMI / SIGIMI)", "6. Mercado Imobiliário", "AT (SIGIMI)", "Coeficiente"),
        "dgal_receita_imt_eur": ("Receita Municipal de IMT (€)", "3. Oferta & Construção", "DGAL", "€"),
        "dgal_receita_imi_eur": ("Receita Municipal de IMI (€)", "3. Oferta & Construção", "DGAL", "€"),
        "dgpj_despejos_bna": ("Procedimentos Especiais de Despejo (BNA)", "6. Mercado Imobiliário", "DGPJ (BNA)", "N.º"),
    }
    rows = read_csv_rows(path)
    ts = now_iso()
    batch = []
    used_inds = set()
    with get_connection() as conn:
        valid = get_valid_dtmns(conn)
        nmap = get_name_to_dtmn_map(conn)
        for row in rows:
            dtmn = resolve_dtmn(row, valid, nmap)
            if not dtmn:
                continue
            ano = str(row.get("ano") or "2024").strip()
            for col, (nome, dim, fonte, unid) in meta.items():
                v = parse_num(row.get(col))
                if v is not None:
                    batch.append((dtmn, col, ano, "Total", v, path.name, ts))
                    used_inds.add(col)
        for col in used_inds:
            nome, dim, fonte, unid = meta[col]
            register_indicator(conn, col, nome, dim, fonte, path.name, unid, "Anual", "", "Importado via template setorial.", camada=3)
        n = upsert_municipal_batch(conn, batch)
        conn.commit()
    print(f"Importadas {n} observações setoriais ({len(used_inds)} indicadores).")


def importar_terrenos(path: Path) -> None:
    rows = read_csv_rows(path)
    count = 0
    with get_connection() as conn:
        valid = get_valid_dtmns(conn)
        nmap = get_name_to_dtmn_map(conn)
        for row in rows:
            dtmn = resolve_dtmn(row, valid, nmap)
            area = parse_num(row.get("area_m2"))
            preco = parse_num(row.get("preco_eur"))
            if not dtmn or not area or not preco or area <= 0:
                continue
            conn.execute(
                """
                INSERT INTO terrenos_amostra (dtmn, data_recolha, area_m2, preco_eur, preco_m2, fonte_portal, notas)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dtmn,
                    (row.get("data_recolha") or now_iso()[:10]).strip(),
                    area,
                    preco,
                    round(preco / area, 2),
                    (row.get("fonte_portal") or "").strip(),
                    (row.get("notas") or "").strip(),
                ),
            )
            count += 1
        conn.commit()
    print(f"Importados {count} anúncios de amostra de terrenos urbanos para terrenos_amostra.")


def main():
    parser = argparse.ArgumentParser(description="Gerar templates e importar fontes setoriais / validação externa")
    parser.add_argument("--gerar-templates", action="store_true", help="Criar templates CSV prontos para Excel (308 municípios)")
    parser.add_argument("--importar-ihru", help="Importar CSV de validação externa IHRU / 1.º Direito / ENIPSSA")
    parser.add_argument("--importar-setoriais", help="Importar CSV de indicadores ADENE / DGEEC / DGT / SIGIMI / DGAL / DGPJ")
    parser.add_argument("--importar-terrenos", help="Importar CSV de amostra de mercado de terrenos urbanos")
    args = parser.parse_args()

    init_db()
    if args.gerar_templates:
        gerar_templates()
    if args.importar_ihru:
        importar_ihru(Path(args.importar_ihru))
    if args.importar_setoriais:
        importar_setoriais(Path(args.importar_setoriais))
    if args.importar_terrenos:
        importar_terrenos(Path(args.importar_terrenos))
    if not any([args.gerar_templates, args.importar_ihru, args.importar_setoriais, args.importar_terrenos]):
        parser.print_help()


if __name__ == "__main__":
    main()
