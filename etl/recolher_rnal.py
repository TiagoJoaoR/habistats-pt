import json
import time
from collections import defaultdict
from datetime import datetime, timezone

import requests

from schema import (
    CACHE_DIR,
    HEADERS,
    extract_dtmn,
    get_connection,
    get_name_to_dtmn_map,
    get_valid_dtmns,
    init_db,
    normalize_name,
    now_iso,
    register_indicator,
    upsert_municipal_batch,
)

RNAL_QUERY_URL = "https://geo.turismodeportugal.pt/server/rest/services/TDP/OpenData_AL/MapServer/6/query"
RNAL_CACHE = CACHE_DIR / "rnal_features.json"


def fetch_all_rnal(use_cache: bool = True) -> list[dict]:
    if use_cache and RNAL_CACHE.exists():
        return json.loads(RNAL_CACHE.read_text(encoding="utf-8"))

    # Get total count first
    r_cnt = requests.get(
        RNAL_QUERY_URL,
        params={"where": "1=1", "returnCountOnly": "true", "f": "json"},
        headers=HEADERS,
        timeout=30,
    )
    r_cnt.raise_for_status()
    total_expected = int(r_cnt.json().get("count", 0))
    print(f"Total de registos ativos no RNAL (Turismo de Portugal): {total_expected:,}")

    features = []
    offset = 0
    page_size = 2000
    session = requests.Session()

    while True:
        params = {
            "where": "1=1",
            "outFields": "NrRNAL,DataRegisto,Modalidade,NrUtentes,DTMNFR,Concelho",
            "returnGeometry": "false",
            "orderByFields": "OBJECTID ASC",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "json",
        }
        data = None
        for attempt in range(4):
            try:
                r = session.get(RNAL_QUERY_URL, params=params, headers=HEADERS, timeout=45)
                if r.status_code == 200:
                    data = r.json()
                    if "features" in data:
                        break
            except requests.RequestException:
                pass
            time.sleep(1.5 * (attempt + 1))

        if not data or not data.get("features"):
            break

        batch = [f["attributes"] for f in data["features"]]
        features.extend(batch)
        offset += len(batch)
        if offset % 10000 < page_size or len(batch) < page_size:
            print(f"  RNAL recolhido: {len(features):,} / {total_expected:,}")
        if not data.get("exceededTransferLimit") and len(batch) < page_size:
            break
        if total_expected and len(features) >= total_expected:
            break
        time.sleep(0.1)

    RNAL_CACHE.parent.mkdir(parents=True, exist_ok=True)
    RNAL_CACHE.write_text(json.dumps(features, ensure_ascii=False), encoding="utf-8")
    return features


def parse_year(val) -> int | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        # ArcGIS epoch milliseconds
        try:
            dt = datetime.fromtimestamp(val / 1000.0, tz=timezone.utc)
            if 1990 <= dt.year <= 2030:
                return dt.year
        except (ValueError, OSError):
            return None
    s = str(val).strip()
    if len(s) >= 4 and s[:4].isdigit():
        yr = int(s[:4])
        if 1990 <= yr <= 2030:
            return yr
    return None


