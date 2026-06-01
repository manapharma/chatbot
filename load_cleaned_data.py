import json, re, sys, os
from pathlib import Path
from dotenv import load_dotenv
import openpyxl
import psycopg2
import psycopg2.extras

load_dotenv("/opt/rnd_pipeline/.env")

PG = dict(
    host=os.getenv("PG_HOST"),
    port=int(os.getenv("PG_PORT", 5432)),
    dbname=os.getenv("PG_DBNAME"),
    user=os.getenv("PG_USER"),
    password=os.getenv("PG_PASSWORD"),
    sslmode=os.getenv("PG_SSLMODE", "require"),
)

FILE = "/opt/rnd_pipeline/data/processed/Cleaned_RND_Schema_Data_Corrected_20260428_100330.xlsx"

NULL_RAW = {"", "---", "--- --- ---", "--- --- --- ", "none", "nan", "[]", "null"}

def safe_float(v):
    if v is None: return None
    try: return float(v)
    except: return None

def normalise_pct(v):
    """Convert 0-1 decimal to 0-100 %. Leave alone if already > 1.5."""
    f = safe_float(v)
    if f is None: return None
    if 0 <= f <= 1.5:
        return round(f * 100, 4)
    return round(f, 4)

def normalise_status(v):
    if not v: return None
    s = str(v).strip()
    MAP = {
        "completed": "COMPLETED",
        "discarded": "DISCARDED",
        "ongoing":   "ONGOING",
        "onhold":    "ON HOLD",
        "on hold":   "ON HOLD",
        "new":       "NEW",
        "prev exp":  "PREV EXP",
        "failed":    "FAILED",
        "pending":   "PENDING",
    }
    return MAP.get(s.lower(), s.upper())

def clean_text(v):
    if v is None: return None
    s = str(v).strip()
    return s if s and s.lower() not in NULL_RAW else None

def parse_imp_raw(raw_value, exp_id, imp_type):
    """
    Parse raw_value string into structured impurity rows.
    Returns list of dicts ready for DB insert.
    """
    if not raw_value: return []
    s = str(raw_value).strip()
    if s.lower() in NULL_RAW or s == "---": return []

    results = []

    # JSON format: {"KImp":"name","KRRT":"1.2","KRT":"7.4","KValue":"0.34%"}
    if s.strip().startswith("{"):
        try:
            d = json.loads(s)
            name = str(d.get("KImp", d.get("name",""))).strip()
            rrt  = safe_float(d.get("KRRT", d.get("rrt")))
            rt   = safe_float(str(d.get("KRT",  d.get("rt",""))).strip())
            val  = str(d.get("KValue", d.get("value",""))).replace("%","").strip()
            val_pct = safe_float(val)
            return [{"experiment_id": exp_id, "imp_type": imp_type,
                     "name": name or None, "rrt": rrt, "rt": rt,
                     "value_pct": val_pct, "raw_value": s}]
        except Exception:
            pass

    # Split on " --- " — multiple entries possible
    tokens = [t.strip() for t in re.split(r'\s*---\s*', s)
              if t.strip() and t.strip() not in ("---", "")]

    for token in tokens:
        if not token: continue

        # SMUI/RTG/name-RRT-RT-VALUE format
        # e.g. "SMUI 1-4.617-0.925-0.04"
        # e.g. "RTG A04-10.02-0.617-1.43"
        # e.g. "mma hcl-11.179-1.75-19.90"
        # e.g. "stage 2 -6.571-1.06-73.69"
        m = re.match(
            r'^(.+?)\s*-\s*(-?\d+\.?\d*)\s*-\s*(-?\d+\.?\d*)\s*-\s*(-?\d+\.?\d*)\s*$',
            token
        )
        if m:
            results.append({
                "experiment_id": exp_id, "imp_type": imp_type,
                "name":      m.group(1).strip() or None,
                "rrt":       safe_float(m.group(2)),
                "rt":        safe_float(m.group(3)),
                "value_pct": safe_float(m.group(4)),
                "raw_value": token,
            })
            continue

        # 3-part: name-RRT-VALUE (no RT)
        m = re.match(
            r'^(.+?)\s*-\s*(-?\d+\.?\d*)\s*-\s*(-?\d+\.?\d*)\s*$',
            token
        )
        if m:
            results.append({
                "experiment_id": exp_id, "imp_type": imp_type,
                "name":      m.group(1).strip() or None,
                "rrt":       safe_float(m.group(2)),
                "rt":        None,
                "value_pct": safe_float(m.group(3)),
                "raw_value": token,
            })
            continue

        # Multi-SMUI on one line: "SMUI 1-... SMUI 2-... SMUI 3-..."
        multi = re.findall(
            r'((?:SMUI|RTG|RTG\s*A\d+|UnK|Un\s*known|RTGA\d+)\s*\S*)\s*'
            r'-\s*(-?\d+\.?\d*)\s*-\s*(-?\d+\.?\d*)\s*-\s*(-?\d+\.?\d*)',
            token, re.I
        )
        if multi:
            for mm in multi:
                results.append({
                    "experiment_id": exp_id, "imp_type": imp_type,
                    "name":      mm[0].strip() or None,
                    "rrt":       safe_float(mm[1]),
                    "rt":        safe_float(mm[2]),
                    "value_pct": safe_float(mm[3]),
                    "raw_value": token,
                })
            continue

        # Fallback: store raw with no parsed fields
        results.append({
            "experiment_id": exp_id, "imp_type": imp_type,
            "name": None, "rrt": None, "rt": None,
            "value_pct": None, "raw_value": token,
        })

    return results


