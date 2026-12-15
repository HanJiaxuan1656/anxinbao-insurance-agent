"""试算和承保共用的投保年龄与保障期间规则。"""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta, timezone

from app.modules.product.models import Product

from .exceptions import InvalidPricingParamsError

BUSINESS_TZ = timezone(timedelta(hours=8))
PERIOD_KEY = 'coverage.coverage_period'
_AGE_RANGE = re.compile(r'(\d+)\s*(天|日|个月|月|周岁|岁)?\s*[-~至到]\s*(\d+)\s*(周岁|岁)?(?!\s*类)')


@dataclass(frozen=True)
class AgeLimits:
    minimum: int
    maximum: int
    min_days: int = 0
    min_months: int = 0

    def old_enough(self, birth: date, today: date) -> bool:
        if self.min_months:
            year, month = divmod(birth.month - 1 + self.min_months, 12)
            year += birth.year
            month += 1
            return today >= date(year, month, min(birth.day, monthrange(year, month)[1]))
        return (today - birth).days >= self.min_days


def product_age_limits(product: Product) -> AgeLimits:
    match = _AGE_RANGE.search(product.target_group or '')
    if match:
        low, unit, high, _ = match.groups()
        days = int(low) if unit in ('天', '日') else 0
        months = int(low) if unit in ('个月', '月') else 0
        minimum = months // 12 if months or days else int(low)
        if 0 <= minimum <= int(high) <= 105:
            return AgeLimits(minimum, int(high), days, months)
    if product.category == 'accident':
        return AgeLimits(18, 65)
    if product.category == 'critical_illness':
        return AgeLimits(0, 55)
    return AgeLimits(0, 70)


# 专属试算模板优先。下列默认模板按项目条款配置，不使用缴费年限或保证续保年限推断保障期。
_CLAUSE_PERIODS = {
    '安和人寿康护一生2026重大疾病保险条款.md': ('lifetime',),
    '恒安人寿少儿守护星3号重疾险条款.md': ('to_30',),
    '瑞泰健康臻享重疾多次给付计划条款.md': ('lifetime',),
    '恒安人寿小星星少儿重疾险终身版条款.md': ('lifetime',),
    '瑞泰人寿瑞泰年年盈年金保险分红型条款.md': ('lifetime',),
    '瑞泰人寿瑞泰岁岁盈养老年金保险条款.md': ('lifetime',),
    '恒安人寿恒安福寿定期寿险B款条款.md': ('20y', '30y', 'to_60', 'to_70'),
    # 该演示条款只约定长期，具体年限由试算时选择并写入保单。
    '恒安人寿恒安福享定期寿险2027条款.md': ('20y', '30y'),
}


def default_periods(product: Product) -> tuple[str, ...]:
    if product.clause_name in _CLAUSE_PERIODS:
        return _CLAUSE_PERIODS[product.clause_name]
    if product.category in ('medical', 'accident'):
        return ('1y',)
    if product.category == 'critical_illness':
        return ('to_70', 'lifetime')
    if product.category == 'life':
        title = f'{product.name} {product.clause_name}'
        if '终身寿险' in title:
            return ('lifetime',)
    raise InvalidPricingParamsError('产品未配置保障期限，暂无法试算，请联系客服核对')


def period_years(period: object, age: object) -> int | None:
    """终身返回 None。按年龄约定的期限以核保周岁计算保单周年数。"""
    if period == 'lifetime':
        return None
    if isinstance(period, str):
        if re.fullmatch(r'[1-9]\d?y', period):
            return int(period[:-1])
        if re.fullmatch(r'to_[1-9]\d?', period) and type(age) is int and 0 <= age < int(period[3:]):
            return int(period[3:]) - age
    raise InvalidPricingParamsError('保障期限缺失、无效或与被保人年龄不符，请重新试算')
