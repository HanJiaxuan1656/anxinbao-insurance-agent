from app.core.exceptions import ApplicationError


class InvalidPlanProductsError(ValueError):
    """方案中的产品不存在或已不可推荐，需要重新选择候选产品。"""


class InsurancePlanNotFoundError(ApplicationError):
    """保险方案不存在或不属于当前用户"""

    status_code = 404
    code = "INSURANCE_PLAN_NOT_FOUND"
    message = "保险方案不存在或不属于当前用户"


class InsurancePlanItemNotFoundError(ApplicationError):
    """保险方案明细不存在或不属于当前方案"""

    status_code = 404
    code = "INSURANCE_PLAN_ITEM_NOT_FOUND"
    message = "保险方案明细不存在或不属于当前方案"
