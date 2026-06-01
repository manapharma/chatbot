import re, json, logging, argparse, sys, os, hashlib, shutil
from pathlib import Path
from datetime import datetime
from typing import Optional, Tuple, List, Dict
from dotenv import load_dotenv
import pandas as pd
import requests
import psycopg2

load_dotenv("/opt/rnd_pipeline/.env")

LOG_DIR = Path(os.getenv("LOG_DIR", "/opt/rnd_pipeline/logs"))
LOG_DIR.mkdir(parents=True, exist_ok=True)
log = logging.getLogger("rnd.pipeline")
log.setLevel(logging.INFO)
if not log.handlers:
    _fmt = logging.Formatter("%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
    _fh  = logging.FileHandler(LOG_DIR / "pipeline.log", encoding="utf-8")
    _fh.setFormatter(_fmt)
    _sh  = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(_fmt)
    log.addHandler(_fh)
    log.addHandler(_sh)
    log.propagate = False

AZURE_PG = dict(
    host=os.getenv("PG_HOST"), port=int(os.getenv("PG_PORT", 5432)),
    dbname=os.getenv("PG_DBNAME"), user=os.getenv("PG_USER"),
    password=os.getenv("PG_PASSWORD"), sslmode=os.getenv("PG_SSLMODE", "require"),
)
OLLAMA_URL    = os.getenv("OLLAMA_URL",    "http://localhost:11434")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral")
EMBED_MODEL   = os.getenv("EMBED_MODEL",   "mxbai-embed-large")
EMBED_DIM     = int(os.getenv("EMBED_DIM", 1024))
AI_CONF_MIN   = int(os.getenv("AI_CONFIDENCE_ACCEPT", 90))
OUTPUT_DIR    = Path(os.getenv("OUTPUT_DIR",    "/opt/rnd_pipeline/output"))
PROCESSED_DIR = Path(os.getenv("PROCESSED_DIR", "/opt/rnd_pipeline/data/processed"))
FAILED_DIR    = Path(os.getenv("FAILED_DIR",    "/opt/rnd_pipeline/data/failed"))
for d in [OUTPUT_DIR, PROCESSED_DIR, FAILED_DIR]:
    d.mkdir(parents=True, exist_ok=True)

COLUMN_MAP = {
    "project code":"project_code","stage":"stage","exp no":"exp_no","lnb":"lnb",
    "startdate":"start_date","start date":"start_date",
    "exp_react_type":"reaction_type","exp react type":"reaction_type",
    "category":"category","purpose":"purpose","aim":"aim",
    "input source":"input_source",
    "input":"input","output":"output","wet wt":"wet_wt",
    "theoretical yield":"theoretical_yield","target yield":"target_yield",
    "actual yield":"actual_yield","achieved yield":"achieved_yield",
    "reaction temp":"reaction_temp","reaction hrs":"reaction_hrs",
    "cycle time":"cycle_time","dry wt":"dry_wt",
    "lod":"lod","purity":"purity","assay":"assay",
    "observation":"observation","conclusion":"conclusion","remarks":"remarks",
    "status":"status","allocated to":"allocated_to",
    "known imp":"known_imp","unknown imp":"unknown_imp",
    "material name":"material_name","material catg":"material_catg",
    "material qty":"material_qty","material input source":"material_source",
}

REACTION_TYPES = {
    "friedal craft":"Friedel-Crafts Acylation","friedel craft":"Friedel-Crafts Acylation",
    "friedel-crafts":"Friedel-Crafts Acylation","nucleophilic":"Nucleophilic Substitution",
    "substitution":"Nucleophilic Substitution","diazotiz":"Diazotization",
    "enzymatic":"Enzymatic Reaction","mannich":"Mannich Reaction",
    "purification":"Purification","amine protect":"Amine Protection",
    "bromin":"Bromination","condens":"Condensation",
    "cycliz":"Cyclization","cyclisa":"Cyclization",
    "oxidation":"Oxidation","esterif":"Esterification",
    "hydrogenation":"Hydrogenation","fluoron":"Fluoronation",
    "recrystal":"Recrystallization","protection":"Protection",
    "acid base":"Acid-Base Treatment",
}

VALID_STATUSES = {
    "completed","discarded","in progress","on hold",
    "failed","pending","ongoing","cancelled","useful",
}

NULL_SET = {"",".","-","na","n/a","nan","none","nil","---","--- --- ---","--- --- --- ","[]"}

def normalise_headers(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = [COLUMN_MAP.get(str(c).lower().strip(), str(c).lower().strip()) for c in df.columns]
    return df

def file_checksum(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def is_null(v) -> bool:
    if v is None: return True
    if isinstance(v, float) and pd.isna(v): return True
    return str(v).strip().lower() in NULL_SET

def clean_text(v) -> Optional[str]:
    if is_null(v): return None
    s = re.sub(r"[ \t]{2,}", " ", str(v).strip())
    return s if (len(s) >= 2 and re.search(r"[a-zA-Z0-9]", s)) else None

def clean_num(v) -> Optional[float]:
    if is_null(v): return None
    if isinstance(v, (int, float)): return round(float(v), 6)
    s = re.sub(r"[%,\s]", "", str(v))
    m = re.search(r"-?\d+\.?\d*", s)
    return round(float(m.group()), 6) if m else None

def clean_status(v) -> Optional[str]:
    if is_null(v): return None
    s = str(v).strip().lower()
    for val in VALID_STATUSES:
        if val in s: return val.upper()
    return str(v).strip().upper() or None

def clean_reaction_type(v) -> Optional[str]:
    if is_null(v): return None
    s = str(v).lower()
    for key, name in REACTION_TYPES.items():
        if key in s: return name
    return str(v).strip().title()

def parse_date(v) -> Optional[str]:
    if is_null(v): return None
    try:
        if hasattr(v, "strftime"): return v.strftime("%Y-%m-%d")
        ts = pd.to_datetime(str(v), dayfirst=True)
        return None if pd.isnull(ts) else ts.strftime("%Y-%m-%d")
    except Exception:
        return None

# ── Temperature parser ────────────────────────────────────────────────────────
_RNG_WORD = re.compile(r"(-?\d+\.?\d*)\s*(?:to|–|—)\s*(-?\d+\.?\d*)", re.I)
_RNG_DASH = re.compile(r"^(-?\d+\.?\d*)\s*-\s*(\d+\.?\d*)")
_ONE_NUM  = re.compile(r"(-?\d+\.?\d*)")
_RT_RE    = re.compile(r"\bRT\b|\broom\s*temp", re.I)
_DEG      = re.compile(r"°[cCfF]?|degrees?\s*[cCfF]?|\s*[cC]$", re.I)

def parse_temperature(raw) -> Tuple[Optional[float], Optional[float], bool]:
    if is_null(raw): return None, None, False
    # Timestamp → Excel date trap: month=start, year%100=end
    if hasattr(raw, "month") and hasattr(raw, "year"):
        s, e = float(raw.month), float(raw.year % 100)
        log.info(f"Temp date trap: {raw} → {s}–{e}°C")
        return s, e, False
    t = str(raw).strip()
    # Date string "2026-10-05"
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/]\d{2}", t)
    if m:
        s, e = float(m.group(2)), float(int(m.group(1)) % 100)
        return s, e, False
    # Strip degree symbols for matching
    t2 = _DEG.sub("", t).strip()
    # "X to Y" or "X TO Y"
    m = _RNG_WORD.search(t2)
    if m: return float(m.group(1)), float(m.group(2)), False
    # "X-Y"
    m = _RNG_DASH.match(t2.replace(" ", ""))
    if m: return float(m.group(1)), float(m.group(2)), False
    # Room temp
    if _RT_RE.search(t) and not re.search(r"\d", t): return 20.0, 30.0, False
    # Single number
    m = _ONE_NUM.search(t2)
    if m: v = float(m.group(1)); return v, v, False
    # Complex free text → AI
    return None, None, True

# ── Reaction hrs parser ───────────────────────────────────────────────────────
def parse_reaction_hrs(raw) -> Tuple[Optional[float], Optional[float]]:
    if is_null(raw): return None, None
    # Timestamp Excel date trap: day=start, month=end
    if hasattr(raw, "day") and hasattr(raw, "month"):
        s, e = float(raw.day), float(raw.month)
        log.info(f"Hrs date trap: {raw} → {s}–{e}h")
        return s, e
    if isinstance(raw, (int, float)): return float(raw), float(raw)
    s = str(raw).strip()
    # "X-Y", "X to Y", "X and Y", "X & Y"
    m = re.search(r"(\d+\.?\d*)\s*(?:-|to|and|&)\s*(\d+\.?\d*)", s, re.I)
    if m: return float(m.group(1)), float(m.group(2))
    # Single number (with or without hrs/hours suffix)
    m = re.search(r"(\d+\.?\d*)", s)
    if m: v = float(m.group(1)); return v, v
    return None, None

# ── Cycle time parser ─────────────────────────────────────────────────────────
def parse_cycle_time(raw) -> Optional[float]:
    if is_null(raw): return None
    # Timestamp Excel date trap: avg(day, month)
    if hasattr(raw, "day") and hasattr(raw, "month"):
        avg = round((float(raw.day) + float(raw.month)) / 2, 2)
        log.info(f"Cycle date trap: {raw} → {avg}h")
        return avg
    if isinstance(raw, (int, float)): return float(raw)
    s = str(raw).strip()
    m = re.search(r"(\d+\.?\d*)\s*(?:-|to|and|&)\s*(\d+\.?\d*)", s, re.I)
    if m: return round((float(m.group(1)) + float(m.group(2))) / 2, 2)
    m = re.search(r"(\d+\.?\d*)", s)
    if m: return float(m.group(1))
    return None

# ── Impurity parser ───────────────────────────────────────────────────────────
def parse_impurities(raw, imp_type: str, exp_id: str) -> List[Dict]:
    if is_null(raw): return []
    s = str(raw).strip()
    if s in NULL_SET or s == "[]": return []
    results = []

    # JSON array: [{"KImp":"name","KRRT":"1.2","KRT":"7.4","KValue":"0.34%"}]
    if s.startswith("["):
        try:
            items = json.loads(s)
            for item in items:
                name = str(item.get("KImp", item.get("name", ""))).strip()
                if not name: continue
                val_raw = str(item.get("KValue", item.get("value", ""))).strip()
                val_pct = None
                try: val_pct = float(val_raw.replace("%","").strip())
                except: pass
                results.append({
                    "experiment_id": exp_id, "imp_type": imp_type,
                    "name": name,
                    "rrt":  _safe_float(item.get("KRRT", item.get("rrt"))),
                    "rt":   _safe_float(item.get("KRT",  item.get("rt"))),
                    "value_pct": val_pct, "raw_value": val_raw,
                })
            return results
        except Exception:
            pass

    # Legacy / SMUI: "NAME-RRT-RT-VALUE --- NAME2-RRT2-RT2-VALUE2"
    # Split on " --- " first
    tokens = [t.strip() for t in re.split(r'\s*---\s*', s) if t.strip() and t.strip() != "---"]
    for token in tokens:
        # SMUI 1-2.410-0.467-1.10 style
        m = re.match(r"^(.+?)\s*-\s*(\d+\.?\d*)\s*-\s*(\d+\.?\d*)\s*-\s*(\d+\.?\d*)\s*$", token)
        if m:
            val_raw = m.group(4).strip()
            val_pct = None
            try: val_pct = float(val_raw)
            except: pass
            results.append({
                "experiment_id": exp_id, "imp_type": imp_type,
                "name": m.group(1).strip(),
                "rrt":  _safe_float(m.group(2)),
                "rt":   _safe_float(m.group(3)),
                "value_pct": val_pct, "raw_value": val_raw,
            })

    # Multi SMUI on one line: "SMUI 1-... SMUI 2-..."
    if not results:
        for m in re.finditer(r"((?:SMUI|RTG|RRT)\s*\S+)\s*-\s*(\d+\.?\d*)\s*-\s*(\d+\.?\d*)\s*-\s*(\d+\.?\d*)", s, re.I):
            val_pct = None
            try: val_pct = float(m.group(4))
            except: pass
            results.append({
                "experiment_id": exp_id, "imp_type": imp_type,
                "name": m.group(1).strip(),
                "rrt":  _safe_float(m.group(2)),
                "rt":   _safe_float(m.group(3)),
                "value_pct": val_pct, "raw_value": m.group(4),
            })

    return results

def _safe_float(v) -> Optional[float]:
    if v is None: return None
    try: return float(str(v).strip())
    except: return None

# ── AI fallback ───────────────────────────────────────────────────────────────
_TEMP_PROMPT = ('Extract start and end temperature in Celsius from this lab text.\n'
                'Text: "{text}"\n'
                'Return ONLY JSON: {{"start_temp":<number|null>,"end_temp":<number|null>,"confidence":<0-100>}}')

def ai_parse_temperature(raw: str) -> Tuple[Optional[float], Optional[float], int]:
    try:
        r = requests.post(f"{OLLAMA_URL}/api/generate",
            json={"model": MISTRAL_MODEL, "prompt": _TEMP_PROMPT.format(text=str(raw)[:300]),
                  "stream": False, "options": {"temperature": 0, "num_predict": 100}},
            timeout=30)
        if r.status_code == 200:
            resp = r.json().get("response", "")
            m = re.search(r"\{[^}]+\}", resp, re.DOTALL)
            if m:
                d    = json.loads(m.group())
                st   = _safe_float(d.get("start_temp"))
                en   = _safe_float(d.get("end_temp"))
                conf = int(d.get("confidence", 0))
                return st, en, conf
    except Exception as e:
        log.error(f"AI temp failed: {e}")
    return None, None, 0

# ── Embedding ─────────────────────────────────────────────────────────────────
def embed(text: str, is_query: bool = False) -> Optional[List[float]]:
    if is_query:
        text = f"Represent this sentence for searching relevant passages: {text}"
    for timeout in [60, 120]:
        try:
            r = requests.post(f"{OLLAMA_URL}/api/embeddings",
                json={"model": EMBED_MODEL, "prompt": text}, timeout=timeout)
            if r.status_code == 200:
                vec = r.json().get("embedding")
                if vec and len(vec) == EMBED_DIM: return vec
        except requests.exceptions.Timeout:
            continue
        except Exception as e:
            log.error(f"Embed error: {e}"); break
    return None

# ── Narrative ─────────────────────────────────────────────────────────────────
def build_narrative(rec: dict, known: List[Dict], unknown: List[Dict]) -> str:
    p = []
    p.append(f"Experiment {rec.get('experiment_id')} project {rec.get('project_code')} stage {rec.get('stage')}.")
    if rec.get("reaction_type"):  p.append(f"Reaction type: {rec['reaction_type']}.")
    if rec.get("aim"):             p.append(f"Aim: {rec['aim']}.")
    if rec.get("category"):        p.append(f"Category: {rec['category']}.")
    st = rec.get("start_temp"); en = rec.get("end_temp")
    if st is not None and en is not None:
        p.append(f"Temperature: {st}°C to {en}°C." if st != en else f"Temperature: {st}°C.")
    if rec.get("temp_flag"):       p.append(f"Temperature flag: {rec['temp_flag']}.")
    s_hr = rec.get("reaction_start_hr"); e_hr = rec.get("reaction_end_hr")
    if s_hr is not None:
        p.append(f"Reaction time: {s_hr} to {e_hr} hours." if s_hr != e_hr else f"Reaction time: {s_hr} hours.")
    if rec.get("cycle_time_hrs"):  p.append(f"Cycle time: {rec['cycle_time_hrs']} hours.")
    if rec.get("input"):           p.append(f"Input: {rec['input']}.")
    if rec.get("theoretical_yield"): p.append(f"Theoretical yield: {rec['theoretical_yield']}.")
    if rec.get("actual_yield"):    p.append(f"Actual yield: {rec['actual_yield']}.")
    if rec.get("actual_yield_pct"):p.append(f"Yield efficiency: {rec['actual_yield_pct']:.1f}%.")
    if rec.get("achieved_yield"):  p.append(f"Achieved yield: {rec['achieved_yield']}.")
    if rec.get("purity"):          p.append(f"Purity: {rec['purity']}%.")
    if rec.get("assay"):           p.append(f"Assay: {rec['assay']}%.")
    if rec.get("lod"):             p.append(f"LOD: {rec['lod']}%.")
    if known:
        names = ", ".join(i["name"] for i in known if i.get("name"))
        p.append(f"Known impurities: {names}.")
        vals = [f"{i['name']} {i['value_pct']}%" for i in known if i.get("name") and i.get("value_pct") is not None]
        if vals: p.append(f"Impurity levels: {', '.join(vals)}.")
    else:
        p.append("No known impurities detected.")
    if unknown:
        p.append(f"{len(unknown)} unknown impurity peak(s) detected.")
    if rec.get("observation"):     p.append(f"Observation: {rec['observation']}.")
    if rec.get("conclusion"):      p.append(f"Conclusion: {rec['conclusion']}.")
    if rec.get("status"):          p.append(f"Status: {rec['status']}.")
    if rec.get("allocated_to"):    p.append(f"Scientist: {rec['allocated_to']}.")
    return " ".join(p)

# ── Sheet detection ───────────────────────────────────────────────────────────
def detect_sheets(xls: pd.ExcelFile) -> Tuple[List[str], List[str]]:
    exp, mat = [], []
    for name in xls.sheet_names:
        try:
            df = xls.parse(name, nrows=1, header=0)
            if df.empty: continue
            cols = {str(c).lower().strip() for c in df.columns}
            if "material name" in cols or "material catg" in cols:
                mat.append(name)
            elif "exp no" in cols and ("reaction temp" in cols or "achieved yield" in cols):
                exp.append(name)
        except Exception:
            pass
    log.info(f"Detected: {exp} exp | {mat} mat")
    return exp, mat

# ── Row processor ─────────────────────────────────────────────────────────────
def process_row(row: dict, sheet: str, idx: int, src: str):
    raw_id = row.get("exp_no","")
    exp_id = clean_text(str(raw_id)) if not is_null(raw_id) else None
    if not exp_id:
        exp_id = f"{row.get('project_code','UNK')}-{row.get('stage','X')}-{sheet}-R{idx:04d}"

    rec = {
        "experiment_id": exp_id,
        "source_sheet":  sheet,
        "source_file":   Path(src).name,
        "project_code":  clean_text(row.get("project_code")),
        "stage":         clean_text(row.get("stage")),
        "lnb":           clean_text(row.get("lnb")),
        "start_date":    parse_date(row.get("start_date")),
        "reaction_type": clean_reaction_type(row.get("reaction_type")),
        "category":      clean_text(row.get("category")),
        "purpose":       clean_text(row.get("purpose")),
        "aim":           clean_text(row.get("aim")),
        "input_source":  clean_text(row.get("input_source")),
        # Quantities — brought as-is from Excel, no unit assumptions
        "input":              clean_num(row.get("input")),
        "output":             clean_num(row.get("output")),
        "wet_wt":             clean_num(row.get("wet_wt")),
        "theoretical_yield":  clean_num(row.get("theoretical_yield")),
        "target_yield":       clean_num(row.get("target_yield")),
        "actual_yield":       clean_num(row.get("actual_yield")),
        "achieved_yield":     clean_num(row.get("achieved_yield")),
        "dry_wt":             clean_num(row.get("dry_wt")),
        "lod":                clean_num(row.get("lod")),
        "purity":             clean_num(row.get("purity")),
        "assay":              clean_num(row.get("assay")),
        "observation":  clean_text(row.get("observation")),
        "conclusion":   clean_text(row.get("conclusion")),
        "remarks":      clean_text(row.get("remarks")),
        "status":       clean_status(row.get("status")),
        "allocated_to": clean_text(row.get("allocated_to")),
    }

    # actual_yield_pct = actual / theoretical * 100
    if rec["actual_yield"] and rec["theoretical_yield"] and rec["theoretical_yield"] > 0:
        rec["actual_yield_pct"] = round(rec["actual_yield"] / rec["theoretical_yield"] * 100, 2)

    # Temperature
    qreasons = []
    s_temp, e_temp, needs_ai = parse_temperature(row.get("reaction_temp"))
    if needs_ai and not is_null(row.get("reaction_temp")):
        s_temp, e_temp, conf = ai_parse_temperature(str(row["reaction_temp"]))
        if conf < AI_CONF_MIN:
            qreasons.append(f"AI temp conf={conf} for {row['reaction_temp']!r}")
            s_temp = e_temp = None

    temp_flag = None
    if s_temp is not None and e_temp is not None:
        spread = abs(e_temp - s_temp)
        if spread > 25:
            temp_flag = "QUARANTINE"
            qreasons.append(f"Temp spread {spread:.1f}°C")
            s_temp = e_temp = None
        elif spread > 10:
            temp_flag = "HIGH_VOLATILITY"

    rec["start_temp"] = s_temp
    rec["end_temp"]   = e_temp
    if temp_flag: rec["temp_flag"] = temp_flag

    # Reaction hours
    s_hr, e_hr = parse_reaction_hrs(row.get("reaction_hrs"))
    rec["reaction_start_hr"] = s_hr
    rec["reaction_end_hr"]   = e_hr

    # Cycle time
    rec["cycle_time_hrs"] = parse_cycle_time(row.get("cycle_time"))

    # Impurities
    known_imps   = parse_impurities(row.get("known_imp"),   "known",   exp_id)
    unknown_imps = parse_impurities(row.get("unknown_imp"), "unknown", exp_id)

    # Null eradication
    clean_rec = {k: v for k, v in rec.items() if v is not None}

    quarantine = None
    if qreasons:
        quarantine = {"experiment_id": exp_id, "source_sheet": sheet,
                      "reasons": qreasons,
                      "raw_row": {k: str(v) for k, v in row.items()}}

    return clean_rec, known_imps, unknown_imps, quarantine

def process_material(row: dict) -> Optional[dict]:
    name   = clean_text(row.get("material_name"))
    exp_no = clean_text(str(row.get("exp_no","")))
    if not name or not exp_no: return None
    r = {"exp_no": exp_no, "material_name": name,
         "material_catg":   clean_text(row.get("material_catg")),
         "material_qty":    clean_num(row.get("material_qty")),
         "material_source": clean_text(row.get("material_source"))}
    return {k: v for k, v in r.items() if v is not None}

# ── DB schema ─────────────────────────────────────────────────────────────────
SCHEMA_SQL = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS experiments (
    id                SERIAL PRIMARY KEY,
    experiment_id     TEXT UNIQUE NOT NULL,
    source_sheet      TEXT, source_file TEXT,
    project_code      TEXT, stage TEXT, lnb TEXT, start_date DATE,
    reaction_type     TEXT, category TEXT, purpose TEXT, aim TEXT, input_source TEXT,
    input             NUMERIC, output NUMERIC, wet_wt NUMERIC, dry_wt NUMERIC,
    theoretical_yield NUMERIC, target_yield NUMERIC,
    actual_yield      NUMERIC, achieved_yield NUMERIC,
    actual_yield_pct  NUMERIC,
    start_temp        NUMERIC, end_temp NUMERIC, temp_flag TEXT,
    reaction_start_hr NUMERIC, reaction_end_hr NUMERIC, cycle_time_hrs NUMERIC,
    lod NUMERIC, purity NUMERIC, assay NUMERIC,
    observation TEXT, conclusion TEXT, remarks TEXT,
    status TEXT, allocated_to TEXT,
    experiment_data   JSONB,
    narrative         TEXT,
    narrative_vector  VECTOR({EMBED_DIM}),
    created_at        TIMESTAMPTZ DEFAULT NOW(),
    updated_at        TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS experiment_impurities (
    id            SERIAL PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    imp_type      TEXT NOT NULL CHECK (imp_type IN ('known','unknown')),
    name          TEXT, rrt NUMERIC, rt NUMERIC,
    value_pct     NUMERIC, raw_value TEXT,
    FOREIGN KEY (experiment_id) REFERENCES experiments(experiment_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS experiment_materials (
    id            SERIAL PRIMARY KEY,
    exp_no        TEXT NOT NULL,
    material_name TEXT, material_catg TEXT, material_qty NUMERIC, material_source TEXT,
    FOREIGN KEY (exp_no) REFERENCES experiments(experiment_id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id SERIAL PRIMARY KEY, source_file TEXT,
    file_checksum TEXT UNIQUE, run_at TIMESTAMPTZ DEFAULT NOW(),
    total_input INT, clean_count INT, quarantine_count INT,
    material_count INT, impurity_count INT, status TEXT
);

CREATE INDEX IF NOT EXISTS idx_exp_project    ON experiments(project_code);
CREATE INDEX IF NOT EXISTS idx_exp_stage      ON experiments(stage);
CREATE INDEX IF NOT EXISTS idx_exp_status     ON experiments(status);
CREATE INDEX IF NOT EXISTS idx_exp_purity     ON experiments(purity);
CREATE INDEX IF NOT EXISTS idx_exp_yield_act  ON experiments(actual_yield_pct);
CREATE INDEX IF NOT EXISTS idx_exp_start_temp ON experiments(start_temp);
CREATE INDEX IF NOT EXISTS idx_exp_end_temp   ON experiments(end_temp);
CREATE INDEX IF NOT EXISTS idx_exp_data       ON experiments USING GIN(experiment_data);
CREATE INDEX IF NOT EXISTS idx_imp_exp        ON experiment_impurities(experiment_id);
CREATE INDEX IF NOT EXISTS idx_imp_type       ON experiment_impurities(imp_type);
CREATE INDEX IF NOT EXISTS idx_imp_name       ON experiment_impurities(name);
CREATE INDEX IF NOT EXISTS idx_mat_exp        ON experiment_materials(exp_no);
CREATE INDEX IF NOT EXISTS idx_run_cs         ON pipeline_runs(file_checksum);
"""

INSERT_EXP = """
INSERT INTO experiments (
    experiment_id, source_sheet, source_file, project_code, stage, lnb, start_date,
    reaction_type, category, purpose, aim, input_source,
    input, output, wet_wt, dry_wt,
    theoretical_yield, target_yield, actual_yield, achieved_yield, actual_yield_pct,
    start_temp, end_temp, temp_flag,
    reaction_start_hr, reaction_end_hr, cycle_time_hrs,
    lod, purity, assay,
    observation, conclusion, remarks, status, allocated_to,
    experiment_data, narrative, narrative_vector
) VALUES (
    %(experiment_id)s,%(source_sheet)s,%(source_file)s,%(project_code)s,%(stage)s,%(lnb)s,%(start_date)s,
    %(reaction_type)s,%(category)s,%(purpose)s,%(aim)s,%(input_source)s,
    %(input)s,%(output)s,%(wet_wt)s,%(dry_wt)s,
    %(theoretical_yield)s,%(target_yield)s,%(actual_yield)s,%(achieved_yield)s,%(actual_yield_pct)s,
    %(start_temp)s,%(end_temp)s,%(temp_flag)s,
    %(reaction_start_hr)s,%(reaction_end_hr)s,%(cycle_time_hrs)s,
    %(lod)s,%(purity)s,%(assay)s,
    %(observation)s,%(conclusion)s,%(remarks)s,%(status)s,%(allocated_to)s,
    %(experiment_data)s::jsonb,%(narrative)s,%(narrative_vector)s::vector
)
ON CONFLICT (experiment_id) DO UPDATE SET
    experiment_data=EXCLUDED.experiment_data, narrative=EXCLUDED.narrative,
    narrative_vector=EXCLUDED.narrative_vector, updated_at=NOW();
"""

INSERT_IMP = """
INSERT INTO experiment_impurities (experiment_id,imp_type,name,rrt,rt,value_pct,raw_value)
VALUES (%(experiment_id)s,%(imp_type)s,%(name)s,%(rrt)s,%(rt)s,%(value_pct)s,%(raw_value)s);
"""

INSERT_MAT = """
INSERT INTO experiment_materials (exp_no,material_name,material_catg,material_qty,material_source)
VALUES (%(exp_no)s,%(material_name)s,%(material_catg)s,%(material_qty)s,%(material_source)s)
ON CONFLICT DO NOTHING;
"""

INSERT_RUN = """
INSERT INTO pipeline_runs
    (source_file,file_checksum,total_input,clean_count,quarantine_count,material_count,impurity_count,status)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
ON CONFLICT (file_checksum) DO UPDATE SET status=EXCLUDED.status;
"""

def get_conn(): return psycopg2.connect(**AZURE_PG)

def already_processed(conn, cs):
    with conn.cursor() as c:
        c.execute("SELECT 1 FROM pipeline_runs WHERE file_checksum=%s AND status='SUCCESS'",(cs,))
        return c.fetchone() is not None

def init_schema(conn):
    with conn.cursor() as c: c.execute(SCHEMA_SQL)
    conn.commit()

def insert_all(conn, exps, imps, mats):
    with conn.cursor() as c:
        for rec in exps:
            vec = rec.get("narrative_vector")
            p = {f: rec.get(f) for f in [
                "experiment_id","source_sheet","source_file","project_code","stage","lnb","start_date",
                "reaction_type","category","purpose","aim","input_source",
                "input","output","wet_wt","dry_wt",
                "theoretical_yield","target_yield","actual_yield","achieved_yield","actual_yield_pct",
                "start_temp","end_temp","temp_flag",
                "reaction_start_hr","reaction_end_hr","cycle_time_hrs",
                "lod","purity","assay",
                "observation","conclusion","remarks","status","allocated_to","narrative",
            ]}
            p["experiment_data"] = json.dumps(
                {k: v for k, v in rec.items() if k not in ("narrative","narrative_vector")},
                default=str)
            p["narrative_vector"] = "["+",".join(map(str,vec))+"]" if vec else None
            c.execute(INSERT_EXP, p)
        for i in imps:
            c.execute(INSERT_IMP, {k: i.get(k) for k in
                ["experiment_id","imp_type","name","rrt","rt","value_pct","raw_value"]})
        for m in mats:
            c.execute(INSERT_MAT, {k: m.get(k) for k in
                ["exp_no","material_name","material_catg","material_qty","material_source"]})
    conn.commit()

# ── Main ──────────────────────────────────────────────────────────────────────
def run_pipeline(excel_path, dry_run=False, single_sheet=None, skip_vectors=False, reprocess=False):
    log.info("="*68)
    log.info(f"PIPELINE START  file={excel_path}  dry_run={dry_run}")
    log.info("="*68)

    excel_path = str(excel_path)
    cs = file_checksum(excel_path)

    if not dry_run and not reprocess:
        conn = get_conn()
        if already_processed(conn, cs):
            log.info("Already processed. Use --reprocess to force.")
            conn.close()
            return {"status":"SKIPPED"}
        conn.close()

    xls = pd.ExcelFile(excel_path)
    if single_sheet:
        exp_sheets = [single_sheet]
        mat_sheets = [f"{single_sheet}-Mat"] if f"{single_sheet}-Mat" in xls.sheet_names else []
    else:
        exp_sheets, mat_sheets = detect_sheets(xls)

    all_exp=[]; all_quar=[]; all_mats=[]; all_imps=[]
    total_input=0

    for sheet in exp_sheets:
        df = xls.parse(sheet, header=0)
        df = normalise_headers(df)
        df = df.dropna(how="all")
        log.info(f"  Sheet '{sheet}': {len(df)} rows")
        total_input += len(df)
        for idx, row in enumerate(df.to_dict("records"), 1):
            rec, known, unknown, quar = process_row(row, sheet, idx, excel_path)
            if rec:
                all_exp.append(rec)
                all_imps.extend(known)
                all_imps.extend(unknown)
            if quar:
                all_quar.append(quar)

    for sheet in mat_sheets:
        df = xls.parse(sheet, header=0)
        df = normalise_headers(df)
        df = df.dropna(how="all")
        for row in df.to_dict("records"):
            m = process_material(row)
            if m: all_mats.append(m)

    log.info(f"  Clean={len(all_exp)} Quar={len(all_quar)} Mat={len(all_mats)} Imp={len(all_imps)}")

    # Embeddings
    if not skip_vectors:
        log.info("  Embedding with mxbai-embed-large...")
        imp_lookup = {}
        for i in all_imps:
            eid = i["experiment_id"]
            if eid not in imp_lookup: imp_lookup[eid] = ([], [])
            if i["imp_type"] == "known": imp_lookup[eid][0].append(i)
            else: imp_lookup[eid][1].append(i)

        failed = 0
        for i, rec in enumerate(all_exp):
            eid = rec["experiment_id"]
            known, unknown = imp_lookup.get(eid, ([], []))
            narrative = build_narrative(rec, known, unknown)
            rec["narrative"] = narrative
            vec = embed(narrative)
            if vec: rec["narrative_vector"] = vec
            else: failed += 1
            if (i+1) % 50 == 0:
                log.info(f"    Embedded {i+1}/{len(all_exp)} failed={failed}")
        log.info(f"  Embedding done. failed={failed}/{len(all_exp)}")

    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = Path(excel_path).stem
    for key, data in [("clean",all_exp),("quarantine",all_quar),
                      ("materials",all_mats),("impurities",all_imps)]:
        p = OUTPUT_DIR / f"{stem}_{ts}_{key}.json"
        with open(p,"w") as f: json.dump(data, f, indent=2, default=str)
        log.info(f"  ✓ {key} → {p}")

    summary = {"status":"SUCCESS","source_file":Path(excel_path).name,
               "file_checksum":cs,"total_input":total_input,
               "clean_count":len(all_exp),"quarantine_count":len(all_quar),
               "material_count":len(all_mats),"impurity_count":len(all_imps)}

    if not dry_run:
        try:
            conn = get_conn()
            init_schema(conn)
            insert_all(conn, all_exp, all_imps, all_mats)
            with conn.cursor() as c:
                c.execute(INSERT_RUN, (summary["source_file"], cs, total_input,
                    len(all_exp), len(all_quar), len(all_mats), len(all_imps), "SUCCESS"))
            conn.commit(); conn.close()
            log.info("  ✓ Database insert complete.")
            shutil.move(excel_path, PROCESSED_DIR / f"{stem}_{ts}.xlsx")
        except Exception as e:
            log.error(f"  ✗ DB insert failed: {e}")
            summary["status"] = "DB_FAILED"
            shutil.move(excel_path, FAILED_DIR / Path(excel_path).name)
    else:
        log.info("  DRY RUN — DB skipped.")

    log.info(f"PIPELINE COMPLETE | {len(all_exp)} experiments | {len(all_imps)} impurities")
    return summary

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--dry-run",      action="store_true")
    ap.add_argument("--sheet",        default=None)
    ap.add_argument("--skip-vectors", action="store_true")
    ap.add_argument("--reprocess",    action="store_true")
    args = ap.parse_args()
    r = run_pipeline(args.file, args.dry_run, args.sheet, args.skip_vectors, args.reprocess)
    print(json.dumps(r, indent=2, default=str))
    sys.exit(0 if r["status"] in ("SUCCESS","SKIPPED") else 1)
