import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "habitacao_pt.db"
CACHE_DIR = BASE_DIR / "cache_raw"
EXPORTS_DIR = BASE_DIR / "exports"
PRECOS_DB_PATH = BASE_DIR.parent / "cost_ref.db"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.8",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_name(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s


def extract_dtmn(geocod: str, allow_parish: bool = False) -> str | None:
    """
    Extract canonical 4-digit DGT municipality code (DTMN).
    - INE municipal codes are 7 chars: <NUTS3:3><DTMN:4> (e.g. '1941823' -> '1823').
    - Only accept 6-digit parish DTMNFR codes when allow_parish=True (e.g. RNAL establishment rows).
    """
    gc = str(geocod or "").strip()
    if len(gc) == 7 and gc[3:7].isdigit():
        return gc[3:7]
    if allow_parish and len(gc) == 6 and gc[:4].isdigit():
        return gc[:4]
    if len(gc) == 4 and gc.isdigit():
        return gc
    return None


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS municipios (
                dtmn TEXT PRIMARY KEY,
                nome TEXT NOT NULL,
                nome_norm TEXT NOT NULL,
                nuts1 TEXT,
                nuts2_cod TEXT,
                nuts2_2024 TEXT,
                nuts3_cod TEXT,
                nuts3_2024 TEXT,
                regiao_grupo TEXT,
                ine_geocod_2024 TEXT
            );

            CREATE TABLE IF NOT EXISTS catalogo_indicadores (
                indicador_id TEXT PRIMARY KEY,
                nome TEXT NOT NULL,
                dimensao TEXT NOT NULL,
                camada INTEGER NOT NULL DEFAULT 1,
                fonte TEXT NOT NULL,
                codigo_externo TEXT,
                unidade TEXT,
                periodicidade TEXT,
                url_fonte TEXT,
                notas TEXT,
                atualizado_em TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS observacoes_municipais (
                dtmn TEXT NOT NULL,
                indicador_id TEXT NOT NULL,
                periodo TEXT NOT NULL,
                subcategoria TEXT NOT NULL DEFAULT 'Total',
                valor REAL,
                origem_codigo TEXT,
                recolhido_em TEXT NOT NULL,
                PRIMARY KEY (dtmn, indicador_id, periodo, subcategoria),
                FOREIGN KEY (dtmn) REFERENCES municipios(dtmn),
                FOREIGN KEY (indicador_id) REFERENCES catalogo_indicadores(indicador_id)
            );

            CREATE TABLE IF NOT EXISTS observacoes_macro (
                geo TEXT NOT NULL,
                indicador_id TEXT NOT NULL,
                periodo TEXT NOT NULL,
                subcategoria TEXT NOT NULL DEFAULT 'Total',
                valor REAL,
                origem_codigo TEXT,
                recolhido_em TEXT NOT NULL,
                PRIMARY KEY (geo, indicador_id, periodo, subcategoria),
                FOREIGN KEY (indicador_id) REFERENCES catalogo_indicadores(indicador_id)
            );

            CREATE TABLE IF NOT EXISTS alojamento_local_anual (
                dtmn TEXT NOT NULL,
                ano INTEGER NOT NULL,
                n_estabelecimentos_acum INTEGER NOT NULL,
                n_novos_ano INTEGER NOT NULL,
                n_utentes_acum INTEGER NOT NULL,
                n_apartamentos_acum INTEGER NOT NULL,
                n_moradias_acum INTEGER NOT NULL,
                n_hospedagem_acum INTEGER NOT NULL,
                n_quartos_acum INTEGER NOT NULL,
                PRIMARY KEY (dtmn, ano),
                FOREIGN KEY (dtmn) REFERENCES municipios(dtmn)
            );

            CREATE TABLE IF NOT EXISTS validacao_externa_ihru (
                dtmn TEXT PRIMARY KEY,
                agregados_indignos_2018 INTEGER,
                agregados_elh_1direito INTEGER,
                investimento_elh_eur REAL,
                sem_abrigo_enipssa INTEGER,
                estado_elh TEXT,
                fonte_doc TEXT,
                atualizado_em TEXT,
                FOREIGN KEY (dtmn) REFERENCES municipios(dtmn)
            );

            CREATE TABLE IF NOT EXISTS terrenos_amostra (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dtmn TEXT NOT NULL,
                data_recolha TEXT NOT NULL,
                area_m2 REAL,
                preco_eur REAL,
                preco_m2 REAL,
                fonte_portal TEXT,
                notas TEXT,
                FOREIGN KEY (dtmn) REFERENCES municipios(dtmn)
            );

            CREATE TABLE IF NOT EXISTS metricas_derivadas (
                dtmn TEXT NOT NULL,
                ano INTEGER NOT NULL,
                indicador_id TEXT NOT NULL,
                valor REAL,
                formula TEXT,
                calculado_em TEXT NOT NULL,
                PRIMARY KEY (dtmn, ano, indicador_id),
                FOREIGN KEY (dtmn) REFERENCES municipios(dtmn)
            );

            CREATE INDEX IF NOT EXISTS idx_obs_mun_ind ON observacoes_municipais(indicador_id, periodo);
            CREATE INDEX IF NOT EXISTS idx_obs_mun_dtmn ON observacoes_municipais(dtmn, periodo);
            CREATE INDEX IF NOT EXISTS idx_obs_macro_ind ON observacoes_macro(indicador_id, geo, periodo);
            CREATE INDEX IF NOT EXISTS idx_metricas_ind ON metricas_derivadas(indicador_id, ano);
            """
        )


def register_indicator(
    conn: sqlite3.Connection,
    indicador_id: str,
    nome: str,
    dimensao: str,
    fonte: str,
    codigo_externo: str = "",
    unidade: str = "",
    periodicidade: str = "",
    url_fonte: str = "",
    notas: str = "",
    camada: int = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO catalogo_indicadores (
            indicador_id, nome, dimensao, camada, fonte, codigo_externo,
            unidade, periodicidade, url_fonte, notas, atualizado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(indicador_id) DO UPDATE SET
            nome=excluded.nome,
            dimensao=excluded.dimensao,
            camada=excluded.camada,
            fonte=excluded.fonte,
            codigo_externo=excluded.codigo_externo,
            unidade=excluded.unidade,
            periodicidade=excluded.periodicidade,
            url_fonte=excluded.url_fonte,
            notas=excluded.notas,
            atualizado_em=excluded.atualizado_em
        """,
        (
            indicador_id, nome, dimensao, camada, fonte, codigo_externo,
            unidade, periodicidade, url_fonte, notas, now_iso(),
        ),
    )


