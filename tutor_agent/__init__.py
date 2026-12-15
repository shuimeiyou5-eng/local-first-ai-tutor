"""Local-first AI tutor and study agent.

Answers stay on the learner's machine by default; summary sync is
designed but not implemented yet. The AI is a
drafting partner, never the grading gatekeeper, and undecided results
are reported as undecided — never as incorrect.
"""

from .core import (
    AttemptSummary,
    CopyPasteAdapter,
    GradeResult,
    OllamaAdapter,
    OllamaUnavailableError,
    Problem,
    QuestItem,
    UnitProgress,
    grade,
    plan_quest,
    preview_math,
    route_tier,
)
from .problems import load_problems, problems_from_data
from .storage import EXPORT_WARNING, REVIEW_INTERVALS_DAYS, LearningStore

__version__ = "0.1.0"

__all__ = [
    "AttemptSummary",
    "CopyPasteAdapter",
    "EXPORT_WARNING",
    "GradeResult",
    "LearningStore",
    "OllamaAdapter",
    "OllamaUnavailableError",
    "Problem",
    "QuestItem",
    "REVIEW_INTERVALS_DAYS",
    "UnitProgress",
    "__version__",
    "grade",
    "load_problems",
    "plan_quest",
    "preview_math",
    "problems_from_data",
    "route_tier",
]
