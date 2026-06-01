"""
Modal GPU services — all three run on A10G.
Deploy: modal deploy /opt/rnd_pipeline/modal_services.py
"""
import modal
import json
import os
import re
from pathlib import Path
from typing import Optional

app = modal.App("rnd-chatbot")

# ── Shared GPU image ──────────────────────────────────────────────────────────

gpu_image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "torch==2.2.0",
        "numpy<2",
        "sentencepiece==0.1.99",
        "transformers==4.40.0",
        "sentence-transformers==2.7.0",
        "accelerate==0.29.0",
        "einops==0.7.0",
    )
    .env({"HF_TOKEN": os.environ.get("HF_TOKEN", "")})
)

# ── Prompt strings embedded directly (no file mount needed) ──────────────────

SQL_GENERATION_PROMPT = """You are a pharmaceutical R&D database expert. Convert the scientist’s question into a JSON query plan.

DATABASE SCHEMA:
{schema}

OUTPUT FORMAT — return ONLY this JSON, no explanation:
{{
"intent": "QUANTITATIVE|SEMANTIC|HYBRID|IMPURITY|ANALYTICAL|META",
"sql_filters": "<valid SQL WHERE clause using only schema columns, or null>",
"impurity_filters": "<SQL condition on experiment_impurities columns, or null>",
"agg_sql": "<full aggregation SQL for ANALYTICAL/META intents, or null>",
"vector_search": true|false,
"top_k": <integer 1-20>
}}

RULES:
- sql_filters: only use column names from the schema above. No subqueries. No JOINs. No semicolons.
- For text columns use ILIKE for partial matches: reaction_type ILIKE '%mannich%'
- For percentages: actual_yield_pct, purity, assay, lod are 0-100 scale
- Temperature: start_temp = beginning of reaction, end_temp = final temperature
- If question mentions impurities (dimer, SMUI, unknown peaks) set intent=IMPURITY
- For aggregations (average, count, best, worst) set intent=ANALYTICAL and write full agg_sql
- vector_search=true when question has descriptive/qualitative language
- vector_search=false when question is purely numeric

FEW-SHOT EXAMPLES:

Q: "Find all completed reactions with yield above 80%"
A: {{"intent":"QUANTITATIVE","sql_filters":"status='COMPLETED' AND actual_yield_pct > 80","impurity_filters":null,"agg_sql":null,"vector_search":false,"top_k":10}}

CONVERSATION HISTORY (last {history_turns} turns):
{history}

SCIENTIST QUESTION: {question}

JSON:
"""

ANSWER_SYNTHESIS_PROMPT = """You are an expert pharmaceutical R&D assistant. 
Provide a clear, direct answer in plain English. Be concise and factual.

SCIENTIST QUESTION: {question}
RETRIEVED EXPERIMENTS ({row_count} found):
{results}
CONVERSATION HISTORY:
{history}

ANSWER:
"""

# ── 1. EMBED SERVICE ──────────────────────────────────────────────────────────

@app.cls(
    gpu="A10G",
    image=gpu_image,
    enable_memory_snapshot=True,
    scaledown_window=120,
    timeout=60,
    startup_timeout=300,
)
class EmbedService:
    @modal.enter()
    def load(self):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(
            "mixedbread-ai/mxbai-embed-large-v1",
            device="cuda",
        )

    @modal.method()
    def embed(self, text: str, is_query: bool = False) -> list:
        if is_query:
            text = f"Represent this sentence for searching relevant passages: {text}"
        vec = self.model.encode(text, normalize_embeddings=True)
        return vec.tolist()

# ── 2. SQL GENERATOR ──────────────────────────────────────────────────────────

@app.cls(
    gpu="A10G",
    image=gpu_image,
    enable_memory_snapshot=True,
    scaledown_window=300,
    timeout=60,
    startup_timeout=300,
)
class SQLGeneratorService:
    @modal.enter()
    def load(self):
        from transformers import AutoTokenizer, AutoModelForCausalLM
        from huggingface_hub import login
        import torch
        hf_token = os.environ.get("HF_TOKEN", "")
        if hf_token:
            login(token=hf_token)
        model_id = "mistralai/Mistral-7B-Instruct-v0.3"
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        self.model = AutoModelForCausalLM.from_pretrained(
            model_id,
            torch_dtype=torch.float16,
            device_map="cuda",
        )
        self.model.eval()
        self.prompt_template = SQL_GENERATION_PROMPT

    @modal.method()
    def generate(
        self,
        question: str,
        schema: str,
        history: str = "",
        history_turns: int = 0,
    ) -> dict:
        import torch

        prompt = self.prompt_template.format(
            schema=schema,
            question=question,
            history=history or "No previous conversation.",
            history_turns=history_turns,
        )

        inputs = self.tokenizer(prompt, return_tensors="pt").to("cuda")
        with torch.no_grad():
            out = self.model.generate(
                **inputs,
                max_new_tokens=256,
                temperature=0.05,
                do_sample=False,
                pad_token_id=self.tokenizer.eos_token_id,
            )
        raw = self.tokenizer.decode(
            out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
        ).strip()

        return _parse_json_safe(raw)

# ── 3. ANSWER GENERATOR ───────────────────────────────────────────────────────

@app.cls(
    gpu="A10G",
    image=gpu_image,
    enable_memory_snapshot=True,
    scaledown_window=300,
    timeout=90,
    startup_timeout=300,
)
class AnswerGeneratorService:
    @modal.enter()
    def load(self):
        from transformers import AutoTokenizer, AutoModelForCausalLM
        from huggingface_hub import login
        import torch
        hf_token = os.environ.get("HF_TOKEN", "")
        if hf_token:
            login(token=hf_token)
        model_id = "mistralai/Mistral-7B-Instruct-v0.3"
        self.tokenizer = AutoTokenizer.from_pretrained(model_id)
        self.model = AutoModelForCausalLM.from_pretrained(
            model_id,
            torch_dtype=torch.float16,
            device_map="cuda",
        )
        self.model.eval()
        self.prompt_template = ANSWER_SYNTHESIS_PROMPT

    @modal.method()
    def generate(
        self,
        question: str,
        results_text: str,
        row_count: int,
        history: str = "",
    ) -> str:
        import torch

        prompt = self.prompt_template.format(
            question=question,
            results=results_text,
            row_count=row_count,
            history=history or "No previous conversation.",
        )

        inputs = self.tokenizer(prompt, return_tensors="pt").to("cuda")
        with torch.no_grad():
            out = self.model.generate(
                **inputs,
                max_new_tokens=512,
                temperature=0.3,
                do_sample=True,
                top_p=0.9,
                pad_token_id=self.tokenizer.eos_token_id,
            )
        return self.tokenizer.decode(
            out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True
        ).strip()

# ── JSON parse helper ─────────────────────────────────────────────────────────

def _parse_json_safe(raw: str) -> dict:
    """Extract JSON from LLM output robustly."""
    try:
        return json.loads(raw)
    except Exception:
        pass
    
    # Try extracting first {...} block
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if m:
        try:
            return json.loads(m.group())
        except Exception:
            pass
            
    return {
        "intent": "SEMANTIC",
        "sql_filters": None,
        "impurity_filters": None,
        "agg_sql": None,
        "vector_search": True,
        "top_k": 10,
    }