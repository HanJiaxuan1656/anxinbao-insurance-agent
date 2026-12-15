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


@dataclass(frozen=True)
class ProductTerms:
    amounts: tuple[int, ...] = ()
    periods: tuple[str, ...] = ()
    payments: tuple[str, ...] = ()
    deductible: int | None = None
    match_payment: bool = False
    health_required: bool = True
    guardian_required: bool = False
    amount_label: str | None = None


# 按条款文件绑定，不把同险种的附加责任、累计给付上限当作主险保额。空值沿用专属模板或险种演示档位。
_LIFE = ('lifetime',)
_TERM = ('20y', '30y', 'to_60', 'to_70')
_CLAUSE_RULES = {
    '安和人寿康护一生2026重大疾病保险条款.md': ProductTerms((500_000,), _LIFE, ('10y', '20y', '30y')),
    '恒安人寿少儿守护星3号重疾险条款.md': ProductTerms((300_000, 500_000, 800_000), ('to_30',), ('10y', '20y'), guardian_required=True),
    '瑞泰健康臻享重疾多次给付计划条款.md': ProductTerms((400_000,), _LIFE, ('15y', '20y', '30y')),
    '安和财险安心百万医疗险2026家庭版条款.md': ProductTerms((3_000_000,), deductible=10_000),
    '恒安健康悦享中高端住院医疗险条款.md': ProductTerms((8_000_000,), deductible=0, amount_label='住院医疗保额'),
    '瑞泰财险慢病无忧门急诊医疗险条款.md': ProductTerms((20_000,), deductible=100, amount_label='门急诊医疗保额'),
    '安和人寿安和传世2026增额终身寿险条款.md': ProductTerms(periods=_LIFE, payments=('3y', '5y', '10y')),
    '恒安人寿恒安福寿定期寿险B款条款.md': ProductTerms((500_000, 1_000_000), _TERM, _TERM, match_payment=True),
    '瑞泰人寿瑞泰年年盈年金保险分红型条款.md': ProductTerms(periods=_LIFE),
    '安和财险行者无忧综合意外险尊享版条款.md': ProductTerms((1_000_000,)),
    '恒安财险银发守护老年意外险条款.md': ProductTerms((200_000,), health_required=False),
    '瑞泰财险安心出行交通意外险条款.md': ProductTerms((5_000_000,), amount_label='航空意外保额'),
    '安和财险安康保百万医疗险2027免健告版条款.md': ProductTerms((3_000_000,), deductible=10_000, health_required=False),
    '恒安健康悦享尊享中高端医疗险家庭版条款.md': ProductTerms((8_000_000,), deductible=0),
    '瑞泰财险三高无忧百万医疗险条款.md': ProductTerms((2_000_000,), deductible=5000),
    '安和财险安心门诊急诊医疗险2027条款.md': ProductTerms((20_000,), deductible=100, amount_label='门急诊医疗保额'),
    '恒安财险抗癌卫士防癌医疗保险条款.md': ProductTerms((4_000_000,), deductible=0, amount_label='防癌医疗保额'),
    '瑞泰健康特药安心院外特药险条款.md': ProductTerms((2_000_000,), deductible=0, amount_label='院外特药保额'),
    '安和人寿长护安心长期医疗险20年续保条款.md': ProductTerms((4_000_000,), deductible=10_000),
    '恒安人寿童心无忧少儿住院医疗险条款.md': ProductTerms((500_000,), deductible=0, amount_label='住院医疗保额'),
    '瑞泰人寿银发安康老年医疗险条款.md': ProductTerms((2_000_000,), deductible=20_000),
    '安和财险行者安心综合意外险标准版条款.md': ProductTerms((500_000,)),
    '恒安财险福寿安康老年意外险条款.md': ProductTerms((200_000,), health_required=False),
    '瑞泰财险畅行天下交通意外险航空版条款.md': ProductTerms((8_000_000,), amount_label='航空意外保额'),
    '安和人寿童行守护少儿意外险条款.md': ProductTerms((200_000,), amount_label='意外伤残保额（身故另有限额）'),
    '恒安人寿环球畅游旅行意外险条款.md': ProductTerms((1_000_000,)),
    '瑞泰健康跃动无忧运动意外险条款.md': ProductTerms((600_000,)),
    '安和财险骑行安心电动自行车意外险条款.md': ProductTerms((300_000,)),
    '安和人寿康宁守护2027重大疾病保险条款.md': ProductTerms((600_000,)),
    '恒安人寿小星星少儿重疾险终身版条款.md': ProductTerms((500_000,), _LIFE),
    '瑞泰健康多重守护重疾给付计划条款.md': ProductTerms((750_000,)),
    '安和健康康悦安心重疾险单次给付条款.md': ProductTerms((400_000,)),
    '恒安健康银发康宁防癌疾病保险条款.md': ProductTerms((300_000,)),
    '安和人寿安和传世2027增额终身寿险分红型条款.md': ProductTerms(periods=_LIFE),
    '恒安人寿恒安福享定期寿险2027条款.md': ProductTerms((500_000, 1_000_000, 1_500_000), ('20y', '30y')),
    '瑞泰人寿瑞泰岁岁盈养老年金保险条款.md': ProductTerms(periods=_LIFE),
}


def product_terms(product: Product) -> ProductTerms:
    return _CLAUSE_RULES.get(product.clause_name, ProductTerms())


def occupation_options(product: Product) -> tuple[str, ...]:
    match = re.search(r'([1-6])\s*[-~至到]\s*([1-6])\s*类职业', product.target_group or '')
    if match:
        low, high = map(int, match.groups())
        if low > high:
            raise InvalidPricingParamsError('产品职业范围无效，请联系客服核对')
        if (low, high) != (1, 6):
            return tuple(str(i) for i in range(low, high + 1))
    return ('1-4', '5-6') if product.category == 'accident' else ()


def default_periods(product: Product) -> tuple[str, ...]:
    periods = product_terms(product).periods
    if periods:
        return periods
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
