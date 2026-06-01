import json
import logging
import re
import sys
import asyncio
from pathlib import Path
from typing import Optional

import psycopg2
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

sys.path.insert(0, "/opt/rnd_pipeline")

from chatbot_classifier import classify, Intent
from chatbot_context import get_session
from chatbot_query_engine import execute_query
from chatbot_models import ChatRequest, ChatResponse, HealthResponse
from chatbot_materials import router as materials_router
from chatbot_settings import (
    PG_CONFIG, SCHEMA_CONTEXT, TOP_K_RESULTS,
    EMBED_DIM, MODAL_APP_NAME,
)

# -- Logging -------------------------------------------------------------------

LOG_PATH = Path("/opt/rnd_pipeline/logs/chatbot.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(str(LOG_PATH), encoding="utf-8"),
    ],
)
log = logging.getLogger("rnd.chatbot")

app = FastAPI(title="RND Pharma Chatbot", version="1.0.0")
app.include_router(materials_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)

# -- Lazy Modal handles --------------------------------------------------------

_embed_svc = None
_sql_svc = None
_answer_svc = None

def get_modal_services():
    global _embed_svc, _sql_svc, _answer_svc
    if _embed_svc is None:
        import modal
        _embed_svc = modal.Cls.from_name(MODAL_APP_NAME, "EmbedService")
        _sql_svc = modal.Cls.from_name(MODAL_APP_NAME, "SQLGeneratorService")
        _answer_svc = modal.Cls.from_name(MODAL_APP_NAME, "AnswerGeneratorService")
    return _embed_svc, _sql_svc, _answer_svc

# -- Helpers -------------------------------------------------------------------

def rows_to_text(rows: list, intent: Intent) -> str:
    if not rows:
        return "No experiments found matching your criteria."

    # -- META / ANALYTICAL — explicitly show aggregation numbers --------------
    # Mistral MUST use these exact numbers in the answer, not row_count
    if intent in (Intent.META, Intent.ANALYTICAL):
        lines = ["AGGREGATION RESULTS — use these EXACT numbers in your answer:"]
        for r in rows:
            parts = []
            proj = r.get("project_code", "")
            stage = r.get("stage", "")
            total = r.get("total")
            count = r.get("count")
            avg = r.get("avg_yield")
            mx = r.get("max_yield")
            result_val = r.get("result")

            if proj and stage:
                parts.append(f"{proj}/{stage}")
            elif proj:
                parts.append(f"{proj}")

            if total is not None:
                parts.append(f"COUNT={total}")
            if count is not None:
                parts.append(f"COUNT={count}")
            if avg is not None:
                parts.append(f"AVG_YIELD={avg}%")
            if mx is not None:
                parts.append(f"MAX_YIELD={mx}%")
            if result_val is not None:
                parts.append(f"RESULT={result_val}")

            # catch-all for any other numeric columns Mistral computed
            for k, v in r.items():
                if k not in ("project_code", "stage", "total", "count",
                             "avg_yield", "max_yield", "result",
                             "semantic_distance") and v is not None:
                    parts.append(f"{k}={v}")

            if parts:
                lines.append("  " + " | ".join(parts))
        return "\n".join(lines)

    # -- All other intents -----------------------------------------------------
    lines = []
    for r in rows:
        parts = [f"[{r.get('experiment_id', r.get('project_code', '?'))}]"]
        if r.get("project_code"):      parts.append(f"Project:{r['project_code']}")
        if r.get("stage"):             parts.append(f"Stage:{r['stage']}")
        if r.get("reaction_type"):     parts.append(f"Rxn:{r['reaction_type']}")
        if r.get("status"):            parts.append(f"Status:{r['status']}")
        if r.get("actual_yield_pct") is not None:
            parts.append(f"Yield:{r['actual_yield_pct']:.1f}%")
        if r.get("achieved_yield") is not None:
            parts.append(f"AchievedYield:{r['achieved_yield']}")
        if r.get("purity") is not None:
            parts.append(f"Purity:{r['purity']}%")
        if r.get("assay") is not None:
            parts.append(f"Assay:{r['assay']}%")
        if r.get("lod") is not None:
            parts.append(f"LOD:{r['lod']}%")
        if r.get("start_temp") is not None:
            t = f"Temp:{r['start_temp']}"
            if r.get("end_temp") and r["end_temp"] != r["start_temp"]:
                t += f"-{r['end_temp']}"
            t += "C"
            parts.append(t)
        if r.get("cycle_time_hrs") is not None:
            parts.append(f"Cycle:{r['cycle_time_hrs']}h")
        if r.get("allocated_to"):
            parts.append(f"By:{r['allocated_to']}")
        if r.get("observation"):
            parts.append(f"Obs:{r['observation'][:120]}")
        if r.get("conclusion"):
            parts.append(f"Conc:{r['conclusion'][:120]}")
        if r.get("impurities"):
            imps = r["impurities"]
            if isinstance(imps, str):
                try: imps = json.loads(imps)
                except: pass
            if isinstance(imps, list):
                imp_str = "; ".join(
                    f"{i.get('name','?')}={i.get('value_pct','?')}% RRT={i.get('rrt','?')}"
                    for i in imps[:5]
                )
                parts.append(f"Impurities:[{imp_str}]")
        if r.get("semantic_distance") is not None:
            parts.append(f"Similarity:{1 - r['semantic_distance']:.2f}")
        lines.append("  " + " | ".join(parts))
    return "\n".join(lines)

