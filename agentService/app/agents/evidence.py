"""Per-turn evidence checks shared by the advisor and claim workflow."""
import json
import re

from langchain_core.messages import AIMessage, ToolMessage
from langchain.agents.middleware import wrap_model_call

from app.agents.workflows.common import last_real_user_index
from app.core.capabilities import capabilities

UNAVAILABLE = "条款检索暂不可用，暂时无法核实保障范围，请稍后重试。"
NO_MATCH = "没有查询到相关保险条款。"
SENSITIVE = re.compile(r"条款|免责|除外责任|等待期|免赔|保障范围|报销|赔付条件|能赔|赔不赔|保不保|赔偿范围|理赔材料|赔付比例|保障责任|不予赔|可赔|不赔|能否赔|赔付范围|赔付标准|是否承保|不承保|属于保障|承保范围|可以赔|可以理赔|不保|能不能赔|拒赔条件|保障哪些|涵盖|可获赔")
REF = re.compile(r"\[(ref-\d+)\]")


def filter_tools(tools):
    return [t for t in tools if capabilities.retrieval is not False
            or getattr(t, "name", None) != "query_product_clause"]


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
    policies = []
    seen_refs = set()
    failed = empty = False
    for msg in turn:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                if call["name"] == "query_product_clause":
                    requested[call["id"]] = call["args"].get("product_id")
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
                if key in seen_refs:
                    failed = True
                seen_refs.add(key)
                if (isinstance(row, dict) and row.get("content") and row.get("product_id")
                        and row["product_id"] == requested.get(msg.tool_call_id)):
                    evidence[key] = row["product_id"]

    if not (requested or refs or "[ref-" in response.text.lower() or SENSITIVE.search(question) or SENSITIVE.search(response.text)):
        return response
    if response.tool_calls:
        return response.model_copy(update={"content": ""})
    if (capabilities.retrieval is not False and not failed and not empty and refs
            and response.text.lower().count("[ref-") == len(REF.findall(response.text))
            and refs <= evidence.keys() and set(requested.values()) == {evidence[r] for r in refs}):
        return response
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
