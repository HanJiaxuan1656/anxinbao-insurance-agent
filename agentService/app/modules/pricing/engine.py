"""定价引擎统一对外门面：保持向后兼容导入，内部按职责拆分至 schema_builder 与 calculator。"""

from app.modules.pricing.calculator import (
    QuoteCalculationOutcome,
    _matches_rate_item,
    calculate_demo_formula,
    default_period_combination,
    round_money,
    try_calculate_from_binding,
    try_calculate_from_rate_table,
)
from app.modules.pricing.schema_builder import (
    build_schema_read,
    compute_default_answers,
    validate_and_normalize_answers,
)

__all__ = [
    "QuoteCalculationOutcome",
    "_matches_rate_item",
    "build_schema_read",
    "calculate_demo_formula",
    "compute_default_answers",
    "default_period_combination",
    "round_money",
    "try_calculate_from_binding",
    "try_calculate_from_rate_table",
    "validate_and_normalize_answers",
]
