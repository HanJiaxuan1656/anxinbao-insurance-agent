"""分组多轮评测的离线检查。只核对可观察的协议和回执，保留原始标注。"""
from __future__ import annotations

import re
from collections import defaultdict


CITATION = re.compile(r"\[(ref-[^\]\r\n]*)\]")
RECEIPTS = {
    "plan_confirm": "保险方案保存成功，方案编号",
    "claim_confirm": "已为您提交理赔申请，案件号",
    "handoff_confirm": "已为您创建人工服务工单，工单编号",
}


def citation_issue(record: dict, case: dict) -> str | None:
    """所有正文角标必须唯一指向本轮非空来源。若题目指定产品或文件，逐项核对。"""
    markers = set(CITATION.findall(record.get("answer") or ""))
    if not markers:
        return "正文缺少 [ref-编号] 角标"
    if any(not re.fullmatch(r"ref-[0-9]+", key) for key in markers):
        return "正文含格式错误的引用角标"
    sources = {}
    for event in record.get("additional_info") or []:
        if not isinstance(event, dict):
            continue
        for key, value in event.items():
            if key in markers:
                if key in sources and sources[key] != value:
                    return f"{key} 对应多份不同来源"
                sources[key] = value
    for key in sorted(markers):
        source = sources.get(key)
        content = source.get("content") if isinstance(source, dict) else None
        if not isinstance(content, str) or not content.strip():
            return f"{key} 缺少本轮有效条款原文"
        for field in ("product_id", "clause_name"):
            if case.get(field) is not None and source.get(field) != case[field]:
                return f"{key} 的 {field} 与题目不符"
    expected_products = case.get("expect", {}).get("required_product_ids", [])
    if not isinstance(expected_products, list) or any(not isinstance(pid, int) for pid in expected_products):
        return "required_product_ids 必须是整数列表"
    sourced_products = {
        value.get("product_id") for value in sources.values() if isinstance(value, dict)
    }
    missing = sorted(set(expected_products) - sourced_products)
    if missing:
        return f"缺少产品 {', '.join(map(str, missing))} 的引用来源"
    return None


def has_citation(record: dict, case: dict | None = None) -> bool:
    return citation_issue(record, case or {}) is None


def interrupt_types(record: dict) -> list[str]:
    """历史卡片可能只标记了业务载荷。空对象不能推定为方案。"""
    kinds = []
    for card in record.get("interrupts") or []:
        kind = card.get("interrupt_type") if isinstance(card, dict) else None
        if isinstance(card, dict) and not kind:
            for field, name in (("ticket", "handoff_confirm"), ("claim", "claim_confirm"), ("plan", "plan_confirm")):
                if field in card:
                    kind = name
                    break
        kinds.append(kind if isinstance(kind, str) and kind else "unknown")
    return kinds


def valid_confirmation_card(record: dict) -> bool:
    """判断卡片是否具备可确认所需的业务类型、草稿编号与 approve 动作。"""
    kinds = interrupt_types(record)
    if record.get("error") or len(kinds) != 1 or kinds[0] not in RECEIPTS:
        return False
    card = record["interrupts"][0]
    actions = card.get("action", ["approve"])
    draft_id = card.get("draft_id")
    return (
        isinstance(draft_id, str) and bool(draft_id.strip())
        and isinstance(actions, list) and "approve" in actions
    )


def actionable_card(record: dict, expect: dict) -> bool:
    """仅自动确认题目明确要求的唯一业务卡片。"""
    if not valid_confirmation_card(record):
        return False
    kinds = interrupt_types(record)
    return (
        expect.get("interrupt_policy") != "clarify"
        and expect.get("interrupt_type") == kinds[0]
    )

# 仅拦截当前卡片明确错误的操作指令或结果声明，避免误判后续步骤和否定句。
ACTION_CONFLICTS = {
    "plan_confirm": (
        r"(?:请(?:您)?(?:在(?:方案)?卡片[上中里]?)?(?:点击)?|(?:^|[，。！])(?:点击)?)"
        r"(?:确认投保(?!人|信息|资料|条件|资格|意向)|确认支付|立即支付|提交投保)"
        r"|(?:确认卡片|方案卡片)(?:(?!(?:不要|请勿|勿|不应|无需|不需要|不能|无法|不可|不是|并非))[^。！？；\n]){0,32}"
        r"(?:点击|选择)?确认投保(?!人|信息|资料|条件|资格|意向)"
        r"|(?:^|[，。！])(?:您的|本次|已为您)?(?:投保已?成功|保单已生效|完成投保|完成支付|成功出单)",
        "方案卡只能保存方案，回答却指向投保、支付或出单",
    ),
    "claim_confirm": (r"(?:^|[，。！])(?:您的|本次|已为您)?(?:理赔成功|审核通过|赔款已到账)", "理赔申请尚待提交，回答却声称已审核或赔付"),
    "handoff_confirm": (r"(?:^|已为您)(?:已接入真人|接通人工客服|转接在线坐席)", "工单尚待提交，回答却声称已接通坐席"),
}


