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
from .problems import (
    ProblemValidationError,
    build_user_problem,
    load_problems,
    problems_from_data,
)
from .storage import (
    DEFAULT_USER_PROBLEMS_PATH,
    EXPORT_WARNING,
    REVIEW_INTERVALS_DAYS,
    LearningStore,
    StorageUnavailableError,
    UserProblemStore,
)

__version__ = "0.2.0"

__all__ = [
    "AttemptSummary",
    "CopyPasteAdapter",
    "DEFAULT_USER_PROBLEMS_PATH",
    "EXPORT_WARNING",
    "GradeResult",
    "LearningStore",
    "OllamaAdapter",
    "OllamaUnavailableError",
    "Problem",
    "ProblemValidationError",
    "QuestItem",
    "REVIEW_INTERVALS_DAYS",
    "StorageUnavailableError",
    "UnitProgress",
    "UserProblemStore",
    "__version__",
    "build_user_problem",
    "grade",
    "load_problems",
    "plan_quest",
    "preview_math",
    "problems_from_data",
    "route_tier",
]
