"""只核对明确写出的医疗额度和免赔额，不推断保单适用条件或赔付结论。"""

import re
import unicodedata
from decimal import Decimal


_BENEFIT = r"一般(?:住院)?医疗|一般住院保障|(?:重大疾病|重疾)(?:住院)?医疗|免赔额"
_LIMIT = r"(?:保险金)?(?:项下的|的)?[:|]?(?:年度)?(?:给付限额|限额|保险金额|保额|保障额度|额度|上限)?"
_MONEY = r"(\d{1,14}(?:\.\d{1,2})?)(万元?|元)"
_AMOUNT = re.compile(
    rf"({_BENEFIT}){_LIMIT}[:|]?(?:年度)?(?:为|是|最高|为最高|最高为|最高可达)?[¥￥]?{_MONEY}"
)
_PAIRED = re.compile(
    rf"({_BENEFIT}){_LIMIT}[、和与及,]({_BENEFIT}){_LIMIT}分别[为是:]?{_MONEY}[、和与及,]{_MONEY}"
)
_SECTION_AMOUNT = re.compile(rf"(?:年度给付限额|年度限额|保险金额)[:为]?{_MONEY}")
_REF_GROUP = re.compile(r"(?:\[ref-\d+\]\s*)+")


def _compact(text: str) -> str:
    text = re.sub(r"[\s*`]", "", unicodedata.normalize("NFKC", text))
    return re.sub(r"(?<=\d),(?=\d{3}(?:,|\.|万|元))", "", text)


def _field(label: str) -> str:
    if label == "免赔额":
        return label
    return "一般医疗" if label.startswith("一般") else "重疾医疗"


def _yuan(value: str, unit: str) -> Decimal:
    return Decimal(value) * (10000 if unit.startswith("万") else 1)


def _pairs(text: str) -> set[tuple[str, Decimal]]:
    text = _compact(text)
    pairs = {(_field(label), _yuan(value, unit)) for label, value, unit in _AMOUNT.findall(text)}
    for left, right, a, unit_a, b, unit_b in _PAIRED.findall(text):
        pairs.add((_field(left), _yuan(a, unit_a)))
        pairs.add((_field(right), _yuan(b, unit_b)))
    return pairs


def _source_pairs(source: dict) -> set[tuple[str, Decimal]]:
    text = source["content"]
    pairs = _pairs(text)
    # 某些父块只有末级标题指明责任（如“第三条 一般医疗保险金”）。
    path = source.get("section_path")
    if isinstance(path, list) and path and isinstance(path[-1], str):
        labels = {_field(s) for s in re.findall(_BENEFIT, path[-1])} - {"免赔额"}
        if len(labels) == 1 and not any(field != "免赔额" for field, _ in pairs):
            label = labels.pop()
            pairs.update((label, _yuan(v, u)) for v, u in _SECTION_AMOUNT.findall(_compact(text)))
    return pairs


def medical_amounts_supported(answer: str, sources: dict[str, dict]) -> bool | None:
    """按就近的后置角标组核对 (责任, 元)。无可解析声明时不计分，而非判对。"""
    checked = False
    start = 0
    for group in _REF_GROUP.finditer(answer):
        claims = _pairs(answer[start:group.start()])
        start = group.end()
        if not claims:
            continue
        checked = True
        evidence = set()
        for key in re.findall(r"ref-\d+", group.group()):
            if key in sources:
                evidence.update(_source_pairs(sources[key]))
        if not claims <= evidence:
            return False
    if _pairs(answer[start:]):  # 最后一个引用之后的金额没有对应条款
        return False
    return True if checked else None