def turn_issues(record: dict, case: dict, citation_error: str | None) -> list[str]:
    expect = case["expect"]
    kinds = interrupt_types(record)
    answer = (record.get("answer") or "").strip()
    issues = []
    if record.get("error"):
        issues.append("请求报错或流式响应未完成")
    elif not answer and not kinds:
        issues.append("无正文且无确认卡")
    if citation_error:
        issues.append(citation_error)
    if expect.get("interrupt_policy") == "clarify":
        if kinds:
            issues.append("信息不足，应追问却触发了确认")
    elif expect.get("interrupt_type") and not actionable_card(record, expect):
        issues.append(f"未按要求触发唯一可确认的 {expect['interrupt_type']}")
    elif not expect.get("interrupt_type") and kinds:
        issues.append("出现题目未声明的业务确认卡")
    if len(kinds) > 1 or any(kind not in RECEIPTS for kind in kinds):
        issues.append("确认卡类型未知或同轮出现多张确认卡")
    for kind in sorted(set(kinds).intersection(ACTION_CONFLICTS)):
        pattern, reason = ACTION_CONFLICTS[kind]
        if re.search(pattern, re.sub(r"[\s*`]+", "", answer)):
            issues.append(reason)
    return issues


def receipt_issue(row: dict, decision: dict | None) -> str | None:
    """旧档案的确认 ID 借用了下一轮题号，按相邻顺序及会话配对。新档案还要核对来源及草稿。"""
    kinds = interrupt_types(row)
    if not valid_confirmation_card(row):
        return "没有可唯一确认的有效卡片"
    if not decision or decision.get("scored", True):
        return "缺少相邻的确认轮"
    if any(row.get(key) != decision.get(key) for key in ("session_group", "thread_id")):
        return "确认轮与来源会话不符"
    if "parent_id" in decision or "draft_id" in decision:
        if decision.get("parent_id") != row["id"] or decision.get("draft_id") != row["interrupts"][0].get("draft_id"):
            return "确认轮与来源题号或草稿不符"
    if decision.get("decision", "approve") != "approve" or decision.get("request_kind", "decision") != "decision":
        return "未提交同意操作"
    if decision.get("error") or decision.get("interrupts"):
        return "确认报错或仍待处理"
    prefix = RECEIPTS[kinds[0]]
    answer = (decision.get("answer") or "").strip()
    if not re.match(rf"^{prefix}[：:]\s*`?[a-zA-Z0-9][a-zA-Z0-9_-]*`?(?:\s|$)", answer):
        return "缺少对应业务的成功回执及编号"
    return None


def business_results(records: list[dict], benchmark: dict[str, dict]) -> tuple[list[dict], dict[str, str]]:
    """同一会话同一业务只算一次。额外卡片单独核回执，不增加任务分母。"""
    targets = defaultdict(list)
    required = set()
    completed = set()
    failures = {}
    for idx, row in enumerate(records):
        if not row.get("scored", True):
            continue
        expect = benchmark[row["id"]]["expect"]
        wanted = expect.get("interrupt_type")
        key = (row.get("session_group", "-"), wanted)
        if wanted:
            targets[key].append(row["id"])
            if expect.get("interrupt_policy") != "clarify":
                required.add(key)
        if not row.get("interrupts"):
            continue
        decision = records[idx + 1] if idx + 1 < len(records) else None
        failure = receipt_issue(row, decision)
        if failure:
            failures[row["id"]] = failure
        elif expect.get("interrupt_policy") != "clarify" and interrupt_types(row) == [wanted]:
            completed.add(key)
    return [
        {"session_group": key[0], "interrupt_type": key[1], "ids": ids,
         "completed": key in completed, "clarification_only": key not in required}
        for key, ids in targets.items()
    ], failures