def vec_to_pgstr(vec: list) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"

def build_fallback_agg_sql(question: str, intent: Intent) -> str:
    where_parts = []
    proj = re.search(r'MP-\d+', question, re.IGNORECASE)
    stage = re.search(r'\b([A-Z]\d{2})\b', question)
    stat = re.search(r'\b(completed|ongoing|failed|discarded)\b', question, re.IGNORECASE)
    sci = re.search(r'by\s+([A-Z][a-z]+)', question)

    if proj:  where_parts.append(f"project_code='{proj.group().upper()}'")
    if stage: where_parts.append(f"stage='{stage.group()}'")
    if stat:  where_parts.append(f"status='{stat.group().upper()}'")
    if sci:   where_parts.append(f"allocated_to ILIKE '%{sci.group(1)}%'")

    where = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    if intent == Intent.ANALYTICAL:
        return (
            f"SELECT project_code, stage, "
            f"ROUND(AVG(actual_yield_pct),2) AS avg_yield, "
            f"ROUND(MAX(actual_yield_pct),2) AS max_yield, "
            f"COUNT(*) AS total "
            f"FROM experiments {where} "
            f"GROUP BY project_code, stage ORDER BY avg_yield DESC NULLS LAST LIMIT 20"
        )
    else:
        if where_parts:
            return (
                f"SELECT project_code, COUNT(*) AS total "
                f"FROM experiments {where} "
                f"GROUP BY project_code ORDER BY total DESC"
            )
        else:
            return (
                "SELECT project_code, COUNT(*) AS total "
                "FROM experiments "
                "GROUP BY project_code ORDER BY total DESC"
            )

def build_raw_answer(question: str, rows: list, intent: Intent) -> str:
    """Fallback answer built directly from DB rows when Modal returns empty."""
    if not rows:
        return f"No experiments found matching: '{question}'"

    if intent in (Intent.META, Intent.ANALYTICAL):
        parts = []
        for r in rows:
            total = r.get("total") or r.get("count")
            proj = r.get("project_code", "")
            avg = r.get("avg_yield")
            if total is not None and proj:
                parts.append(f"{proj}: {total} experiments")
            elif avg is not None and proj:
                parts.append(f"{proj}: avg yield {avg}%")
        if parts:
            return "Results:\n" + "\n".join(f"  - {p}" for p in parts)

    n = len(rows)
    lines = [f"Found {n} experiment(s):"]
    for r in rows[:5]:
        eid = r.get("experiment_id", "?")
        proj = r.get("project_code", "")
        yld = r.get("actual_yield_pct")
        stat = r.get("status", "")
        sci = r.get("allocated_to", "")
        parts = [eid]
        if proj: parts.append(f"Project {proj}")
        if stat: parts.append(stat)
        if yld is not None: parts.append(f"Yield {yld:.1f}%")
        if sci:  parts.append(f"by {sci}")
        lines.append("  - " + " | ".join(parts))
    if n > 5:
        lines.append(f"  ... and {n - 5} more")
    return "\n".join(lines)

# -- Chat endpoint -------------------------------------------------------------

