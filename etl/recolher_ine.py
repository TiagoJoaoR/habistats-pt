import argparse
import json
import re
import time
from pathlib import Path

import requests

from catalogo_ine import INE_CATALOG
from schema import (
    CACHE_DIR,
    HEADERS,
    extract_dtmn,
    get_connection,
    get_valid_dtmns,
    init_db,
    normalize_name,
    now_iso,
    register_indicator,
    upsert_macro_batch,
    upsert_municipal_batch,
)

INE_DATA_URL = "https://www.ine.pt/ine/json_indicador/pindica.jsp"
INE_META_URL = "https://www.ine.pt/ine/json_indicador/pindicaMeta.jsp"
INE_CACHE = CACHE_DIR / "ine"

MESES_PT = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
    "outubro": 10, "novembro": 11, "dezembro": 12,
}


def parse_ine_period(label: str) -> str:
    s = str(label or "").strip()
    if re.match(r"^\d{4}$", s):
        return s
    # Quarter: "4.º Trimestre de 2025" or "1º Trimestre de 2021"
    m = re.match(r"^(\d)[.ºo\s]*Trimestre\s+de\s+(\d{4})$", s, re.IGNORECASE)
    if m:
        return f"{m.group(2)}-Q{m.group(1)}"
    # Semester: "2.º Semestre de 2024"
    m = re.match(r"^(\d)[.ºo\s]*Semestre\s+de\s+(\d{4})$", s, re.IGNORECASE)
    if m:
        return f"{m.group(2)}-S{m.group(1)}"
    # Month: "Outubro de 2026"
    m = re.match(r"^([A-Za-zÀ-ÿ]+)\s+de\s+(\d{4})$", s)
    if m and m.group(1).lower() in MESES_PT:
        return f"{m.group(2)}-{MESES_PT[m.group(1).lower()]:02d}"
    # Fallback: extract trailing year if 12-month moving window like "4.º Trimestre de 2024 (últimos 12 meses)"
    m = re.search(r"(\d)[.ºo\s]*Trimestre\s+de\s+(\d{4})", s, re.IGNORECASE)
    if m:
        return f"{m.group(2)}-Q{m.group(1)}"
    m = re.search(r"(\d{4})", s)
    return m.group(1) if m else s


def parse_ine_float(val) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("..", "...", "x", "X", "-", "///", "c", "§"):
        return None
    s = s.replace(" ", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def get_json_retry(session: requests.Session, url: str, params: dict, timeout: int = 45) -> list | dict | None:
    for attempt in range(4):
        try:
            r = session.get(url, params=params, headers=HEADERS, timeout=timeout)
            if r.status_code == 200 and r.text.strip():
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2.0 * (attempt + 1))
    return None


def fetch_ine_meta(session: requests.Session, varcd: str, use_cache: bool = True) -> dict | None:
    INE_CACHE.mkdir(parents=True, exist_ok=True)
    cfile = INE_CACHE / f"meta_{varcd}.json"
    if use_cache and cfile.exists():
        return json.loads(cfile.read_text(encoding="utf-8"))
    j = get_json_retry(session, INE_META_URL, {"varcd": varcd, "lang": "PT"}, timeout=30)
    if isinstance(j, list) and j:
        cfile.write_text(json.dumps(j[0], ensure_ascii=False), encoding="utf-8")
        return j[0]
    return None


def extract_meta_periods_and_dims(meta: dict | None) -> tuple[list[str], dict[str, list[tuple[str, str]]]]:
    """Return (dim1_codes_since_2010, extra_dims={dim_num: [(code, label), ...]})."""
    if not meta:
        return [], {}
    dims_obj = meta.get("Dimensoes", {})
    cat_list = dims_obj.get("Categoria_Dim", [])
    if isinstance(cat_list, dict):
        cat_list = [cat_list]

    dim1_codes = []
    extra_dims: dict[str, list[tuple[str, str]]] = {}

    for block in cat_list:
        for k, entries in block.items():
            if not isinstance(entries, list):
                continue
            # k looks like "Dim_Num1_S7A2024", "Dim_Num3_T", "Dim_Num3_1", etc.
            m = re.match(r"Dim_Num(\d+)_(.+)$", k)
            if not m:
                continue
            dim_num = m.group(1)
            key_code = m.group(2).strip()
            for e in entries:
                code = str(e.get("codigo") or "").strip() or key_code
                dsg = str(e.get("categ_dsg") or "").strip()
                if not code:
                    continue
                if dim_num == "1":
                    yr_m = re.search(r"(19\d{2}|20\d{2})", dsg + " " + code)
                    if not yr_m or int(yr_m.group(1)) >= 2010:
                        dim1_codes.append(code)
                elif dim_num != "2":
                    extra_dims.setdefault(dim_num, []).append((code, dsg))

    return dim1_codes, extra_dims


