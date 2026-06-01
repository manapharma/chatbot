"""
Intent classifier - pure regex/keyword rules, zero LLM cost.
Called on every question before any Modal call.
"""
import re
from enum import Enum
from typing import Tuple

class Intent(str, Enum):
    QUANTITATIVE = "QUANTITATIVE"
    SEMANTIC     = "SEMANTIC"
    HYBRID       = "HYBRID"
    IMPURITY     = "IMPURITY"
    ANALYTICAL   = "ANALYTICAL"
    META         = "META"

# ── Pattern sets ──────────────────────────────────────────────────────────────

_QUANTITATIVE = [
    r"\byield\s*(above|below|greater|less|more|over|under|>|<|>=|<=)\s*\d",
    r"\byield\s+is\s+(more|greater|less|above|below)\s+than",
    r"\bactual\s+yield\s+is\s+(more|greater|less)\s+than",
    r"\bmore\s+than\s+\d+\s*(gram|g\b|ml)",
    r"\bactual.?yield\s*(above|below|more|greater|less|over|under|>|<)\s*\d",
    r"\bpurity\s*(above|below|>|<|more|greater|less)\s*\d",
    r"\bpurity\s*(is\s*)?(above|below|>|<)\s*\d",
    r"\bassay\s*(above|below|>|<)\s*\d",
    r"\blod\s*(above|below|>|<)\s*\d",
    r"\btemp(erature)?\s*(above|below|>|<|exceed|under)\s*\d",
    r"\btemperature\s+(below|above|under|over|>|<)\s*\d",
    r"\bstatus\s*(is|=|')\s*(completed|ongoing|discarded|failed)",
    r"\b(completed|ongoing|discarded|failed)\s+reactions?\b",
    r"\b(completed|ongoing|discarded|failed)\s+experiments?\b",
    r"\bcycle.?time\s*(above|below|>|<)\s*\d",
    r"\breaction.?time\s*(above|below|>|<)\s*\d",
]

_IMPURITY = [
    r"\bdimer\s*(above|below|>|<|\d)",
    r"\bdimer\s+(level|detected|found|present|percentage)",
    r"\bdimer\s+impurit\w*\s*(above|below|>|<|\d|level|detected|found|present)",
    r"\bsmui\b",
    r"\brrt\b",
    r"\bretention.?time\b",
    r"\bunknown\s+(impurit|peak)",
    r"\bknown\s+impurit",
    r"\bimpurity\s+(above|below|>|<)\s*\d",
    r"\bimpurity\s+level",
    r"\bimpurity\s+percentage",
    r"\bwhich\s+experiments?\s+have\s+.*(impurit|dimer|smui)",
    r"\bshow\s+experiments?\s+with\s+.*(impurit|dimer|smui)",
    r"\bfind\s+.*(impurit|dimer|smui).*(above|below|>|<|\d)",
    r"\bimpurit(y|ies)\s*(above|below|>|<|level|peak|detected|found|present)",
]

_META = [
    r"^how\s+many\s+experiment",
    r"^how\s+many\s+reaction",
    r"^count\s+(all|the|experiment|reaction)",
    r"^list\s+all\s+(unique|distinct)",
    r"^what\s+are\s+all\s+the",
    r"^how\s+many\s+(project|stage|status)",
    r"^total\s+(number|count)",
    r"which\s+scientist\s+ran\s+the\s+most",
]

_ANALYTICAL = [
    r"\baverage\b",
    r"\bavg\b",
    r"\bbest\b.*(yield|purity|assay)",
    r"\bworst\b.*(yield|purity|assay)",
    r"\bhighest\b.*(yield|purity|assay)",
    r"\blowest\b.*(yield|purity|assay)",
    r"\bcompare\b",
    r"\btrend\b",
    r"\brank\b",
    r"\btop\s+\d",
    r"\bgroup\s+by\b",
    r"\bper\s+(stage|project|reaction|scientist)",
]

_SEMANTIC = [
    r"\bsimilar\s+to\b",
    r"\blike\s+(experiment|reaction|MP-)",
    r"\babout\b.*(synthesis|purification|impurit|yield|reaction)",
    r"\babout.*dimer",
    r"\babout\s+(dimer|impurit|smui|control|formation)",
    r"\bfind\s+experiments?\s+(where|that|with)\s+\w+\s+(was|were|occurred|observed)",
    r"\bprecipitat",
    r"\bcolor\s+change",
    r"\bsolid\s+form",
    r"\bfree\s+base",
    r"\bcrystallin",
    r"\bexothermic\b",
    r"\bexperiments?\s+involving\b",
    r"\breactions?\s+involving\b",
]

_HYBRID_NUMERIC = [
    r"\byield\s*(above|below|>|<)\s*\d",
    r"\bpurity\s*(above|below|>|<)\s*\d",
    r"\btemp(erature)?\s*(above|below|>|<|exceed)\s*\d",
    r"\b(completed|ongoing|discarded|failed)\b",
]

_HYBRID_QUALITATIVE = [
    r"\bmannich\b",
    r"\bfriedel\b",
    r"\bnucleophilic\b",
    r"\bbromination\b",
    r"\besterif",
    r"\bcycliz",
    r"\bcondensation\b",
    r"\bpurification\b",
    r"\breaction\s+type\b",
    r"\bstage\s+[A-Z]\d",
    r"\bproject\s+MP-\d",
    r"\ballocated\s+to\b",
    r"\bscientist\b",
    r"\bby\s+[A-Z][a-z]+\b",
    r"\bwhere\s+temp",
    r"\bexceed(ed)?\b",
]

def _match_any(patterns: list, text: str) -> bool:
    for p in patterns:
        if re.search(p, text, re.IGNORECASE):
            return True
    return False

def classify(question: str) -> Tuple[Intent, float]:
    q = question.strip()

    # IMPURITY — only for questions querying impurity data
    if _match_any(_IMPURITY, q):
        return Intent.IMPURITY, 0.95

    # META
    if _match_any(_META, q):
        return Intent.META, 0.95

    # ANALYTICAL
    if _match_any(_ANALYTICAL, q):
        return Intent.ANALYTICAL, 0.90

    # HYBRID — numeric + qualitative
    has_numeric     = _match_any(_HYBRID_NUMERIC, q)
    has_qualitative = _match_any(_HYBRID_QUALITATIVE, q)
    if has_numeric and has_qualitative:
        return Intent.HYBRID, 0.90

    # QUANTITATIVE
    if _match_any(_QUANTITATIVE, q):
        return Intent.QUANTITATIVE, 0.85

    # SEMANTIC
    if _match_any(_SEMANTIC, q):
        return Intent.SEMANTIC, 0.80

    # Default
    return Intent.HYBRID, 0.50