import csv
import json
import re
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
INDEX_HTML = BASE_DIR / "index.html"
CORTE_CSV = ROOT_DIR / "observatorio_habitacao" / "exports" / "corte_transversal_308_municipios.csv"
PAINEL_CSV = ROOT_DIR / "observatorio_habitacao" / "exports" / "painel_anual_2011_2025.csv"
PRECOS_DB = ROOT_DIR / "cost_ref.db"


def f(v, dec=2):
    if v is None or str(v).strip() == "":
        return None
    try:
        x = float(str(v).replace(",", "."))
        return round(x, dec) if dec is not None else int(round(x))
    except ValueError:
        return None


def build_payload() -> dict:
    muns = []
    with CORTE_CSV.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            muns.append([
                r["dtmn"],
                r["municipio"],
                r["nuts2_2024"],
                r["nuts3_2024"],
                f(r.get("ine_pop_residente"), 0),
                f(r.get("ine_vendas_mediana_m2"), 0),
                f(r.get("ine_vendas_novos_m2"), 0),
                f(r.get("ine_vendas_existentes_m2"), 0),
                f(r.get("ine_avaliacao_bancaria_m2"), 0),
                f(r.get("ine_rendas_mediana_m2"), 2),
                f(r.get("ine_rendimento_liquido_irs"), 0),
                f(r.get("taxa_esforco_compra_pct"), 1),
                f(r.get("taxa_esforco_renda_pct"), 1),
                f(r.get("yield_bruta_arrendamento_pct"), 2),
                f(r.get("barreira_entrada_meses"), 1),
                f(r.get("valor_residual_solo_m2"), 0),
                f(r.get("pressao_al_pct"), 2),
                f(r.get("ine_prop_edif_reparacao"), 1),
                f(r.get("ine_prop_alojamentos_vagos"), 1),
                f(r.get("ine_fogos_licenciados_novos"), 0),
                f(r.get("ine_fogos_concluidos_novos"), 0),
                f(r.get("racio_execucao_obra_lag2"), 2),
                f(r.get("ine_prop_sobrelotados"), 1),
                f(r.get("price_to_income_anos"), 1),
                f(r.get("rnal_al_estabelecimentos"), 0),
            ])

    years = [2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025]
    hist = {}
    with PAINEL_CSV.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            ano = int(r["ano"])
            if ano not in years:
                continue
            code = r["dtmn"]
            idx = years.index(ano)
            if code not in hist:
                hist[code] = [[None] * len(years), [None] * len(years), [None] * len(years)]
            hist[code][0][idx] = f(r.get("ine_vendas_mediana_m2"), 0)
            hist[code][1][idx] = f(r.get("ine_fogos_licenciados_novos"), 0)
            hist[code][2][idx] = f(r.get("ine_fogos_concluidos_novos"), 0)

    ine_rows = []
    ine_latest = None
    if PRECOS_DB.exists():
        conn = sqlite3.connect(PRECOS_DB)
        ine_rows = conn.execute(
            """
            SELECT substr(periodo, 1, 4) as ano,
                   ROUND(AVG(total), 1), ROUND(AVG(materiais), 1), ROUND(AVG(mao_de_obra), 1)
            FROM indices_ine
            WHERE periodo >= '2015-01'
            GROUP BY substr(periodo, 1, 4)
            ORDER BY ano
            """
        ).fetchall()
        ine_latest = conn.execute(
            "SELECT periodo, periodo_label, total, materiais, mao_de_obra FROM indices_ine ORDER BY periodo DESC LIMIT 1"
        ).fetchone()
        conn.close()

    return {
        "years": years,
        "muns": muns,
        "hist": hist,
        "ine": [list(r) for r in ine_rows],
        "ine_latest": list(ine_latest) if ine_latest else None,
        "cost_ref": {"obra_nova": 1234.17, "reab_profunda": 684.69, "reab_energetica": 322.48},
    }


def main():
    if not INDEX_HTML.exists():
        raise FileNotFoundError(f"Não encontrado: {INDEX_HTML}")
    payload = build_payload()
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    html = INDEX_HTML.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(/\*__DATA_START__\*/).*?(/\*__DATA_END__\*/)",
        lambda m: f"{m.group(1)}{data_json}{m.group(2)}",
        html,
        count=1,
        flags=re.S,
    )
    if count != 1:
        raise RuntimeError("Marcadores /*__DATA_START__*/ ... /*__DATA_END__*/ não encontrados em index.html.")
    INDEX_HTML.write_text(updated, encoding="utf-8")
    print(f"Atualizado {INDEX_HTML.name} com {len(payload['muns'])} municípios e {len(payload['ine'])} anos INE ({len(updated):,} bytes).")


if __name__ == "__main__":
    main()
