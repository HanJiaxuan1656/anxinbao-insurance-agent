"""Per-turn evidence checks shared by the advisor and claim workflow."""
import json
import re

from langchain_core.messages import AIMessage, ToolMessage
from langchain.agents.middleware import wrap_model_call

from app.agents.workflows.common import last_real_user_index
from app.common.medical_amounts import medical_amounts_supported
from app.core.capabilities import capabilities

UNAVAILABLE = "条款检索暂不可用，暂时无法核实保障范围，请稍后重试。"
NO_MATCH = "没有查询到相关保险条款。"
SENSITIVE = re.compile(r"条款|免责|除外责任|等待期|免赔|保障范围|报销|赔付条件|能赔|赔不赔|保不保|赔偿范围|理赔材料|赔付比例|保障责任|不予赔|可赔|不赔|能否赔|赔付范围|赔付标准|是否承保|不承保|属于保障|承保范围|可以赔|可以理赔|不保|能不能赔|拒赔条件|保障哪些|涵盖|可获赔")
CONCEPT_QUESTION = re.compile(
    r"什么是|什么叫|什么意思|含义|定义|通俗解释|怎么理解|科普|有什么区别|有何区别|区别是什么|区别在哪|作用是什么|有哪些类型|一般指"
)
PRODUCT_OR_POLICY_HINT = re.compile(
    r"《[^》]+》|这款|该产品|这个产品|那款|上述产品|我的保单|这张保单|我买的|产品编号|product_id|POL-",
    re.IGNORECASE,
)
_LOOKUP_TOOLS = frozenset({
    "resolve_product_by_name",
    "list_my_policies",
    "query_candidate_products",
})
REF = re.compile(r"\[(ref-\d+)\]")


def filter_tools(tools):
    return [t for t in tools if capabilities.retrieval is not False
            or getattr(t, "name", None) != "query_product_clause"]


def _format_product_label(product_id: int, product_labels: dict[int, str]) -> str:
    raw = (product_labels.get(product_id) or "").strip()
    if not raw:
        return f"产品 {product_id}"
    cleaned = re.sub(r"\.(?:pdf|md)$", "", raw, flags=re.IGNORECASE).strip()
    return f"《{cleaned}》" if cleaned else f"产品 {product_id}"


def guarded(messages, response, *, turn_start: int | None = None, ignore_question: bool = False):
    if not isinstance(response, AIMessage):
        return response
    idx = last_real_user_index(messages)
    start = max(idx, turn_start) if (idx >= 0 and turn_start is not None) else idx
    turn = messages[start:] if start >= 0 else []
    question = "" if ignore_question else (messages[idx].text if idx >= 0 else "")
    refs = set(REF.findall(response.text))
    requested = {}
    evidence = {}
    product_labels: dict[int, str] = {}
    policies = []
    seen_refs = set()
    lookup_called = False
    failed = empty = False
    for msg in turn:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                if call["name"] == "query_product_clause":
                    requested[call["id"]] = call["args"].get("product_id")
                elif call["name"] in _LOOKUP_TOOLS:
                    lookup_called = True
        if not isinstance(msg, ToolMessage):
            continue
        if msg.name == "query_product_clause":
            failed |= msg.text == UNAVAILABLE
            empty |= msg.text == NO_MATCH
        try:
            data = json.loads(msg.text)
        except (TypeError, ValueError):
            continue
        if msg.name == "list_my_policies":
            rows = data.get("items", []) if isinstance(data, dict) else data
            if isinstance(rows, list):
                policies.extend(p for p in rows if isinstance(p, dict))
        if msg.name == "query_product_clause" and isinstance(data, dict):
            for key, row in data.items():
                # Reject duplicate ref keys within the same turn to avoid silent citation overwrites.
                if key in seen_refs:
                    failed = True
                seen_refs.add(key)
                if (isinstance(row, dict) and isinstance(row.get("content"), str)
                        and row["content"].strip() and row.get("product_id")
                        and row["product_id"] == requested.get(msg.tool_call_id)):
                    pid = row["product_id"]
                    evidence[key] = row
                    if isinstance(row.get("clause_name"), str) and row["clause_name"].strip():
                        product_labels.setdefault(pid, row["clause_name"].strip())

    if not (requested or refs or "[ref-" in response.text.lower() or SENSITIVE.search(question) or SENSITIVE.search(response.text)):
        return response
    if response.tool_calls:
        return response.model_copy(update={"content": ""})
    # Generic concept explanations do not need clause retrieval even while retrieval is degraded.
    if (
        not failed
        and not empty
        and not requested
        and not refs
        and "[ref-" not in response.text.lower()
        and not policies
        and not lookup_called
        and CONCEPT_QUESTION.search(question)
        and not PRODUCT_OR_POLICY_HINT.search(question)
    ):
        return response
    if (capabilities.retrieval is not False and not failed and not empty and refs
            and response.text.lower().count("[ref-") == len(REF.findall(response.text))
            and refs <= evidence.keys()):
        if medical_amounts_supported(response.text, evidence) is False:
            return response.model_copy(update={
                "content": "根据本轮引用的条款，无法核实回答中的医疗额度或免赔额。请核对条款原文，或指定一项保障重新查询。"
            })
        requested_products = {pid for pid in requested.values() if pid is not None}
        cited_products = {evidence[r]["product_id"] for r in refs}
        missing_products = sorted(requested_products - cited_products)
        if not missing_products:
            return response
        missing_label = "、".join(
            _format_product_label(pid, product_labels) for pid in missing_products
        )
        note = (
            f"\n\n（注：本轮另查询了{missing_label}的条款，"
            "当前回答尚未引用其对应条文，如需对比请确认具体问题。）"
        )
        return response.model_copy(update={"content": response.text + note})
    facts = [f"保单 {p['policy_number']}（{p.get('status', '')}）" for p in policies[:10]
             if p.get("policy_number")]
    if failed or capabilities.retrieval is False:
        reason = UNAVAILABLE
    elif empty:
        reason = NO_MATCH + "检索无结果不能认定为不承保。"
    else:
        reason = "缺少可核实的本轮条款依据，请明确具体产品及保障问题。"
    return response.model_copy(update={"content": "\n".join([*facts, reason])})


@wrap_model_call
async def enforce_evidence(request, handler):
    result = await handler(request.override(tools=filter_tools(request.tools)))
    state = getattr(request, "state", None) or {}
    retry = state.get("retry_state") if isinstance(state, dict) else None
    anchor = state.get("retry_anchor") if isinstance(state, dict) else None
    # 进入内部纠偏重试（如补调用 save_insurance_plan）后，仅校验本次尝试产生的新检索与回答，
    # 避免上一次尝试已截留在 reply_prefix 中的条款检索触发误拦截。
    in_retry = isinstance(retry, dict) and bool(retry.get("hint") or retry.get("reply_prefix"))
    turn_start = anchor if (in_retry and isinstance(anchor, int)) else None
    ignore_question = in_retry and bool(retry.get("reply_prefix"))
    result.result[:] = [
        guarded(
            request.messages,
            msg,
            turn_start=turn_start,
            ignore_question=ignore_question,
        )
        for msg in result.result
    ]
    return result
