class InvalidPlanProductsError(ValueError):
    """方案中的产品不存在或已不可推荐，需要重新选择候选产品。"""
