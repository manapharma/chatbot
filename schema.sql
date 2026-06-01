CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS experiments (
    id                SERIAL PRIMARY KEY,
    experiment_id     TEXT UNIQUE NOT NULL,
    source_sheet      TEXT,
    source_file       TEXT,
    project_code      TEXT,
    stage             TEXT,
    lnb               TEXT,
    start_date        DATE,
    reaction_type     TEXT,
    category          TEXT,
    purpose           TEXT,
    aim               TEXT,
    input_source      TEXT,
    input             NUMERIC,
    output            NUMERIC,
    wet_wt            NUMERIC,
    dry_wt            NUMERIC,
    theoretical_yield NUMERIC,
    target_yield      NUMERIC,
    actual_yield      NUMERIC,
    achieved_yield    NUMERIC,
    actual_yield_pct  NUMERIC,
    start_temp        NUMERIC,
    end_temp          NUMERIC,
    temp_flag         TEXT,
    reaction_start_hr NUMERIC,
    reaction_end_hr   NUMERIC,
    cycle_time_hrs    NUMERIC,
    lod               NUMERIC,
    purity            NUMERIC,
    assay             NUMERIC,
    observation       TEXT,
    conclusion        TEXT,
    remarks           TEXT,
    status            TEXT,
    allocated_to      TEXT,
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
    name          TEXT,
    rrt           NUMERIC,
    rt            NUMERIC,
    value_pct     NUMERIC,
    raw_value     TEXT,
    FOREIGN KEY (experiment_id) REFERENCES experiments(experiment_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS experiment_materials (
    id            SERIAL PRIMARY KEY,
    exp_no        TEXT NOT NULL,
    material_name TEXT,
    material_catg TEXT,
    material_qty  NUMERIC,
    material_source TEXT,
    FOREIGN KEY (exp_no) REFERENCES experiments(experiment_id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id               SERIAL PRIMARY KEY,
    source_file      TEXT,
    file_checksum    TEXT UNIQUE,
    run_at           TIMESTAMPTZ DEFAULT NOW(),
    total_input      INTEGER,
    clean_count      INTEGER,
    quarantine_count INTEGER,
    material_count   INTEGER,
    impurity_count   INTEGER,
    status           TEXT
);

CREATE INDEX IF NOT EXISTS idx_exp_project    ON experiments(project_code);
CREATE INDEX IF NOT EXISTS idx_exp_stage      ON experiments(stage);
CREATE INDEX IF NOT EXISTS idx_exp_status     ON experiments(status);
CREATE INDEX IF NOT EXISTS idx_exp_purity     ON experiments(purity);
CREATE INDEX IF NOT EXISTS idx_exp_yield      ON experiments(actual_yield_pct);
CREATE INDEX IF NOT EXISTS idx_exp_start_temp ON experiments(start_temp);
CREATE INDEX IF NOT EXISTS idx_exp_end_temp   ON experiments(end_temp);
CREATE INDEX IF NOT EXISTS idx_exp_data       ON experiments USING GIN(experiment_data);
CREATE INDEX IF NOT EXISTS idx_imp_exp        ON experiment_impurities(experiment_id);
CREATE INDEX IF NOT EXISTS idx_imp_type       ON experiment_impurities(imp_type);
CREATE INDEX IF NOT EXISTS idx_imp_name       ON experiment_impurities(name);
CREATE INDEX IF NOT EXISTS idx_mat_exp        ON experiment_materials(exp_no);
CREATE INDEX IF NOT EXISTS idx_run_cs         ON pipeline_runs(file_checksum);
