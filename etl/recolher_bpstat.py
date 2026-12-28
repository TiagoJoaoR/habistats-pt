import json
from pathlib import Path

import requests

from schema import (
    CACHE_DIR,
    HEADERS,
    get_connection,
    init_db,
    now_iso,
    register_indicator,
    upsert_macro_batch,
)

BPSTAT_BASE = "https://bpstat.bportugal.pt/data/v1"
BP_CACHE = CACHE_DIR / "bpstat"

BP_DATASETS = [
    {
        "indicador_id": "bp_taxa_juro_novas_hab",
        "nome": "Taxa de Juro (TAA) de Novas Operações de Crédito à Habitação (Mensal)",
        "dimensao": "7. Rendimento & Financiamento",
        "domain": 21,
        "dataset": "6eaa8db94523f54733dddc22479c11a4",
        "unidade": "%",
        "periodicidade": "Mensal",
        "filter_labels": {"17": {"Habitação"}},
        "subcat_dims": ["43", "59"],
        "notas": "Taxa acordada anualizada (TAA) de novos empréstimos à habitação — Portugal vs. Área Euro (2003–2026).",
    },
    {
        "indicador_id": "bp_taeg_e_saldos_hab",
        "nome": "TAEG e Taxa Média de Saldos de Crédito à Habitação",
        "dimensao": "7. Rendimento & Financiamento",
        "domain": 21,
        "dataset": "5e42e78146bb44759188678266b04c4e",
        "unidade": "%",
        "periodicidade": "Mensal",
        "filter_labels": {"17": {"Habitação"}, "40": {"Mensal"}},
        "subcat_dims": ["29", "66", "59"],
        "notas": "TAEG de novas operações puras e taxa média de saldos de crédito à habitação.",
    },
    {
        "indicador_id": "bp_montante_novas_hab",
        "nome": "Montante Mensal de Novas Operações de Crédito à Habitação",
        "dimensao": "7. Rendimento & Financiamento",
        "domain": 21,
        "dataset": "07d36f662cea4b19f4b2c2cf5435771d",
        "unidade": "Milhões €",
        "periodicidade": "Mensal",
        "filter_labels": {"17": {"Habitação"}},
        "subcat_dims": ["43", "59"],
        "notas": "Volume mensal de novos empréstimos concedidos para habitação (Milhões €).",
    },
    {
        "indicador_id": "bp_prestacoes_mediana_hab",
        "nome": "Prestações Mensais (Mediana e Quartis) e Estrutura de Taxas no Crédito à Habitação",
        "dimensao": "7. Rendimento & Financiamento",
        "domain": 186,
        "dataset": "a4ba0b28e9b7c20d9a971bb61bd96c49",
        "unidade": "€ / %",
        "periodicidade": "Mensal",
        "filter_labels": {},
        "subcat_dims": ["66", "69", "29", "70"],
        "notas": "Prestações mensais reais (P10, Q1, Mediana, Q3, P90 em €) e peso Taxa Fixa vs. Variável em Habitação Própria Permanente.",
    },
    {
        "indicador_id": "bp_euribor_peso_hab",
        "nome": "Peso da Euribor (3m, 6m, 12m) nos Empréstimos à Habitação",
        "dimensao": "7. Rendimento & Financiamento",
        "domain": 186,
        "dataset": "85c2d956038233432ce61f230f7dddab",
        "unidade": "% de empréstimos",
        "periodicidade": "Mensal",
        "filter_labels": {},
        "subcat_dims": ["66", "58", "43"],
        "notas": "Vulnerabilidade das famílias portuguesas à taxa variável/Euribor (novas operações e saldos).",
    },
]


def decode_bpstat_jsonstat(payload: dict) -> list[dict]:
    dim_ids = payload.get("id", [])
    sizes = payload.get("size", [])
    dims = payload.get("dimension", {})
    raw_values = payload.get("value", {})

    dim_codes = []
    dim_labels = []
    for d in dim_ids:
        cat = dims[d]["category"]
        idx = cat["index"]
        lbl = cat.get("label", {})
        if isinstance(idx, dict):
            ordered = [None] * len(idx)
            for code, pos in idx.items():
                ordered[pos] = code
        else:
            ordered = list(idx)
        dim_codes.append(ordered)
        dim_labels.append(lbl)

    strides = [1] * len(sizes)
    for i in range(len(sizes) - 2, -1, -1):
        strides[i] = strides[i + 1] * sizes[i + 1]

    items_iter = (
        enumerate(raw_values)
        if isinstance(raw_values, list)
        else ((int(k), v) for k, v in raw_values.items())
    )

    records = []
    for flat_idx, val in items_iter:
        if val is None:
            continue
        rec = {"_value": float(val)}
        rem = flat_idx
        for i, d in enumerate(dim_ids):
            pos = rem // strides[i]
            rem = rem % strides[i]
            code = dim_codes[i][pos]
            rec[d] = code
            rec[f"{d}_label"] = dim_labels[i].get(code, code) if isinstance(dim_labels[i], dict) else code
        records.append(rec)
    return records


def fetch_bpstat(cfg: dict, use_cache: bool = True) -> dict:
    BP_CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = BP_CACHE / f"{cfg['indicador_id']}.json"
    if use_cache and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))
    url = f"{BPSTAT_BASE}/domains/{cfg['domain']}/datasets/{cfg['dataset']}?lang=PT"
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    data = r.json()
    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def main():
    init_db()
    ts = now_iso()
    total = 0

    with get_connection() as conn:
        for cfg in BP_DATASETS:
            print(f"A recolher BPstat [{cfg['domain']}/{cfg['dataset'][:8]}] -> {cfg['indicador_id']} ...")
            payload = fetch_bpstat(cfg)
            recs = decode_bpstat_jsonstat(payload)

            batch = []
            for rec in recs:
                # Apply label filters
                skip = False
                for dim_k, allowed_lbls in cfg["filter_labels"].items():
                    if rec.get(f"{dim_k}_label") not in allowed_lbls:
                        skip = True
                        break
                if skip:
                    continue

                ref_date = str(rec.get("reference_date", ""))
                periodo = ref_date[:7] if len(ref_date) >= 7 else ref_date
                if not periodo:
                    continue

                # Distinguish PT vs Euro Area cleanly
                geo_lbl = str(rec.get("59_label", "Portugal"))
                geo = "EA" if "Área Euro" in geo_lbl else "PT"

                sub_parts = []
                for sd in cfg["subcat_dims"]:
                    if sd == "59":
                        continue
                    lbl = rec.get(f"{sd}_label")
                    if lbl:
                        sub_parts.append(str(lbl))
                subcat = " | ".join(sub_parts) if sub_parts else "Total"

                batch.append((geo, cfg["indicador_id"], periodo, subcat, rec["_value"], cfg["dataset"], ts))

            register_indicator(
                conn,
                indicador_id=cfg["indicador_id"],
                nome=cfg["nome"],
                dimensao=cfg["dimensao"],
                camada=2,
                fonte="Banco de Portugal (BPstat)",
                codigo_externo=f"{cfg['domain']}/{cfg['dataset']}",
                unidade=cfg["unidade"],
                periodicidade=cfg["periodicidade"],
                url_fonte=f"{BPSTAT_BASE}/domains/{cfg['domain']}/datasets/{cfg['dataset']}?lang=PT",
                notas=cfg["notas"],
            )
            n = upsert_macro_batch(conn, batch)
            conn.commit()
            total += n
            print(f"  OK: {n} observações guardadas.")

    print(f"\nConcluído BPstat! Total de observações financeiras guardadas: {total}")


if __name__ == "__main__":
    main()