def upsert_municipal_batch(conn: sqlite3.Connection, rows: list[tuple]) -> int:
    """rows: [(dtmn, indicador_id, periodo, subcategoria, valor, origem_codigo, recolhido_em), ...]"""
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO observacoes_municipais (
            dtmn, indicador_id, periodo, subcategoria, valor, origem_codigo, recolhido_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dtmn, indicador_id, periodo, subcategoria) DO UPDATE SET
            valor=excluded.valor,
            origem_codigo=excluded.origem_codigo,
            recolhido_em=excluded.recolhido_em
        """,
        rows,
    )
    return len(rows)


def upsert_macro_batch(conn: sqlite3.Connection, rows: list[tuple]) -> int:
    """rows: [(geo, indicador_id, periodo, subcategoria, valor, origem_codigo, recolhido_em), ...]"""
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO observacoes_macro (
            geo, indicador_id, periodo, subcategoria, valor, origem_codigo, recolhido_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(geo, indicador_id, periodo, subcategoria) DO UPDATE SET
            valor=excluded.valor,
            origem_codigo=excluded.origem_codigo,
            recolhido_em=excluded.recolhido_em
        """,
        rows,
    )
    return len(rows)


def get_valid_dtmns(conn: sqlite3.Connection) -> set[str]:
    return {r["dtmn"] for r in conn.execute("SELECT dtmn FROM municipios").fetchall()}


