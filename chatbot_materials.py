import psycopg2
import psycopg2.extras
from typing import List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from chatbot_settings import PG_CONFIG

router = APIRouter(prefix="/experiment", tags=["Experiment Detail"])

def get_conn():
    # In a production FastAPI app, consider using a connection pool (psycopg2.pool)
    return psycopg2.connect(**PG_CONFIG)

# --- Response models ---

class MaterialRow(BaseModel):
    material_name:   Optional[str] = None
    material_catg:   Optional[str] = None
    material_qty:    Optional[float] = None
    material_source: Optional[str] = None

class ImpurityRow(BaseModel):
    imp_type:  Optional[str] = None
    name:      Optional[str] = None
    rrt:       Optional[float] = None
    rt:        Optional[float] = None
    value_pct: Optional[float] = None

class ExperimentDetail(BaseModel):
    experiment_id:     str
    project_code:      Optional[str] = None
    stage:             Optional[str] = None
    lnb:               Optional[str] = None
    start_date:        Optional[str] = None
    reaction_type:     Optional[str] = None
    category:          Optional[str] = None
    purpose:           Optional[str] = None
    aim:               Optional[str] = None
    input:             Optional[float] = None
    output:            Optional[float] = None
    wet_wt:            Optional[float] = None
    dry_wt:            Optional[float] = None
    theoretical_yield: Optional[float] = None
    target_yield:      Optional[float] = None
    actual_yield:      Optional[float] = None
    achieved_yield:    Optional[float] = None
    actual_yield_pct:  Optional[float] = None
    start_temp:        Optional[float] = None
    end_temp:          Optional[float] = None
    temp_flag:         Optional[str] = None
    cycle_time_hrs:    Optional[float] = None
    lod:               Optional[float] = None
    purity:            Optional[float] = None
    assay:             Optional[float] = None
    observation:       Optional[str] = None
    conclusion:        Optional[str] = None
    remarks:           Optional[str] = None
    status:            Optional[str] = None
    allocated_to:      Optional[str] = None
    materials:         List[MaterialRow] = []
    impurities:        List[ImpurityRow] = []

# --- Endpoints ---

@router.get("/{experiment_id}", response_model=ExperimentDetail)
def get_experiment(experiment_id: str):
    """Full detail for a single experiment including materials and impurities."""
    with get_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # 1. Fetch Core Experiment Data
            cur.execute("""
                SELECT 
                    experiment_id, project_code, stage, lnb,
                    start_date::text AS start_date,
                    reaction_type, category, purpose, aim,
                    input, output, wet_wt, dry_wt,
                    theoretical_yield, target_yield, actual_yield,
                    achieved_yield, actual_yield_pct,
                    start_temp, end_temp, temp_flag,
                    cycle_time_hrs,
                    lod, purity, assay,
                    observation, conclusion, remarks,
                    status, allocated_to
                FROM experiments
                WHERE experiment_id = %s
            """, (experiment_id,))
            
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Experiment '{experiment_id}' not found")
            
            data = dict(row)

            # 2. Fetch Materials
            cur.execute("""
                SELECT material_name, material_catg, material_qty, material_source
                FROM experiment_materials
                WHERE exp_no = %s
                ORDER BY material_catg, material_name
            """, (experiment_id,))
            data["materials"] = [dict(r) for r in cur.fetchall()]

            # 3. Fetch Impurities
            cur.execute("""
                SELECT imp_type, name, rrt, rt, value_pct
                FROM experiment_impurities
                WHERE experiment_id = %s
                ORDER BY value_pct DESC NULLS LAST
            """, (experiment_id,))
            data["impurities"] = [dict(r) for r in cur.fetchall()]

    return ExperimentDetail(**data)

@router.get("/{experiment_id}/materials", response_model=List[MaterialRow])
def get_materials(experiment_id: str):
    """All materials used in a specific experiment."""
    with get_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT material_name, material_catg, material_qty, material_source
                FROM experiment_materials
                WHERE exp_no = %s
                ORDER BY material_catg, material_name
            """, (experiment_id,))
            rows = cur.fetchall()
            if not rows:
                return [] # Return empty list instead of 404 for better API consistency
            return [MaterialRow(**dict(r)) for r in rows]

@router.get("/{experiment_id}/impurities", response_model=List[ImpurityRow])
def get_impurities(experiment_id: str):
    """All impurity data for a specific experiment."""
    with get_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT imp_type, name, rrt, rt, value_pct
                FROM experiment_impurities
                WHERE experiment_id = %s
                ORDER BY value_pct DESC NULLS LAST
            """, (experiment_id,))
            rows = cur.fetchall()
            if not rows:
                return []
            return [ImpurityRow(**dict(r)) for r in rows]