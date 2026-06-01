from pydantic import BaseModel, Field
from typing import Optional


class ChatRequest(BaseModel):
    question:   str           = Field(..., min_length=3, max_length=1000)
    session_id: str           = Field(..., min_length=1, max_length=64)
    top_k:      Optional[int] = Field(default=10, ge=1, le=50)


class ChatResponse(BaseModel):
    answer:     str
    intent:     str
    row_count:  int
    sql_used:   Optional[str] = None
    session_id: str
    error:      Optional[str] = None


class HealthResponse(BaseModel):
    status:  str
    db:      str
    modal:   str
    version: str = "1.0.0"