def get_name_to_dtmn_map(conn: sqlite3.Connection) -> dict[str, str]:
    mapping = {}
    for r in conn.execute("SELECT dtmn, nome_norm FROM municipios").fetchall():
        mapping[r["nome_norm"]] = r["dtmn"]
    # Common spelling aliases across RNAL / IHRU / AT datasets
    aliases = {
        "ponte de sor": "1213",
        "vila da praia da vitoria": "4302",
        "praia da vitoria": "4302",
        "calheta s jorge": "4501",
        "calheta acores": "4501",
        "calheta madeira": "3101",
        "lagoa acores": "4201",
        "lagoa algarve": "0806",
        "vila velha de rodao": "0511",
    }
    for k, v in aliases.items():
        if v in mapping.values():
            mapping.setdefault(k, v)
    return mapping


def populate_municipios(db_path: Path = DB_PATH) -> int:
    """Populate canonical 308 Portuguese municipalities (NUTS 2024 + 4-digit DGT DTMN) from INE API."""
    cache_file = CACHE_DIR / "ine_municipios_nuts2024.json"
    if cache_file.exists():
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        url = "https://www.ine.pt/ine/json_indicador/pindica.jsp?op=2&varcd=0012248&lang=PT"
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        payload = r.json()
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    dados = payload[0]["Dados"]
    first_period = next(iter(dados.values()))

    nuts1_names = {}
    nuts2_names = {}
    nuts3_names = {}
    munis = {}

    for row in first_period:
        gc = str(row.get("geocod", "")).strip()
        gd = str(row.get("geodsg", "")).strip()
        if not gc or not gd:
            continue
        if len(gc) == 1:
            nuts1_names[gc] = gd
        elif len(gc) == 2 and gc != "PT":
            nuts2_names[gc] = gd
        elif len(gc) == 3:
            nuts3_names[gc] = gd
        elif len(gc) == 7 and gc[3:7].isdigit():
            dtmn = gc[3:7]
            munis[dtmn] = (gc, gd)

    regiao_map = {"1": "Continente", "2": "RAA", "3": "RAM"}

    with get_connection(db_path) as conn:
        for dtmn, (gc, nome) in sorted(munis.items()):
            n1 = gc[:1]
            n2 = gc[:2]
            n3 = gc[:3]
            conn.execute(
                """
                INSERT INTO municipios (
                    dtmn, nome, nome_norm, nuts1, nuts2_cod, nuts2_2024,
                    nuts3_cod, nuts3_2024, regiao_grupo, ine_geocod_2024
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dtmn) DO UPDATE SET
                    nome=excluded.nome,
                    nome_norm=excluded.nome_norm,
                    nuts1=excluded.nuts1,
                    nuts2_cod=excluded.nuts2_cod,
                    nuts2_2024=excluded.nuts2_2024,
                    nuts3_cod=excluded.nuts3_cod,
                    nuts3_2024=excluded.nuts3_2024,
                    regiao_grupo=excluded.regiao_grupo,
                    ine_geocod_2024=excluded.ine_geocod_2024
                """,
                (
                    dtmn,
                    nome,
                    normalize_name(nome),
                    nuts1_names.get(n1, n1),
                    n2,
                    nuts2_names.get(n2, n2),
                    n3,
                    nuts3_names.get(n3, n3),
                    regiao_map.get(n1, "Outro"),
                    gc,
                ),
            )
        conn.commit()

    return len(munis)


if __name__ == "__main__":
    init_db()
    n = populate_municipios()
    with get_connection() as conn:
        counts = conn.execute(
            "SELECT regiao_grupo, COUNT(*) AS n FROM municipios GROUP BY regiao_grupo ORDER BY n DESC"
        ).fetchall()
        viseu = conn.execute("SELECT * FROM municipios WHERE dtmn = '1823'").fetchone()
    print(f"Base de dados inicializada em: {DB_PATH}")
    print(f"Total de municípios carregados: {n}")
    for c in counts:
        print(f"  {c['regiao_grupo']}: {c['n']}")
    if viseu:
        print(f"Exemplo DTMN 1823: {viseu['nome']} | {viseu['nuts3_2024']} | {viseu['nuts2_2024']} ({viseu['regiao_grupo']})")
