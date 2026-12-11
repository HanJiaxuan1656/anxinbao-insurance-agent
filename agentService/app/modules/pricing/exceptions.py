from app.core.exceptions import ApplicationError


class ProductNotQuotableError(ApplicationError):
    status_code = 404
    code = "PRODUCT_NOT_QUOTABLE"
    message = "产品不存在或已下架，暂不支持保费试算"


class InvalidPricingParamsError(ApplicationError):
    status_code = 422
    code = "INVALID_PRICING_PARAMS"
    message = "试算参数无效"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class QuoteNotFoundError(ApplicationError):
    status_code = 404
    code = "QUOTE_NOT_FOUND"
    message = "试算报价单不存在或不属于当前用户"