def main():
    init_db()
    records = fetch_all_rnal(use_cache=True)
    print(f"A agregar {len(records):,} registos de Alojamento Local por município (DTMN) e ano...")

    with get_connection() as conn:
        valid_dtmns = get_valid_dtmns(conn)
        name_map = get_name_to_dtmn_map(conn)

    # Aggregate new registrations per (dtmn, year)
    # Structure: stats[dtmn][year] = [count, utentes, apt, moradia, hosp, quartos]
    stats = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0, 0, 0]))
    unmatched = 0
    max_year = 2026

    for rec in records:
        dtmn = extract_dtmn(rec.get("DTMNFR"), allow_parish=True)
        if dtmn not in valid_dtmns:
            concelho_norm = normalize_name(rec.get("Concelho"))
            dtmn = name_map.get(concelho_norm)
        if dtmn not in valid_dtmns:
            unmatched += 1
            continue

        yr = parse_year(rec.get("DataRegisto")) or 2014
        yr_clamped = max(2011, min(yr, max_year))
        utentes = int(rec.get("NrUtentes") or 0)
        mod = normalize_name(rec.get("Modalidade"))

        cell = stats[dtmn][yr_clamped]
        cell[0] += 1
        cell[1] += utentes
        if "apartamento" in mod:
            cell[2] += 1
        elif "moradia" in mod:
            cell[3] += 1
        elif "hospedagem" in mod:
            cell[4] += 1
        elif "quarto" in mod:
            cell[5] += 1

    ts = now_iso()
    years = list(range(2014, max_year + 1))

    al_rows = []
    obs_rows = []
    for dtmn in sorted(valid_dtmns):
        # Accumulate baseline <= 2013
        cum = [0, 0, 0, 0, 0, 0]
        for pre_yr, vals in stats[dtmn].items():
            if pre_yr < 2014:
                for i in range(6):
                    cum[i] += vals[i]

        for yr in years:
            vals = stats[dtmn].get(yr, [0, 0, 0, 0, 0, 0])
            for i in range(6):
                cum[i] += vals[i]
            al_rows.append((dtmn, yr, cum[0], vals[0], cum[1], cum[2], cum[3], cum[4], cum[5]))
            obs_rows.append((dtmn, "rnal_al_estabelecimentos", str(yr), "Total", float(cum[0]), "RNAL_MapServer6", ts))
            obs_rows.append((dtmn, "rnal_al_utentes", str(yr), "Total", float(cum[1]), "RNAL_MapServer6", ts))
            obs_rows.append((dtmn, "rnal_al_apartamentos", str(yr), "Total", float(cum[2]), "RNAL_MapServer6", ts))

    with get_connection() as conn:
        register_indicator(
            conn, "rnal_al_estabelecimentos",
            "Alojamento Local — Estabelecimentos Registados Acumulados (RNAL)",
            "7. Pressão Externa & Turismo", "Turismo de Portugal (RNAL)",
            "OpenData_AL/MapServer/6", "N.º", "Anual", RNAL_QUERY_URL,
            "Série histórica reconstruída a partir de DataRegisto dos estabelecimentos ativos no RNAL.",
            camada=1,
        )
        register_indicator(
            conn, "rnal_al_utentes",
            "Alojamento Local — Capacidade Acumulada em Utentes/Camas (RNAL)",
            "7. Pressão Externa & Turismo", "Turismo de Portugal (RNAL)",
            "OpenData_AL/MapServer/6", "N.º utentes", "Anual", RNAL_QUERY_URL,
            "Capacidade total acumulada em utentes/camas por município.",
            camada=1,
        )
        register_indicator(
            conn, "rnal_al_apartamentos",
            "Alojamento Local — Apartamentos Registados Acumulados (RNAL)",
            "7. Pressão Externa & Turismo", "Turismo de Portugal (RNAL)",
            "OpenData_AL/MapServer/6", "N.º", "Anual", RNAL_QUERY_URL,
            "Subconjunto de AL na modalidade Apartamento (concorrência mais direta com habitação urbana).",
            camada=1,
        )
        conn.executemany(
            """
            INSERT INTO alojamento_local_anual (
                dtmn, ano, n_estabelecimentos_acum, n_novos_ano, n_utentes_acum,
                n_apartamentos_acum, n_moradias_acum, n_hospedagem_acum, n_quartos_acum
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dtmn, ano) DO UPDATE SET
                n_estabelecimentos_acum=excluded.n_estabelecimentos_acum,
                n_novos_ano=excluded.n_novos_ano,
                n_utentes_acum=excluded.n_utentes_acum,
                n_apartamentos_acum=excluded.n_apartamentos_acum,
                n_moradias_acum=excluded.n_moradias_acum,
                n_hospedagem_acum=excluded.n_hospedagem_acum,
                n_quartos_acum=excluded.n_quartos_acum
            """,
            al_rows,
        )
        upsert_municipal_batch(conn, obs_rows)
        conn.commit()

        top5 = conn.execute(
            """
            SELECT m.nome, a.n_estabelecimentos_acum, a.n_utentes_acum
            FROM alojamento_local_anual a
            JOIN municipios m ON m.dtmn = a.dtmn
            WHERE a.ano = ?
            ORDER BY a.n_estabelecimentos_acum DESC
            LIMIT 8
            """,
            (max_year,),
        ).fetchall()
        tot_pt = conn.execute(
            "SELECT SUM(n_estabelecimentos_acum) AS e, SUM(n_utentes_acum) AS u FROM alojamento_local_anual WHERE ano = ?",
            (max_year,),
        ).fetchone()

    print(f"\nConcluído RNAL! Registos mapeados para 308 municípios (não mapeados: {unmatched}).")
    print(f"Total Portugal ({max_year}): {tot_pt['e']:,} estabelecimentos | {tot_pt['u']:,} utentes/camas")
    print("Top 8 municípios em Alojamento Local:")
    for r in top5:
        print(f"  {r['nome']:<20} {r['n_estabelecimentos_acum']:>7,} est.  ({r['n_utentes_acum']:>8,} utentes)")


if __name__ == "__main__":
    main()
