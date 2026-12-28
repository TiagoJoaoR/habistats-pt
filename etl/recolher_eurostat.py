import json
import time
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

EUROSTAT_BASE = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"
EU_CACHE = CACHE_DIR / "eurostat"

DATASETS = [
    {
        "indicador_id": "eu_emprego_const_idade",
        "nome": "Emprego na Construção (NACE F), Turismo (I) e Total por Grupo Etário",
        "dimensao": "4. Mão de Obra & Envelhecimento",
        "dataset": "lfsa_egan2",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"),
            ("nace_r2", "F"), ("nace_r2", "I"), ("nace_r2", "TOTAL"),
            ("age", "Y15-24"), ("age", "Y25-34"), ("age", "Y35-44"),
            ("age", "Y45-54"), ("age", "Y55-64"), ("age", "Y_GE65"),
            ("age", "Y15-64"), ("age", "TOTAL"),
            ("sinceTimePeriod", "2008"),
        ],
        "unidade": "Milhares de pessoas",
        "periodicidade": "Anual",
        "subcat_dims": ["nace_r2", "age"],
        "notas": "Permite medir o envelhecimento da mão de obra na construção (Secção F) e comparar com Turismo (I) e UE-27.",
    },
    {
        "indicador_id": "eu_emprego_const_trim",
        "nome": "Emprego Trimestral na Construção (NACE F) e Total",
        "dimensao": "4. Mão de Obra & Envelhecimento",
        "dataset": "lfsq_egan2",
        "params": [
            ("geo", "PT"), ("geo", "EU27_2020"),
            ("sex", "T"),
            ("nace_r2", "F"), ("nace_r2", "TOTAL"),
            ("age", "Y15-64"), ("age", "Y55-64"), ("age", "Y15-24"), ("age", "Y25-34"),
            ("sinceTimePeriod", "2008"),
        ],
        "unidade": "Milhares de pessoas",
        "periodicidade": "Trimestral",
        "subcat_dims": ["nace_r2", "age"],
        "notas": "Série trimestral de emprego na construção (NACE F).",
    },
    {
        "indicador_id": "eu_conjuntura_const_obstaculos",
        "nome": "Inquérito de Conjuntura à Construção — Fatores Limitativos (Falta de Mão de Obra, etc.)",
        "dimensao": "4. Mão de Obra & Envelhecimento",
        "dataset": "ei_bsbu_q_r2",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("s_adj", "NSA"),
            ("sinceTimePeriod", "2008"),
        ],
        "unidade": "% de empresas",
        "periodicidade": "Trimestral",
        "subcat_dims": ["indic"],
        "notas": "Inclui % de empresas de construção que apontam escassez de mão de obra (BS-FLBA4-PC) como obstáculo.",
    },
    {
        "indicador_id": "eu_sbs_empresas_const",
        "nome": "Estatísticas Estruturais das Empresas — Construção (F) vs. Alojamento/Restauração (I)",
        "dimensao": "3. Oferta & Construção",
        "dataset": "sbs_sc_ovw",
        "params": [
            ("geo", "PT"), ("geo", "EU27_2020"),
            ("nace_r2", "F"), ("nace_r2", "I"),
            ("size_emp", "TOTAL"), ("size_emp", "0-9"), ("size_emp", "10-19"),
            ("size_emp", "20-49"), ("size_emp", "50-249"), ("size_emp", "GE250"),
            ("indic_sbs", "ENT_NR"), ("indic_sbs", "EMP_NR"),
            ("indic_sbs", "WAG_EUR"), ("indic_sbs", "AV_MEUR"), ("indic_sbs", "NETTUR_MEUR"),
            ("sinceTimePeriod", "2015"),
        ],
        "unidade": "N.º / Milhões €",
        "periodicidade": "Anual",
        "subcat_dims": ["nace_r2", "size_emp", "indic_sbs"],
        "notas": "Dimensão empresarial, emprego, remunerações e valor acrescentado na Construção vs. Turismo.",
    },
    {
        "indicador_id": "eu_producao_construcao",
        "nome": "Índice de Produção na Construção (Mensal, Base 2021)",
        "dimensao": "3. Oferta & Construção",
        "dataset": "sts_copr_m",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("nace_r2", "F"), ("nace_r2", "F_CC1"),
            ("s_adj", "SCA"), ("unit", "I21"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "Índice (2021=100)",
        "periodicidade": "Mensal",
        "subcat_dims": ["nace_r2"],
        "notas": "Proxy oficial mensal do volume físico real de atividade na construção (Total F e Edifícios F_CC1).",
    },
    {
        "indicador_id": "eu_iphab_trim",
        "nome": "Índice de Preços da Habitação (IPHab — Total, Nova e Existente)",
        "dimensao": "6. Mercado Imobiliário",
        "dataset": "prc_hpi_q",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("unit", "I15_Q"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "Índice (2015=100)",
        "periodicidade": "Trimestral",
        "subcat_dims": ["purchase"],
        "notas": "Índice harmonizado de preços de habitação total, nova (DW_NEW) e existente (DW_EXST).",
    },
    {
        "indicador_id": "eu_sobrecarga_custos_hab",
        "nome": "Taxa de Sobrecarga dos Custos da Habitação (>40% rendimento disponível)",
        "dimensao": "2. Parque Habitacional & Carência",
        "dataset": "ilc_lvho07a",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"), ("age", "TOTAL"), ("incgrp", "TOTAL"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["incgrp"],
        "notas": "Housing cost overburden rate (EU-SILC).",
    },
    {
        "indicador_id": "eu_sobrelotacao",
        "nome": "Taxa de Sobrelotação Habitacional (Overcrowding Rate)",
        "dimensao": "2. Parque Habitacional & Carência",
        "dataset": "ilc_lvho05a",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"), ("age", "TOTAL"), ("incgrp", "TOTAL"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["incgrp"],
        "notas": "Overcrowding rate (EU-SILC).",
    },
    {
        "indicador_id": "eu_privacao_severa",
        "nome": "Taxa de Privação Habitacional Severa",
        "dimensao": "2. Parque Habitacional & Carência",
        "dataset": "ilc_mdho06a",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"), ("age", "TOTAL"), ("incgrp", "TOTAL"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["incgrp"],
        "notas": "Severe housing deprivation rate (EU-SILC).",
    },
    {
        "indicador_id": "eu_pobreza_energetica",
        "nome": "Incapacidade de Manter a Casa Adequadamente Aquecida (Pobreza Energética)",
        "dimensao": "2. Parque Habitacional & Carência",
        "dataset": "ilc_mdes01",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("hhtyp", "TOTAL"), ("incgrp", "TOTAL"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["incgrp"],
        "notas": "Inability to keep home adequately warm (EU-SILC).",
    },
    {
        "indicador_id": "eu_idade_saida_pais",
        "nome": "Idade Média Estimada dos Jovens à Saída de Casa dos Pais",
        "dimensao": "1. Demografia & Agregados",
        "dataset": "yth_demo_030",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "Anos",
        "periodicidade": "Anual",
        "subcat_dims": [],
        "notas": "Indicador de procura habitacional reprimida nos jovens adultos.",
    },
    {
        "indicador_id": "eu_precariedade_jovem",
        "nome": "Proporção de Trabalhadores com Contrato Temporário (Precariedade Laboral)",
        "dimensao": "7. Rendimento & Financiamento",
        "dataset": "lfsa_etgar",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("sex", "T"), ("citizen", "TOTAL"),
            ("age", "Y15-24"), ("age", "Y25-34"), ("age", "Y15-64"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["age"],
        "notas": "Barreira de acesso ao crédito habitação entre jovens trabalhadores.",
    },
    {
        "indicador_id": "eu_poupanca_familias",
        "nome": "Taxa de Poupança Bruta das Famílias",
        "dimensao": "7. Rendimento & Financiamento",
        "dataset": "nasa_10_ki",
        "params": [
            ("geo", "PT"), ("geo", "ES"), ("geo", "EU27_2020"),
            ("na_item", "SRG_S14_S15"),
            ("sinceTimePeriod", "2010"),
        ],
        "unidade": "%",
        "periodicidade": "Anual",
        "subcat_dims": ["na_item"],
        "notas": "Capacidade de acumulação da entrada inicial (10-20% + impostos).",
    },
]


def decode_jsonstat(payload: dict) -> list[dict]:
    """Decode Eurostat JSON-stat 2.0 into flat list of dicts."""
    dim_ids = payload.get("id", [])
    sizes = payload.get("size", [])
    dims = payload.get("dimension", {})
    values = payload.get("value", {})

    # Build reverse index map for each dimension
    dim_codes = []
    dim_labels = []
    for d in dim_ids:
        cat = dims[d]["category"]
        idx_map = cat["index"]
        lbl_map = cat.get("label", {})
        if isinstance(idx_map, dict):
            ordered = [None] * len(idx_map)
            for code, pos in idx_map.items():
                ordered[pos] = code
        else:
            ordered = list(idx_map)
        dim_codes.append(ordered)
        dim_labels.append(lbl_map)

    # Precompute strides
    strides = [1] * len(sizes)
    for i in range(len(sizes) - 2, -1, -1):
        strides[i] = strides[i + 1] * sizes[i + 1]

    records = []
    for flat_idx_str, val in values.items():
        if val is None:
            continue
        flat_idx = int(flat_idx_str)
        rec = {"_value": float(val)}
        rem = flat_idx
        for i, d in enumerate(dim_ids):
            pos = rem // strides[i]
            rem = rem % strides[i]
            code = dim_codes[i][pos]
            rec[d] = code
            rec[f"{d}_label"] = dim_labels[i].get(code, code)
        records.append(rec)
    return records


def fetch_eurostat(cfg: dict, use_cache: bool = True) -> dict | None:
    EU_CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = EU_CACHE / f"{cfg['indicador_id']}.json"
    if use_cache and cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    url = f"{EUROSTAT_BASE}/{cfg['dataset']}"
    for attempt in range(3):
        try:
            r = requests.get(url, params=cfg["params"], headers=HEADERS, timeout=30)
            if r.status_code == 200:
                data = r.json()
                cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                return data
            # If strict filter returned 400/404, try minimal geo+sinceTimePeriod fallback
            if r.status_code in (400, 404) and attempt == 0:
                fallback_params = [p for p in cfg["params"] if p[0] in ("geo", "sinceTimePeriod", "nace_r2")]
                r2 = requests.get(url, params=fallback_params, headers=HEADERS, timeout=30)
                if r2.status_code == 200:
                    data = r2.json()
                    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    return data
                print(f"  [AVISO] {cfg['dataset']} HTTP {r.status_code} / fallback {r2.status_code}")
                return None
        except requests.RequestException as e:
            print(f"  [RETRY {attempt+1}] {cfg['dataset']}: {e}")
        time.sleep(1.5 * (attempt + 1))
    return None


def main():
    init_db()
    ts = now_iso()
    total_rows = 0

    with get_connection() as conn:
        for cfg in DATASETS:
            print(f"A recolher Eurostat [{cfg['dataset']}] -> {cfg['indicador_id']} ...")
            payload = fetch_eurostat(cfg)
            if not payload:
                print(f"  FALHOU: {cfg['dataset']}")
                continue

            recs = decode_jsonstat(payload)
            # Optional post-filter when fallback pulled wider dimensions
            allowed_filters = {}
            for k, v in cfg["params"]:
                if k not in ("sinceTimePeriod",):
                    allowed_filters.setdefault(k, set()).add(v)

            batch = []
            for rec in recs:
                # Filter softly: only enforce filter if key exists in record and requested values appear
                skip = False
                for k, allowed in allowed_filters.items():
                    if k in rec and rec[k] not in allowed:
                        # Check if requested codes existed at all in dataset dimension
                        dim_cats = payload.get("dimension", {}).get(k, {}).get("category", {}).get("index", {})
                        if any(a in dim_cats for a in allowed):
                            skip = True
                            break
                if skip:
                    continue

                geo = rec.get("geo", "PT")
                periodo = str(rec.get("time", ""))
                if not periodo:
                    continue

                sub_parts = []
                for sd in cfg["subcat_dims"]:
                    if sd in rec:
                        sub_parts.append(f"{sd}={rec[sd]}")
                # Avoid PK collisions if extra unrequested dimensions remained from fallback
                if not sub_parts:
                    extra = [
                        f"{d}={rec[d]}"
                        for d in payload.get("id", [])
                        if d not in ("geo", "time", "freq", "unit") and len(payload["dimension"][d]["category"]["index"]) > 1
                    ]
                    subcat = "|".join(extra) if extra else "Total"
                else:
                    subcat = "|".join(sub_parts)

                batch.append(
                    (geo, cfg["indicador_id"], periodo, subcat, rec["_value"], cfg["dataset"], ts)
                )

            register_indicator(
                conn,
                indicador_id=cfg["indicador_id"],
                nome=cfg["nome"],
                dimensao=cfg["dimensao"],
                camada=2,
                fonte="Eurostat",
                codigo_externo=cfg["dataset"],
                unidade=cfg["unidade"],
                periodicidade=cfg["periodicidade"],
                url_fonte=f"{EUROSTAT_BASE}/{cfg['dataset']}",
                notas=cfg["notas"],
            )
            n = upsert_macro_batch(conn, batch)
            conn.commit()
            total_rows += n
            print(f"  OK: {n} observações guardadas.")

    print(f"\nConcluído Eurostat! Total de observações macro guardadas: {total_rows}")


if __name__ == "__main__":
    main()
