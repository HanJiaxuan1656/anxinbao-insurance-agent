from app.core.exceptions import ApplicationError


class InvalidOrderQuoteError(ApplicationError):
    status_code = 422
    code = "INVALID_ORDER_QUOTE"
    message = "试算报价单不存在、已失效或对应产品已下架，请重新试算"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class UnderwritingManualReviewError(ApplicationError):
    status_code = 422
    code = "UNDERWRITING_MANUAL_REVIEW_REQUIRED"
    message = "健康告知存在异常情况，暂不支持自动标准承保，请转人工核保复议"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class UnderwritingRejectedError(ApplicationError):
    status_code = 422
    code = "UNDERWRITING_REJECTED"
    message = "核保规则校验未通过"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class OrderConflictError(ApplicationError):
    status_code = 409
    code = "ORDER_CONFLICT"
    message = "订单状态或幂等校验冲突"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)
