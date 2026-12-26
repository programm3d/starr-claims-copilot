"""Page type from its printed words. No LLM: `None` means the words do not settle it."""

import re

from app.db.models import DocType

# A page type needs MIN_SCORE points and a clear lead. Headings are worth most.
RULES: dict[DocType, tuple[tuple[str, int], ...]] = {
    DocType.BILL: (
        (r"final ?bill|bill of supply|tax invoice|hospital bill|in-?patient bill", 3),
        (r"statement of account|account statement", 3),
        (r"\binvoice\b", 2),
        (r"\bbill (no|number|date)\b", 2),
        (r"\bparticulars\b", 1),
        (r"\bamount\b", 1),
        (r"\broom rent\b", 1),
        (r"\b(grand )?total\b", 1),
    ),
    DocType.DISCHARGE: (
        (
            r"(discharge|day ?-?care) ?(summary|card|report|note|certificate)"
            r"|summary (of|at|on) discharge",
            4,
        ),
        (r"\bwas admitted\b.*\bdischarged\b", 3),
        (r"\bdate of (admission|discharge)\b", 1),
        (r"\bdiagnosis\b", 1),
        (r"course in (the )?hospital", 2),
        (r"\btreating doctor\b", 1),
    ),
    DocType.ID: (
        (r"\bsum insured\b", 2),
        (r"\bmember( name| id)?\b", 1),
        (r"\b(health insurance|insurance card|e-?card)\b", 1),
        (r"\b(dob|date of birth)\b", 1),
        (r"\bplan\b", 1),
    ),
    DocType.PRESCRIPTION: (
        (r"\bprescription\b", 3),
        (r"\bm\.?b\.?b\.?s\b", 2),
        (r"\brx\b", 2),
        (r"\b(tab|cap|syp|inj)\b", 1),
        (r"\b[01]-[01]-[01]\b", 1),
    ),
    DocType.LAB: (
        (r"\b(pathology|diagnostics?|laboratory) (lab|report|centre|center)\b", 2),
        (r"\blab(oratory)? report\b", 3),
        (r"\bcollected\b", 1),
        (r"\bha?emoglobin\b", 2),
        (r"\b(wbc|platelets?|creatinine|g/dl|mg/dl|cumm)\b", 1),
    ),
}
MIN_SCORE = 3
MIN_LEAD = 2


def classify(text: str) -> DocType | None:
    words = " ".join(text.lower().split())
    scores = {
        kind: sum(points for pattern, points in rules if re.search(pattern, words))
        for kind, rules in RULES.items()
    }
    (best, top), (_, second) = sorted(scores.items(), key=lambda item: -item[1])[:2]
    return best if top >= MIN_SCORE and top - second >= MIN_LEAD else None
