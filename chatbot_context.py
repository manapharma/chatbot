from typing import List, Dict, Optional
from datetime import datetime
import re

MAX_TURNS = 6   # keep last N turns in context window


class ConversationContext:
    """
    Stores conversation history per session.
    Resolves pronouns and references like:
      "show more like that"  → repeats last semantic search
      "filter those by stage B02" → applies filter to last result set
      "what about project 6004?"  → swaps project in last query
    """

    def __init__(self):
        self.turns: List[Dict] = []          # {role, content, intent, filters, results}
        self.last_experiment_ids: List[str] = []
        self.last_filters: Dict = {}
        self.last_intent: Optional[str] = None

    def add_turn(self, role: str, content: str, meta: Dict = None):
        self.turns.append({
            "role":    role,
            "content": content,
            "ts":      datetime.utcnow().isoformat(),
            **(meta or {}),
        })
        # Keep only last MAX_TURNS
        if len(self.turns) > MAX_TURNS * 2:
            self.turns = self.turns[-(MAX_TURNS * 2):]

    def update_results(self, experiment_ids: List[str], filters: Dict, intent: str):
        self.last_experiment_ids = experiment_ids
        self.last_filters        = filters
        self.last_intent         = intent

    def resolve_question(self, question: str) -> str:
        """
        Expand shorthand references using conversation history.
        """
        q = question.strip()
        q_lower = q.lower()

        # "show more" / "more results" / "more like these"
        if re.search(r"\bmore\b", q_lower) and len(q.split()) <= 4:
            if self.last_filters:
                return f"Show more experiments matching: {self._filters_to_text()}"

        # "filter those by X" / "from those, show X"
        if re.search(r"\b(those|them|these|the results?)\b", q_lower):
            if self.last_experiment_ids:
                ids = ", ".join(self.last_experiment_ids[:5])
                return f"{q} — from experiments {ids}"

        # "what about project X?" inherits previous context
        if re.search(r"^what about\b", q_lower) and self.last_filters:
            return f"{q} (in context of: {self._filters_to_text()})"

        return q

    def _filters_to_text(self) -> str:
        parts = []
        for k, v in self.last_filters.items():
            parts.append(f"{k}={v}")
        return ", ".join(parts) if parts else "previous search"

    def get_history_for_prompt(self) -> str:
        """Return last N turns as plain text for LLM context."""
        lines = []
        for t in self.turns[-(MAX_TURNS * 2):]:
            role = "Scientist" if t["role"] == "user" else "Assistant"
            lines.append(f"{role}: {t['content']}")
        return "\n".join(lines)

    def is_empty(self) -> bool:
        return len(self.turns) == 0


# In-memory store keyed by session_id
_sessions: Dict[str, ConversationContext] = {}


def get_session(session_id: str) -> ConversationContext:
    if session_id not in _sessions:
        _sessions[session_id] = ConversationContext()
    return _sessions[session_id]


def clear_session(session_id: str):
    _sessions.pop(session_id, None)