def fetch_ine_varcd(
    session: requests.Session,
    varcd: str,
    only_totals: bool,
    keep_dim_keywords: list[str],
    use_cache: bool = True,
) -> dict[str, list[dict]]:
    """Fetch all periods >= 2010 for a varcd, chunking Dim1 automatically if INE cell limit is hit."""
    INE_CACHE.mkdir(parents=True, exist_ok=True)
    cfile = INE_CACHE / f"data_{varcd}.json"
    if use_cache and cfile.exists():
        return json.loads(cfile.read_text(encoding="utf-8"))

    meta = fetch_ine_meta(session, varcd, use_cache=use_cache)
    dim1_codes, extra_dims = extract_meta_periods_and_dims(meta)

    # Determine extra dimension filters (Dim3, Dim4...) to stay under INE cell limits
    dim_filters: dict[str, str] = {}
    for dnum, pairs in extra_dims.items():
        if only_totals:
            # Prefer explicit Total code ('T' or 'H' or first containing 'total')
            tot = [c for c, lbl in pairs if c == "T" or normalize_name(lbl) == "total"]
            if not tot:
                tot = [c for c, lbl in pairs if "total" in normalize_name(lbl)]
            if tot:
                dim_filters[f"Dim{dnum}"] = tot[0]
        elif keep_dim_keywords:
            chosen = []
            for c, lbl in pairs:
                nl = normalize_name(lbl)
                if c == "T" or any(kw in nl for kw in keep_dim_keywords):
                    chosen.append(c)
            # If only 'T' (or no specific keywords) matched this extra dimension, collapse it strictly to Total!
            if len(chosen) <= 1:
                tot = [c for c, lbl in pairs if c == "T" or normalize_name(lbl) == "total"]
                if not tot:
                    tot = [c for c, lbl in pairs if "total" in normalize_name(lbl)]
                if tot:
                    dim_filters[f"Dim{dnum}"] = tot[0]
            elif len(chosen) < len(pairs):
                dim_filters[f"Dim{dnum}"] = ",".join(chosen[:12])

    # Strategy 1: try fetching all selected Dim1 periods (or Dim1=T) in one request
    combined_dados: dict[str, list[dict]] = {}

    def try_fetch(dim1_val: str) -> dict | None:
        params = {"op": "2", "varcd": varcd, "Dim1": dim1_val, "lang": "PT"}
        params.update(dim_filters)
        j = get_json_retry(session, INE_DATA_URL, params, timeout=60)
        if isinstance(j, list) and j and isinstance(j[0].get("Dados"), dict):
            return j[0]["Dados"]
        return None

    # If <= 16 periods, try single shot; else chunk in groups of 6 periods (handles monthly 2011-2026 cleanly!)
    if not dim1_codes:
        res = try_fetch("T")
        if res:
            combined_dados.update(res)
    elif len(dim1_codes) <= 12:
        res = try_fetch(",".join(dim1_codes))
        if res:
            combined_dados.update(res)
        else:
            # Fallback to smaller chunks of 3
            for i in range(0, len(dim1_codes), 3):
                chunk_res = try_fetch(",".join(dim1_codes[i : i + 3]))
                if chunk_res:
                    combined_dados.update(chunk_res)
                time.sleep(0.3)
    else:
        # For dense monthly/quarterly series (like 0012248), keep annual snapshots + recent 24 months or chunk by 6
        step = 6
        # If monthly series has > 100 codes, sample December of historical years + all months of 2023-2026 to be polite & fast
        selected_codes = dim1_codes
        if len(dim1_codes) > 80:
            # Keep every 12th (annual) + last 36 periods
            selected_codes = list(dict.fromkeys(dim1_codes[::12] + dim1_codes[-36:]))
        for i in range(0, len(selected_codes), step):
            chunk_res = try_fetch(",".join(selected_codes[i : i + step]))
            if chunk_res:
                combined_dados.update(chunk_res)
            else:
                # Retry one-by-one if chunk hit cell limit
                for single in selected_codes[i : i + step]:
                    s_res = try_fetch(single)
                    if s_res:
                        combined_dados.update(s_res)
                    time.sleep(0.25)
            time.sleep(0.35)

    if combined_dados:
        cfile.write_text(json.dumps(combined_dados, ensure_ascii=False), encoding="utf-8")
    return combined_dados