# ── Schema ────────────────────────────────────────────────────────────────────
SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS experiments (
    id                SERIAL PRIMARY KEY,
    experiment_id     TEXT UNIQUE NOT NULL,
    project_code      TEXT, stage TEXT, lnb TEXT, start_date DATE,
    reaction_type     TEXT, category TEXT, purpose TEXT,
    aim               TEXT, input_source TEXT,
    input             NUMERIC, output NUMERIC,
    wet_wt            NUMERIC, dry_wt NUMERIC,
    theoretical_yield NUMERIC, target_yield NUMERIC,
    actual_yield      NUMERIC, achieved_yield NUMERIC,
    actual_yield_pct  NUMERIC,
    start_temp        NUMERIC, end_temp NUMERIC, temp_flag TEXT,
    cycle_time_hrs    NUMERIC,
    lod               NUMERIC, purity NUMERIC, assay NUMERIC,
    observation TEXT, conclusion TEXT, remarks TEXT,
    status TEXT, allocated_to TEXT,
    experiment_data   JSONB,
    narrative         TEXT,
    narrative_vector  VECTOR(1024),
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
    material_name TEXT, material_catg TEXT,
    material_qty  NUMERIC, material_source TEXT,
    FOREIGN KEY (exp_no) REFERENCES experiments(experiment_id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id SERIAL PRIMARY KEY, source_file TEXT,
    file_checksum TEXT UNIQUE,
    run_at TIMESTAMPTZ DEFAULT NOW(),
    total_input INT, clean_count INT, quarantine_count INT,
    material_count INT, impurity_count INT, status TEXT
);

CREATE INDEX IF NOT EXISTS idx_exp_project    ON experiments(project_code);
CREATE INDEX IF NOT EXISTS idx_exp_stage      ON experiments(stage);
CREATE INDEX IF NOT EXISTS idx_exp_status     ON experiments(status);
CREATE INDEX IF NOT EXISTS idx_exp_purity     ON experiments(purity);
CREATE INDEX IF NOT EXISTS idx_exp_yield      ON experiments(actual_yield_pct);
CREATE INDEX IF NOT EXISTS idx_exp_ach_yield  ON experiments(achieved_yield);
CREATE INDEX IF NOT EXISTS idx_exp_start_temp ON experiments(start_temp);
CREATE INDEX IF NOT EXISTS idx_exp_end_temp   ON experiments(end_temp);
CREATE INDEX IF NOT EXISTS idx_exp_data       ON experiments USING GIN(experiment_data);
CREATE INDEX IF NOT EXISTS idx_imp_exp        ON experiment_impurities(experiment_id);
CREATE INDEX IF NOT EXISTS idx_imp_type       ON experiment_impurities(imp_type);
CREATE INDEX IF NOT EXISTS idx_imp_name       ON experiment_impurities(name);
CREATE INDEX IF NOT EXISTS idx_imp_value      ON experiment_impurities(value_pct);
CREATE INDEX IF NOT EXISTS idx_mat_exp        ON experiment_materials(exp_no);
CREATE INDEX IF NOT EXISTS idx_run_cs         ON pipeline_runs(file_checksum);
"""

INSERT_EXP = """
INSERT INTO experiments (
    experiment_id, project_code, stage, lnb, start_date,
    reaction_type, category, purpose, aim, input_source,
    input, output, wet_wt, dry_wt,
    theoretical_yield, target_yield, actual_yield, achieved_yield,
    actual_yield_pct,
    start_temp, end_temp, cycle_time_hrs,
    lod, purity, assay,
    observation, conclusion, remarks, status, allocated_to,
    experiment_data
) VALUES (
    %(experiment_id)s, %(project_code)s, %(stage)s, %(lnb)s, %(start_date)s,
    %(reaction_type)s, %(category)s, %(purpose)s, %(aim)s, %(input_source)s,
    %(input)s, %(output)s, %(wet_wt)s, %(dry_wt)s,
    %(theoretical_yield)s, %(target_yield)s, %(actual_yield)s, %(achieved_yield)s,
    %(actual_yield_pct)s,
    %(start_temp)s, %(end_temp)s, %(cycle_time_hrs)s,
    %(lod)s, %(purity)s, %(assay)s,
    %(observation)s, %(conclusion)s, %(remarks)s, %(status)s, %(allocated_to)s,
    %(experiment_data)s::jsonb
)
ON CONFLICT (experiment_id) DO UPDATE SET
    project_code=EXCLUDED.project_code, stage=EXCLUDED.stage,
    reaction_type=EXCLUDED.reaction_type, category=EXCLUDED.category,
    actual_yield=EXCLUDED.actual_yield, achieved_yield=EXCLUDED.achieved_yield,
    actual_yield_pct=EXCLUDED.actual_yield_pct,
    start_temp=EXCLUDED.start_temp, end_temp=EXCLUDED.end_temp,
    purity=EXCLUDED.purity, assay=EXCLUDED.assay,
    status=EXCLUDED.status, experiment_data=EXCLUDED.experiment_data,
    updated_at=NOW();
"""

INSERT_IMP = """
INSERT INTO experiment_impurities
    (experiment_id, imp_type, name, rrt, rt, value_pct, raw_value)
VALUES
    (%(experiment_id)s, %(imp_type)s, %(name)s, %(rrt)s, %(rt)s,
     %(value_pct)s, %(raw_value)s);
"""

INSERT_MAT = """
INSERT INTO experiment_materials
    (exp_no, material_name, material_catg, material_qty, material_source)
VALUES
    (%(exp_no)s, %(material_name)s, %(material_catg)s,
     %(material_qty)s, %(material_source)s)
ON CONFLICT DO NOTHING;
"""


def main():
    print("="*60)
    print("RND Cleaned Data Loader")
    print(f"Source: {FILE}")
    print("="*60)

    wb = openpyxl.load_workbook(FILE, read_only=True)

    # ── Read Experiments ──────────────────────────────────────────────────────
    ws_exp = wb['Experiments']
    exp_rows = list(ws_exp.iter_rows(values_only=True))
    exp_headers = list(exp_rows[0])
    exp_data    = exp_rows[1:]
    print(f"\nExperiments : {len(exp_data)} rows")

    # ── Read Materials ────────────────────────────────────────────────────────
    ws_mat = wb['Materials']
    mat_rows = list(ws_mat.iter_rows(values_only=True))
    mat_headers = list(mat_rows[0])
    mat_data    = mat_rows[1:]
    print(f"Materials   : {len(mat_data)} rows")

    # ── Read Impurities ───────────────────────────────────────────────────────
    ws_imp = wb['Impurities']
    imp_rows = list(ws_imp.iter_rows(values_only=True))
    imp_data = imp_rows[1:]
    print(f"Impurities  : {len(imp_data)} rows")

    # ── Connect DB ────────────────────────────────────────────────────────────
    conn = psycopg2.connect(**PG)
    print("\nDB connected ✓")

    # ── Wipe + recreate schema ────────────────────────────────────────────────
    with conn.cursor() as cur:
        print("Dropping old tables...")
        cur.execute("""
            DROP TABLE IF EXISTS experiment_impurities  CASCADE;
            DROP TABLE IF EXISTS experiment_materials   CASCADE;
            DROP TABLE IF EXISTS pipeline_runs          CASCADE;
            DROP TABLE IF EXISTS experiments            CASCADE;
            DROP EXTENSION IF EXISTS vector             CASCADE;
        """)
        conn.commit()
        print("Creating schema...")
        cur.execute(SCHEMA_SQL)
        conn.commit()
    print("Schema ready ✓")

    # ── Insert Experiments ────────────────────────────────────────────────────
    print("\nInserting experiments...")
    h = {name: i for i, name in enumerate(exp_headers)}
    exp_ok = 0; exp_err = 0

    with conn.cursor() as cur:
        for row in exp_data:
            try:
                r = {name: row[i] for name, i in h.items()}

                actual      = safe_float(r.get("actual_yield"))
                theoretical = safe_float(r.get("theoretical_yield"))
                actual_pct  = None
                if actual is not None and theoretical and theoretical > 0:
                    actual_pct = round((actual / theoretical) * 100, 4)

                # achieved_yield: <= 1.5 means 0-1 decimal → *100
                ach_raw = safe_float(r.get("achieved_yield"))
                ach_pct = None
                if ach_raw is not None:
                    ach_pct = round(ach_raw * 100, 4) if ach_raw <= 1.5 else round(ach_raw, 4)

                # assay: same rule
                assay_raw = safe_float(r.get("assay"))
                assay_pct = None
                if assay_raw is not None:
                    assay_pct = round(assay_raw * 100, 4) if assay_raw <= 1.5 else round(assay_raw, 4)

                params = {
                    "experiment_id":     str(r["experiment_id"]).strip(),
                    "project_code":      clean_text(r.get("project_code")),
                    "stage":             clean_text(r.get("stage")),
                    "lnb":               clean_text(r.get("lnb")),
                    "start_date":        r.get("start_date"),
                    "reaction_type":     clean_text(r.get("reaction_type")),
                    "category":          clean_text(r.get("category")),
                    "purpose":           clean_text(r.get("purpose")),
                    "aim":               clean_text(r.get("aim")),
                    "input_source":      clean_text(r.get("input_source")),
                    "input":             safe_float(r.get("input")),
                    "output":            safe_float(r.get("output")),
                    "wet_wt":            safe_float(r.get("wet_wt")),
                    "dry_wt":            safe_float(r.get("dry_wt")),
                    "theoretical_yield": safe_float(r.get("theoretical_yield")),
                    "target_yield":      safe_float(r.get("target_yield")),
                    "actual_yield":      actual,
                    "achieved_yield":    ach_pct,
                    "actual_yield_pct":  actual_pct,
                    "start_temp":        safe_float(r.get("start_temp")),
                    "end_temp":          safe_float(r.get("end_temp")),
                    "cycle_time_hrs":    safe_float(r.get("cycle_time_hrs")),
                    "lod":               safe_float(r.get("lod")),
                    "purity":            safe_float(r.get("purity")),
                    "assay":             assay_pct,
                    "observation":       clean_text(r.get("observation")),
                    "conclusion":        clean_text(r.get("conclusion")),
                    "remarks":           clean_text(r.get("remarks")),
                    "status":            normalise_status(r.get("status")),
                    "allocated_to":      clean_text(r.get("allocated_to")),
                }
                # Dense flat JSONB — no nulls
                params["experiment_data"] = json.dumps(
                    {k: v for k, v in params.items() if v is not None},
                    default=str
                )
                cur.execute(INSERT_EXP, params)
                exp_ok += 1
            except Exception as e:
                exp_err += 1
                if exp_err <= 5:
                    print(f"  EXP ERROR row {exp_ok+exp_err}: {e}")

    conn.commit()
    print(f"  ✓ Experiments inserted: {exp_ok}  errors: {exp_err}")

    # ── Insert Impurities ─────────────────────────────────────────────────────
    print("\nInserting impurities...")
    imp_ok = 0; imp_err = 0; imp_skip = 0

    with conn.cursor() as cur:
        for row in imp_data:
            exp_id   = str(row[0]).strip() if row[0] else None
            imp_type = str(row[1]).strip() if row[1] else None
            if not exp_id or not imp_type:
                imp_skip += 1
                continue

            # Use pre-parsed columns if available
            name      = clean_text(row[2])
            rrt       = safe_float(row[3])
            rt        = safe_float(row[4])
            value_pct = safe_float(row[5])
            raw_value = str(row[6]).strip() if row[6] else None

            # If name/values are null but raw_value exists — parse it
            if name is None and raw_value and raw_value.lower() not in NULL_RAW:
                parsed = parse_imp_raw(raw_value, exp_id, imp_type)
                for p in parsed:
                    try:
                        cur.execute(INSERT_IMP, p)
                        imp_ok += 1
                    except Exception as e:
                        imp_err += 1
                        if imp_err <= 3:
                            print(f"  IMP ERROR (parsed): {e} | {p}")
            else:
                # Already parsed — insert directly
                if raw_value and raw_value.lower() in NULL_RAW and name is None:
                    imp_skip += 1
                    continue
                try:
                    cur.execute(INSERT_IMP, {
                        "experiment_id": exp_id,
                        "imp_type":      imp_type,
                        "name":          name,
                        "rrt":           rrt,
                        "rt":            rt,
                        "value_pct":     value_pct,
                        "raw_value":     raw_value,
                    })
                    imp_ok += 1
                except Exception as e:
                    imp_err += 1
                    if imp_err <= 3:
                        print(f"  IMP ERROR (direct): {e}")

    conn.commit()
    print(f"  ✓ Impurities inserted: {imp_ok}  skipped: {imp_skip}  errors: {imp_err}")

    # ── Insert Materials ──────────────────────────────────────────────────────
    print("\nInserting materials...")
    mh = {name: i for i, name in enumerate(mat_headers)}
    mat_ok = 0; mat_err = 0; mat_skip = 0

    with conn.cursor() as cur:
        for row in mat_data:
            exp_no = str(row[mh["exp_no"]]).strip() if row[mh["exp_no"]] else None
            name   = clean_text(row[mh["material_name"]])
            if not exp_no or not name:
                mat_skip += 1
                continue
            try:
                cur.execute(INSERT_MAT, {
                    "exp_no":          exp_no,
                    "material_name":   name,
                    "material_catg":   clean_text(row[mh.get("material_catg", -1)] if mh.get("material_catg") is not None else None),
                    "material_qty":    safe_float(row[mh.get("material_qty", -1)] if mh.get("material_qty") is not None else None),
                    "material_source": clean_text(row[mh.get("material_source", -1)] if mh.get("material_source") is not None else None),
                })
                mat_ok += 1
            except Exception as e:
                mat_err += 1
                if mat_err <= 3:
                    print(f"  MAT ERROR: {e}")

    conn.commit()
    print(f"  ✓ Materials inserted: {mat_ok}  skipped: {mat_skip}  errors: {mat_err}")

    # ── Log the run ───────────────────────────────────────────────────────────
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO pipeline_runs
                (source_file, file_checksum, total_input, clean_count,
                 quarantine_count, material_count, impurity_count, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (file_checksum) DO UPDATE SET status='SUCCESS';
        """, ("Cleaned_RND_Schema_Data_Corrected.xlsx",
              "cleaned_v1", len(exp_data), exp_ok, 0, mat_ok, imp_ok, "SUCCESS"))
    conn.commit()

    # ── Final verification ────────────────────────────────────────────────────
    print("\n" + "="*60)
    print("VERIFICATION")
    print("="*60)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM experiments;")
        print(f"  experiments          : {cur.fetchone()[0]}")

        cur.execute("SELECT COUNT(*) FROM experiment_impurities;")
        print(f"  experiment_impurities: {cur.fetchone()[0]}")

        cur.execute("SELECT COUNT(*) FROM experiment_materials;")
        print(f"  experiment_materials : {cur.fetchone()[0]}")

        cur.execute("""
            SELECT experiment_id, actual_yield, achieved_yield,
                   actual_yield_pct, start_temp, end_temp,
                   purity, assay, status
            FROM experiments
            ORDER BY experiment_id
            LIMIT 5;
        """)
        rows = cur.fetchall()
        print(f"\n  Sample rows:")
        print(f"  {'experiment_id':<28} {'actual':>7} {'ach%':>7} {'yield%':>7} "
              f"{'s_t':>5} {'e_t':>5} {'pur':>6} {'assay':>6} {'status'}")
        print(f"  {'─'*95}")
        for r in rows:
            print(f"  {str(r[0]):<28} {str(r[1]):>7} {str(r[2]):>7} {str(r[3]):>7} "
                  f"{str(r[4]):>5} {str(r[5]):>5} {str(r[6]):>6} {str(r[7]):>6} {r[8]}")

        # Check impurities with parsed data
        cur.execute("""
            SELECT experiment_id, imp_type, name, rrt, value_pct
            FROM experiment_impurities
            WHERE name IS NOT NULL
            LIMIT 8;
        """)
        imp_sample = cur.fetchall()
        if imp_sample:
            print(f"\n  Parsed impurities:")
            for r in imp_sample:
                print(f"    {r[0]:<28} {r[1]:<8} {str(r[2]):<25} rrt={r[3]} val={r[4]}%")

    conn.close()
    print("\n✓ Load complete.")


if __name__ == "__main__":
    main()
