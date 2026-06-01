import re
import logging
from typing import Dict, List, Optional, Tuple

import psycopg2
import psycopg2.extras

from chatbot_settings import PG_CONFIG, TOP_K_RESULTS, CONFIDENCE_THRESHOLD
from chatbot_classifier import Intent

log = logging.getLogger("rnd.query")

def get_conn():
    return psycopg2.connect(**PG_CONFIG)

# ── Confirmed live columns (information_schema audit 2026-05-13) ──────────────
# EXISTS  : experiment_id, project_code, stage, lnb, start_date, reaction_type,
#           category, purpose, aim, input_source, input, output, wet_wt, dry_wt,
#           theoretical_yield, target_yield, actual_yield, achieved_yield,
#           actual_yield_pct, start_temp, end_temp, temp_flag, cycle_time_hrs,
#           lod, purity, assay, observation, conclusion, remarks, status,
#           allocated_to, experiment_data, narrative, narrative_vector
# REMOVED : reaction_start_hr, reaction_end_hr (DO NOT USE)

SELECT_COLS = """
e.experiment_id, e.project_code, e.stage, e.lnb,
e.start_date, e.reaction_type, e.category, e.aim,
e.input, e.output, e.wet_wt, e.dry_wt,
e.theoretical_yield, e.target_yield, e.actual_yield,
e.achieved_yield, e.actual_yield_pct,
e.start_temp, e.end_temp, e.temp_flag,
e.cycle_time_hrs,
e.lod, e.purity, e.assay,
e.observation, e.conclusion, e.remarks,
e.status, e.allocated_to"""

GROUP_COLS = """e.experiment_id, e.project_code, e.stage, e.lnb,
e.start_date, e.reaction_type, e.category, e.aim,
e.input, e.output, e.wet_wt, e.dry_wt,
e.theoretical_yield, e.target_yield, e.actual_yield,
e.achieved_yield, e.actual_yield_pct,
e.start_temp, e.end_temp, e.temp_flag,
e.cycle_time_hrs,
e.lod, e.purity, e.assay,
e.observation, e.conclusion, e.remarks,
e.status, e.allocated_to, e.narrative_vector"""

# ── Impurity filter sanitizer ─────────────────────────────────────────────────