@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    question = req.question.strip()
    session_id = req.session_id
    top_k = req.top_k or TOP_K_RESULTS

    log.info(f"[{session_id}] Q: {question}")
    session = get_session(session_id)
    question = session.resolve_question(question)

    # -- Step 1: Classify ------------------------------------------------------
    intent, conf = classify(question)
    log.info(f"[{session_id}] Intent={intent} conf={conf:.2f}")

    embed_svc, sql_svc, answer_svc = get_modal_services()

    # -- Steps 2+3: Embed + SQL plan in parallel -------------------------------
    needs_vector = intent not in (Intent.META, Intent.ANALYTICAL) or conf < 0.8
    history_text = session.get_history_for_prompt()

    async def _embed():
        if not needs_vector:
            return None
        try:
            vec = await embed_svc().embed.remote.aio(question, is_query=True)
            log.info(f"[{session_id}] Embedded OK")
            return vec_to_pgstr(vec)
        except Exception as e:
            log.error(f"Embed failed: {e}")
            return None

    async def _sql_plan():
        try:
            plan = await sql_svc().generate.remote.aio(
                question=question,
                schema=SCHEMA_CONTEXT,
                history=history_text,
                history_turns=len(session.turns) // 2,
            )
            log.info(f"[{session_id}] SQL plan: {plan}")
            return plan
        except Exception as e:
            log.error(f"SQL gen failed: {e}")
            return {
                "intent": intent.value,
                "sql_filters": None,
                "impurity_filters": None,
                "agg_sql": None,
                "vector_search": needs_vector,
                "top_k": top_k,
            }

    vector_str, sql_plan = await asyncio.gather(_embed(), _sql_plan())

    # -- Step 4: Reconcile intent ----------------------------------------------
    raw_intent = sql_plan.get("intent", intent.value)
    try:
        parsed_intent = intent if "|" in str(raw_intent) else Intent(raw_intent)
    except ValueError:
        parsed_intent = intent
    final_intent = intent if conf >= 0.85 else parsed_intent
    filters = sql_plan.get("sql_filters") or ""
    impurity_filters = sql_plan.get("impurity_filters") or ""
    agg_sql = sql_plan.get("agg_sql") or ""

    if not sql_plan.get("vector_search") and intent in (Intent.SEMANTIC, Intent.HYBRID):
        sql_plan["vector_search"] = True

    # Validate agg_sql — must start with SELECT
    if final_intent in (Intent.META, Intent.ANALYTICAL):
        if not agg_sql.strip().upper().startswith("SELECT"):
            agg_sql = build_fallback_agg_sql(question, final_intent)
            log.info(f"[{session_id}] Using fallback agg_sql: {agg_sql}")

    # -- Step 5: Execute query -------------------------------------------------
    try:
        rows, sql_used = execute_query(
            intent = final_intent,
            filters = impurity_filters if final_intent == Intent.IMPURITY else filters,
            vector_str = vector_str if sql_plan.get("vector_search") else None,
            agg_sql = agg_sql,
            top_k = min(int(sql_plan.get("top_k") or top_k), 20),
        )
        log.info(f"[{session_id}] Query returned {len(rows)} rows")
    except Exception as e:
        log.error(f"DB Execution failed: {e}")
        raise HTTPException(status_code=500, detail=f"Database query failed: {e}")
        if len(rows) == 0 and final_intent == Intent.HYBRID and vector_str:
            log.info(f"[{session_id}] HYBRID returned 0 rows — retrying as SEMANTIC")
            try:
                rows, sql_used = execute_query(
                    intent     = Intent.SEMANTIC,
                    filters    = "",
                    vector_str = vector_str,
                    agg_sql    = "",
                    top_k      = min(int(sql_plan.get("top_k") or top_k), 20),
                )
                log.info(f"[{session_id}] SEMANTIC fallback returned {len(rows)} rows")
            except Exception as e2:
                log.error(f"SEMANTIC fallback failed: {e2}")

    # -- Step 6: Synthesize answer ---------------------------------------------
    results_text = rows_to_text(rows, final_intent)
    try:
        answer = await answer_svc().generate.remote.aio(
            question = question,
            results_text = results_text,
            row_count = len(rows),
            history = history_text,
        )
        log.info(f"[{session_id}] Answer generated OK")
        if not answer or not answer.strip():
            log.warning(f"[{session_id}] Empty answer from Modal — using raw fallback")
            answer = build_raw_answer(question, rows, final_intent)
    except Exception as e:
        log.error(f"Answer gen failed: {e}")
        answer = build_raw_answer(question, rows, final_intent)

    # -- Step 7: Update session ------------------------------------------------
    session.add_turn("user", question)
    session.add_turn("assistant", answer,
                     meta={"intent": final_intent.value, "row_count": len(rows)})
    session.update_results(
        experiment_ids=[r.get("experiment_id", "") for r in rows[:10]],
        filters={"sql": filters, "intent": final_intent.value},
        intent=final_intent.value,
    )

    return ChatResponse(
        answer = answer,
        intent = final_intent.value,
        row_count = len(rows),
        sql_used = sql_used,
        session_id = session_id,
    )

# -- Health check --------------------------------------------------------------

@app.get("/health", response_model=HealthResponse)
async def health():
    db_status = "ok"
    try:
        conn = psycopg2.connect(**PG_CONFIG)
        with conn.cursor() as c:
            c.execute("SELECT COUNT(*) FROM experiments;")
            count = c.fetchone()[0]
        conn.close()
        db_status = f"ok ({count} experiments)"
    except Exception as e:
        db_status = f"error: {e}"

    modal_status = "ok"
    try:
        import modal
        modal.Cls.from_name(MODAL_APP_NAME, "EmbedService")
    except Exception as e:
        modal_status = f"error: {e}"

    return HealthResponse(
        status = "ok" if "error" not in db_status else "degraded",
        db = db_status,
        modal = modal_status,
    )

@app.get("/")
async def root():
    return FileResponse("/opt/rnd_pipeline/rnd_chatbot_ui.html")