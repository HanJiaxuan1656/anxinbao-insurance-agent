from app.core.exceptions import ApplicationError


class InvalidPlanProductsError(ValueError):
    """方案中的产品不存在或已不可推荐，需要重新选择候选产品。"""


class InsurancePlanDraftConflictError(ApplicationError):
    status_code = 409
    code = "INSURANCE_PLAN_DRAFT_CONFLICT"
    message = "该方案草稿已关联其他用户的确认记录"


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


class InsurancePlanNotDeletableError(ApplicationError):
    """已投保或投保中的保险方案不可删除"""

    status_code = 409
    code = "INSURANCE_PLAN_NOT_DELETABLE"
    message = "已有产品投保或处于投保中的保险方案不可删除"