def sanitize_impurity_filters(filters: str) -> str:
    """
    Fix wrong column names Mistral generates for experiment_impurities.
    Live columns: i.imp_type, i.name, i.rrt, i.rt, i.value_pct
    """
    if not filters:
        return filters

    f = filters

    # Step 1: Normalise all variants to placeholders to prevent double-prefixing
    f = re.sub(r'\bi\.imp_type\b',    '__IMP_TYPE__',   f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.name\b',        '__IMP_NAME__',   f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.value_pct\b',   '__IMP_VAL__',    f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.rrt\b',         '__IMP_RRT__',    f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.rt\b',          '__IMP_RT__',     f, flags=re.IGNORECASE)

    # Step 2: Fix hallucinated variants
    f = re.sub(r'\bimpurity_type\b',          '__IMP_TYPE__', f, flags=re.IGNORECASE)
    f = re.sub(r'\bimp_type\b',               '__IMP_TYPE__', f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.type\b',                '__IMP_TYPE__', f, flags=re.IGNORECASE)
    f = re.sub(r'\btype\b',                   '__IMP_TYPE__', f, flags=re.IGNORECASE)

    f = re.sub(r'\bimpurity_name\b',          '__IMP_NAME__', f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.impurity_name\b',       '__IMP_NAME__', f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.impurity\b',            '__IMP_NAME__', f, flags=re.IGNORECASE)

    f = re.sub(r'\bvalue_pct\b',              '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.value\b',               '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.pct\b',                 '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.percentage\b',          '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.level\b',               '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.impurity_level\b',      '__IMP_VAL__',  f, flags=re.IGNORECASE)
    f = re.sub(r'\bimpurity_level\b',         '__IMP_VAL__',  f, flags=re.IGNORECASE)

    f = re.sub(r'\bi\.relative_retention_time\b', '__IMP_RRT__', f, flags=re.IGNORECASE)
    f = re.sub(r'\bi\.retention_time\b',      '__IMP_RT__',   f, flags=re.IGNORECASE)

    # Fix bare 'name' surrounds
    f = re.sub(r"(?<!['\.\w])name(?!['\.\w])", '__IMP_NAME__', f, flags=re.IGNORECASE)

    # Step 3: Map back to confirmed schema
    f = f.replace('__IMP_TYPE__', 'i.imp_type')
    f = f.replace('__IMP_NAME__', 'i.name')
    f = f.replace('__IMP_VAL__',  'i.value_pct')
    f = f.replace('__IMP_RRT__',  'i.rrt')
    f = f.replace('__IMP_RT__',   'i.rt')

    # Step 4: Robust case-insensitive name matching
    f = re.sub(
        r"i\.name\s*=\s*'([^']+)'",
        lambda m: f"i.name ILIKE '%{m.group(1)}%'",
        f,
        flags=re.IGNORECASE,
    )

    log.info(f"Sanitized impurity filter: [{filters}] -> [{f}]")
    return f

# ── Query builders ────────────────────────────────────────────────────────────

def build_quantitative_query(filters: str, top_k: int = TOP_K_RESULTS) -> str:
    where = f"WHERE {filters}" if filters else ""
    return f"""
SELECT {SELECT_COLS},
NULL::float AS semantic_distance
FROM experiments e
{where}
ORDER BY e.actual_yield_pct DESC NULLS LAST
LIMIT {top_k};"""

def build_semantic_query(vector_str: str, top_k: int = TOP_K_RESULTS) -> str:
    return f"""
SELECT {SELECT_COLS},
e.narrative_vector <=> '{vector_str}'::vector AS semantic_distance
FROM experiments e
WHERE e.narrative_vector IS NOT NULL
ORDER BY semantic_distance ASC
LIMIT {top_k};"""

def build_hybrid_query(filters: str, vector_str: str, top_k: int = TOP_K_RESULTS) -> str:
    where = f"WHERE ({filters}) AND e.narrative_vector IS NOT NULL" if filters else "WHERE e.narrative_vector IS NOT NULL"
    return f"""
SELECT {SELECT_COLS},
e.narrative_vector <=> '{vector_str}'::vector AS semantic_distance
FROM experiments e
{where}
ORDER BY semantic_distance ASC
LIMIT {top_k};"""

def build_impurity_query(filters: str, vector_str: Optional[str], top_k: int = TOP_K_RESULTS) -> str:
    imp_where = f"AND ({filters})" if filters else ""
    vec_col = (f"e.narrative_vector <=> '{vector_str}'::vector" if vector_str else "NULL::float")
    return f"""
SELECT {SELECT_COLS},
{vec_col} AS semantic_distance,
json_agg(json_build_object(
'type',      i.imp_type,
'name',      i.name,
'rrt',       i.rrt,
'value_pct', i.value_pct
) ORDER BY i.value_pct DESC NULLS LAST) AS impurities
FROM experiments e
JOIN experiment_impurities i ON i.experiment_id = e.experiment_id
WHERE i.value_pct IS NOT NULL
{imp_where}
GROUP BY {GROUP_COLS}
ORDER BY semantic_distance ASC NULLS LAST
LIMIT {top_k};"""

def build_analytical_query(agg_sql: str) -> str:
    return agg_sql

# ── Executor ──────────────────────────────────────────────────────────────────

def execute_query(
    intent: Intent,
    filters: str,
    vector_str: Optional[str],
    agg_sql: Optional[str] = None,
    top_k: int = TOP_K_RESULTS,
) -> Tuple[List[Dict], str]:
    """Returns (rows_as_dicts, sql_used)."""

    if intent == Intent.QUANTITATIVE:
        sql = build_quantitative_query(filters, top_k)
    elif intent == Intent.SEMANTIC:
        sql = build_semantic_query(vector_str, top_k)
    elif intent == Intent.HYBRID:
        sql = build_hybrid_query(filters, vector_str, top_k)
    elif intent == Intent.IMPURITY:
        filters = sanitize_impurity_filters(filters)
        sql = build_impurity_query(filters, vector_str, top_k)
    elif intent in (Intent.ANALYTICAL, Intent.META):
        sql = build_analytical_query(agg_sql or "SELECT 'No query generated' AS result")
    else:
        sql = build_hybrid_query(filters, vector_str, top_k)

    try:
        conn = get_conn()
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql)
            rows = [dict(r) for r in cur.fetchall()]
        conn.close()

        if vector_str:
            rows = [r for r in rows
                    if r.get("semantic_distance") is None
                    or r["semantic_distance"] <= CONFIDENCE_THRESHOLD]

        log.info(f"Query returned {len(rows)} rows | intent={intent}")
        return rows, sql

    except Exception as e:
        log.error(f"Query failed: {e}\nSQL: {sql}")
        raise