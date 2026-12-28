import argparse
import re
import sqlite3
from pathlib import Path

import requests

from schema import (
    CACHE_DIR,
    HEADERS,
    PRECOS_DB_PATH,
    get_connection,
    init_db,
    now_iso,
    register_indicator,
    upsert_macro_batch,
)


def sync_icchn_from_precos_db() -> int:
    """Copy the 322 monthly official INE ICCHN observations from ../cost_ref.db into habitacao_pt.db."""
    if not PRECOS_DB_PATH.exists():
        print(f"[AVISO] {PRECOS_DB_PATH} não encontrada — a ignorar cópia do ICCHN.")
        return 0

    src = sqlite3.connect(f"file:{PRECOS_DB_PATH}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    rows = src.execute("SELECT * FROM indices_ine ORDER BY periodo").fetchall()
    src.close()

    ts = now_iso()
    batch = []
    for r in rows:
        per = r["periodo"]
        if r["total"] is not None:
            batch.append(("PT", "ine_icchn_mensal", per, "Total", float(r["total"]), "0011748", ts))
        if r["materiais"] is not None:
            batch.append(("PT", "ine_icchn_mensal", per, "Materiais", float(r["materiais"]), "0011748", ts))
        if r["mao_de_obra"] is not None:
            batch.append(("PT", "ine_icchn_mensal", per, "Mao_de_obra", float(r["mao_de_obra"]), "0011748", ts))

    with get_connection() as conn:
        register_indicator(
            conn,
            "ine_icchn_mensal",
            "Índice de Custos de Construção de Habitação Nova — ICCHN (Base 2021)",
            "5. Custos de Construção & Materiais",
            "INE (via cost_ref.db)",
            "0011748",
            "Índice (2021=100)",
            "Mensal",
            "https://www.ine.pt/ine/json_indicador/pindica.jsp?op=2&varcd=0011748&Dim1=T&lang=PT",
            "Série mensal completa (2000–2026) separando Total, Materiais e Mão-de-obra.",
            camada=2,
        )
        n = upsert_macro_batch(conn, batch)
        conn.commit()
    print(f"ICCHN sincronizado de cost_ref.db: {n} observações ({len(rows)} meses).")
    return n


def discover_impic_excels() -> list[str]:
    """Attempt to locate official IMPIC Excel files of revision-of-price material indices."""
    urls_to_try = [
        "https://www.impic.pt/impic/pt-pt/indices-de-revisao-de-precos",
        "https://www.impic.pt/impic/pt-pt/perguntas-frequentes/indices-de-revisao-de-precos",
    ]
    found = []
    for u in urls_to_try:
        try:
            r = requests.get(u, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                links = re.findall(r'href=["\']([^"\']+\.(?:xlsx|xls))["\']', r.text, re.IGNORECASE)
                for l in links:
                    full = l if l.startswith("http") else f"https://www.impic.pt{l if l.startswith('/') else '/' + l}"
                    if full not in found:
                        found.append(full)
        except requests.RequestException:
            pass
    return found


def import_impic_excel(xlsx_path: Path) -> int:
    """Import an official IMPIC Excel file containing M01..M54 material indices."""
    try:
        import openpyxl
    except ImportError:
        print("[AVISO] Instala openpyxl (`pip install openpyxl`) para importar Excel .xlsx do IMPIC.")
        return 0

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ts = now_iso()
    batch = []

    for sheet in wb.sheetnames:
        ws = wb[sheet]
        rows = list(ws.iter_rows(values_only=True))
        header_idx = None
        col_codes = {}
        for idx, row in enumerate(rows[:20]):
            if not row:
                continue
            matches = {}
            for ci, cell in enumerate(row):
                s = str(cell or "").strip().upper()
                if re.match(r"^(M\d{2}|MO|EQ)$", s):
                    matches[ci] = s
            if len(matches) >= 5:
                header_idx = idx
                col_codes = matches
                break
        if header_idx is None:
            continue

        for row in rows[header_idx + 1 :]:
            if not row:
                continue
            # Detect YYYY-MM or Year + Month in first 2 columns
            c0 = str(row[0] or "").strip()
            c1 = str(row[1] or "").strip() if len(row) > 1 else ""
            periodo = None
            m_iso = re.search(r"(20\d{2}|19\d{2})[-/](\d{1,2})", c0)
            if m_iso:
                periodo = f"{m_iso.group(1)}-{int(m_iso.group(2)):02d}"
            elif re.match(r"^(20\d{2}|19\d{2})$", c0) and c1.isdigit() and 1 <= int(c1) <= 12:
                periodo = f"{c0}-{int(c1):02d}"
            if not periodo:
                continue

            for ci, mcode in col_codes.items():
                if ci >= len(row) or row[ci] is None:
                    continue
                try:
                    val = float(str(row[ci]).replace(",", "."))
                    batch.append(("PT", "impic_indices_materiais", periodo, mcode, val, xlsx_path.name, ts))
                except ValueError:
                    continue

    if batch:
        with get_connection() as conn:
            register_indicator(
                conn,
                "impic_indices_materiais",
                "Índices Oficiais de Revisão de Preços por Material (IMPIC — M01 a M54)",
                "5. Custos de Construção & Materiais",
                "IMPIC (DL 6/2004 / DL 73/2021)",
                "M01-M54",
                "Índice",
                "Mensal",
                "https://www.impic.pt/",
                "Índices individuais de materiais de construção (britas, areias, cimento, aço, madeira, cobre, gasóleo, etc.).",
                camada=3,
            )
            n = upsert_macro_batch(conn, batch)
            conn.commit()
        print(f"Importados {n} índices individuais de materiais IMPIC de {xlsx_path.name}.")
        return n

    print(f"[AVISO] Não foram detetadas colunas M01..M54 no ficheiro {xlsx_path.name}.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Sincronizar ICCHN e importar índices de materiais IMPIC")
    parser.add_argument("--importar-excel", help="Caminho para ficheiro Excel (.xlsx) oficial de índices IMPIC")
    args = parser.parse_args()

    init_db()
    sync_icchn_from_precos_db()

    if args.importar_excel:
        import_impic_excel(Path(args.importar_excel))
    else:
        links = discover_impic_excels()
        if links:
            print(f"Encontrados {len(links)} ficheiros Excel no portal IMPIC:")
            for l in links[:5]:
                print(" ", l)
            impic_dir = CACHE_DIR / "impic"
            impic_dir.mkdir(parents=True, exist_ok=True)
            for l in links:
                if l.lower().endswith(".xlsx"):
                    fname = l.split("/")[-1]
                    dest = impic_dir / fname
                    try:
                        r = requests.get(l, headers=HEADERS, timeout=30)
                        if r.status_code == 200:
                            dest.write_bytes(r.content)
                            import_impic_excel(dest)
                    except requests.RequestException:
                        pass
        else:
            print("Nota IMPIC: o portal IMPIC publica as tabelas M01-M54 em avisos/Excel na área de Revisão de Preços.")
            print("Quando descarregares o Excel oficial do IMPIC, importa-o com:")
            print("  python observatorio_habitacao/recolher_impic.py --importar-excel <ficheiro.xlsx>")


if __name__ == "__main__":
    main()
