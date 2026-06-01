import os
from dotenv import load_dotenv

load_dotenv("/opt/rnd_pipeline/.env")

# ── Azure PostgreSQL ──────────────────────────────────────────────────────────
PG_DSN = (
    f"postgresql://{os.getenv('PG_USER')}:{os.getenv('PG_PASSWORD')}"
    f"@{os.getenv('PG_HOST')}:{os.getenv('PG_PORT', 5432)}"
    f"/{os.getenv('PG_DBNAME')}?sslmode={os.getenv('PG_SSLMODE', 'require')}"
)

PG_CONFIG = dict(
    host=os.getenv("PG_HOST"),
    port=int(os.getenv("PG_PORT", 5432)),
    dbname=os.getenv("PG_DBNAME"),
    user=os.getenv("PG_USER"),
    password=os.getenv("PG_PASSWORD"),
    sslmode=os.getenv("PG_SSLMODE", "require"),
)

# ── Modal ─────────────────────────────────────────────────────────────────────
MODAL_APP_NAME   = "rnd-chatbot"
MODAL_GPU        = "A10G"
EMBED_MODEL      = "mixedbread-ai/mxbai-embed-large-v1"
EMBED_DIM        = 1024
LLM_MODEL        = "mistralai/Mistral-7B-Instruct-v0.3"

# ── Chatbot ───────────────────────────────────────────────────────────────────
MAX_HISTORY_TURNS    = 6       # last N turns kept in context window
TOP_K_RESULTS        = 10      # max experiments returned per query
MAX_SQL_FILTERS      = 8       # max WHERE conditions Mistral can generate
CONFIDENCE_THRESHOLD = 0.55    # cosine distance threshold (lower = more similar)

# ── DB schema fed into every prompt ──────────────────────────────────────────
# Live column names confirmed from VM audit — do NOT change these.
SCHEMA_CONTEXT = """
TABLE: experiments
  experiment_id     TEXT        -- e.g. MP-2001/E01/024
  project_code      TEXT        -- e.g. MP-2001, MP-6004
  stage             TEXT        -- e.g. E01, B02
  lnb               TEXT        -- lab notebook reference
  start_date        DATE
  reaction_type     TEXT        -- e.g. Friedel-Crafts Acylation, Mannich Reaction,
                                --     Nucleophilic Substitution, Purification,
                                --     Bromination, Condensation, Cyclization,
                                --     Oxidation, Esterification, Hydrogenation
  category          TEXT        -- e.g. Feasibility Study, Material generation
  purpose           TEXT
  aim               TEXT        -- free text description of experiment goal
  input_source      TEXT
  input             NUMERIC     -- quantity used (g or ml)
  output            NUMERIC     -- quantity obtained (g or ml)
  wet_wt            NUMERIC
  dry_wt            NUMERIC
  theoretical_yield NUMERIC
  target_yield      NUMERIC
  actual_yield      NUMERIC
  achieved_yield    NUMERIC
  actual_yield_pct  NUMERIC     -- (actual_yield / theoretical_yield) * 100
  start_temp        NUMERIC     -- °C, start of reaction temperature
  end_temp          NUMERIC     -- °C, end of reaction temperature
  temp_flag         TEXT        -- NULL, HIGH_VOLATILITY, or QUARANTINE
  reaction_start_hr NUMERIC     -- hours
  reaction_end_hr   NUMERIC     -- hours
  cycle_time_hrs    NUMERIC     -- total cycle time in hours
  lod               NUMERIC     -- loss on drying %
  purity            NUMERIC     -- purity %
  assay             NUMERIC     -- assay %
  observation       TEXT
  conclusion        TEXT
  remarks           TEXT
  status            TEXT        -- COMPLETED, ONGOING, DISCARDED, FAILED, ON HOLD
  allocated_to      TEXT        -- scientist name
  narrative_vector  VECTOR(1024)

TABLE: experiment_impurities
  experiment_id TEXT   -- FK to experiments
  imp_type      TEXT   -- 'known' or 'unknown'
  name          TEXT   -- impurity name e.g. Dimer, SMUI 1
  rrt           NUMERIC -- relative retention time
  rt            NUMERIC -- retention time
  value_pct     NUMERIC -- impurity level as percentage

TABLE: experiment_materials
  exp_no        TEXT   -- FK to experiments
  material_name TEXT
  material_catg TEXT
  material_qty  NUMERIC
  material_source TEXT
"""