def row_subcategoria(row: dict, only_totals: bool, keep_dim_keywords: list[str]) -> str | None:
    """Build clean subcategoria string from dim_3_t, dim_4_t, ... and skip unwanted breakdowns."""
    parts = []
    for k in sorted(row.keys()):
        if re.match(r"^dim_\d+_t$", k):
            val = str(row[k] or "").strip()
            if not val:
                continue
            nl = normalize_name(val)
            if only_totals:
                if "total" not in nl and nl not in ("hm", "ambos os sexos"):
                    return None
            elif keep_dim_keywords:
                if "total" not in nl and nl not in ("hm", "ambos os sexos") and not any(kw in nl for kw in keep_dim_keywords):
                    return None
            if "total" not in nl and nl not in ("hm", "ambos os sexos"):
                parts.append(val)
    return " | ".join(parts) if parts else "Total"


def main():
    parser = argparse.ArgumentParser(description="Recolher catálogo de indicadores oficiais do INE para habitacao_pt.db")
    parser.add_argument("--apenas", help="Recolher apenas um indicador_id específico (ex: ine_vendas_mediana_m2)")
    parser.add_argument("--no-cache", action="store_true", help="Ignorar cache local e re-descarregar do INE")
    args = parser.parse_args()

    init_db()
    use_cache = not args.no_cache
    session = requests.Session()
    ts = now_iso()

    with get_connection() as conn:
        valid_dtmns = get_valid_dtmns(conn)

    total_mun = 0
    total_macro = 0

    items = [c for c in INE_CATALOG if not args.apenas or c["indicador_id"] == args.apenas]
    for idx, cfg in enumerate(items, 1):
        ind_id = cfg["indicador_id"]
        print(f"[{idx}/{len(items)}] INE {ind_id} ({', '.join(cfg['varcds'])}) ...")
        mun_batch = []
        macro_batch = []

        for vc in cfg["varcds"]:
            dados = fetch_ine_varcd(
                session,
                vc,
                only_totals=cfg["only_totals"],
                keep_dim_keywords=cfg["keep_dim_keywords"],
                use_cache=use_cache,
            )
            if not dados:
                print(f"    [AVISO] varcd={vc} não devolveu dados.")
                continue

            vc_mun = 0
            vc_mac = 0
            for period_lbl, rows in dados.items():
                periodo = parse_ine_period(period_lbl)
                for row in rows:
                    val = parse_ine_float(row.get("valor"))
                    if val is None:
                        continue
                    subcat = row_subcategoria(row, cfg["only_totals"], cfg["keep_dim_keywords"])
                    if subcat is None:
                        continue

                    gc = str(row.get("geocod", "")).strip()
                    if gc == "PT":
                        macro_batch.append(("PT", ind_id, periodo, subcat, val, vc, ts))
                        vc_mac += 1
                    else:
                        dtmn = extract_dtmn(gc, allow_parish=False)
                        if dtmn and dtmn in valid_dtmns:
                            mun_batch.append((dtmn, ind_id, periodo, subcat, val, vc, ts))
                            vc_mun += 1
            print(f"    varcd={vc}: {vc_mun:,} obs municipais, {vc_mac:,} obs PT ({len(dados)} períodos)")
            time.sleep(0.3)

        with get_connection() as conn:
            camada = 1 if mun_batch else 2
            register_indicator(
                conn,
                indicador_id=ind_id,
                nome=cfg["nome"],
                dimensao=cfg["dimensao"],
                camada=camada,
                fonte="INE",
                codigo_externo=",".join(cfg["varcds"]),
                unidade=cfg["unidade"],
                periodicidade=cfg["periodicidade"],
                url_fonte=f"{INE_DATA_URL}?op=2&varcd={cfg['varcds'][-1]}&lang=PT",
                notas=cfg["notas"],
            )
            n_m = upsert_municipal_batch(conn, mun_batch)
            n_p = upsert_macro_batch(conn, macro_batch)
            conn.commit()
            total_mun += n_m
            total_macro += n_p

    print(f"\nConcluído INE! Total guardado: {total_mun:,} observações municipais | {total_macro:,} observações nacionais (PT).")


if __name__ == "__main__":
    main()
