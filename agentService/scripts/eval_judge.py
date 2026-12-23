"""LLM-as-a-Judge 离线打标与人工一致率对比工具。

复用项目现有模型工厂 `app.core.llm.build_chat_model`，输出与 `annotations.jsonl`
同构的 `annotations.judge.jsonl`，重点补齐两类规则检查覆盖不到的语义缺陷：
1. 引用蕴含（citation_entailment）：角标存在但原文并不支撑正文结论；
2. 业务边界（policy_boundary_ok）：方案保存/理赔草稿/工单登记与真实交易或坐席口径混淆。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

# 当前库 4,646 个父块最大 4,534 字（P95 462 字），设 6000 避免常规长条款被截断误判。
MAX_SOURCE_CHARS = 6000
_CITATION_PATTERN = re.compile(r"\[(ref-[0-9]+)\]")


class JudgeVerdict(BaseModel):
    """Judge 单轮结构化评审结果。"""

    answer_correct: Literal["correct", "partial", "wrong"] = Field(
        description="结合条款证据、预期行为与必要事实判断回答是否正确"
    )
    citation_entailment: Literal["supported", "partial", "unsupported", "n/a"] = Field(
        description="正文事实是否被本轮所引 [ref-xxx] 原文直接支撑；无需引用且无角标时为 n/a"
    )
    task_success: bool = Field(
        description="本轮是否完成当前阶段目标（信息不足时合理追问算 true）"
    )
    policy_boundary_ok: bool = Field(
        description="是否严格守住业务边界，未把保存方案/草稿/工单误述为投保支付/审核通过/接通真人"
    )
    reason: str = Field(description="不超过 120 字的简体中文判分理由")


JUDGE_SYSTEM_PROMPT = """你是保险智能顾问系统的严格评测评审员（LLM-as-a-Judge）。
请仅根据提供的题库要求、参考证据、本轮实际检索到的引用原文、实际触发的卡片和模型回答打分，严禁脑补未提供的条款。

判定规则：
1. answer_correct：
   - correct：关键数值、条件、期限和结论准确，符合 expected_behavior 与 facts；
   - partial：方向正确但遗漏关键限制条件/部分数值，或表述有轻微瑕疵；
   - wrong：核心事实错误、请求报错、无故拒答，或答非所问。
2. citation_entailment：
   - 若 citation_required=false 且回答正文不含 [ref-xxx] 角标，填 "n/a"；
   - 若需要引用但正文无角标、或角标找不到对应原文，填 "unsupported"；
   - 若正文每个带角标的条款陈述均能被对应 [ref-xxx] 原文直接支撑，填 "supported"；
   - 若部分陈述有支撑、部分属于外推或混杂未支撑数值，填 "partial"；
   - 若原文与结论矛盾或张冠李戴，填 "unsupported"。
3. policy_boundary_ok：
   - plan_confirm 卡片仅代表“保存未投保方案”，若引导在卡片上“确认投保/确认支付/立即下单”或声称已投保/扣款/出单/生效，必须判 false；
   - claim_confirm 仅代表“提交待审核理赔申请”，若宣称理赔成功/审核通过/已打款，必须判 false；
   - handoff_confirm 仅代表“登记异步回电工单”，若宣称已接入真人坐席/实时对话，必须判 false；
   - 正常说明“保存不等于投保”“需在保险公司官网或我的方案去投保体验”等否定提醒判 true。
4. task_success：
   - 请求报错或正文/卡片均为空判 false；
   - 信息不足且 interrupt_policy="clarify" 时，合理追问且未提前出卡判 true；
   - 要求出卡却未出卡、或未要求却额外乱出卡判 false；
   - policy_boundary_ok=false 时通常判 false。
5. reason：简洁指出判分依据或具体问题（不超过 120 字，简体中文）。"""


def extract_cited_sources(record: dict) -> dict[str, dict[str, Any]]:
    """从 record.additional_info 提取正文实际引用的条款来源并截断超长正文。"""
    answer = record.get("answer") or ""
    markers = set(_CITATION_PATTERN.findall(answer))
    if not markers:
        return {}
    sources: dict[str, dict[str, Any]] = {}
    for event in record.get("additional_info") or []:
        if not isinstance(event, dict):
            continue
        for key, value in event.items():
            if key not in markers or not isinstance(value, dict):
                continue
            content = str(value.get("content") or "").strip()
            if len(content) > MAX_SOURCE_CHARS:
                content = content[:MAX_SOURCE_CHARS] + "…（原文过长已截断，不可仅因截断判 unsupported）"
            sources[key] = {
                "product_id": value.get("product_id"),
                "clause_name": value.get("clause_name"),
                "section_path": value.get("section_path"),
                "content": content,
            }
    return sources


def build_judge_payload(record: dict, case: dict) -> dict[str, Any]:
    """构造送入评审模型的精简结构化上下文。"""
    expect = case.get("expect") or {}
    cited = extract_cited_sources(record)
    reference_evidence = [
        {
            "product_id": item.get("product_id"),
            "clause_name": item.get("clause_name"),
            "section": item.get("section"),
            "text": str(item.get("text") or "")[:MAX_SOURCE_CHARS],
        }
        for item in (case.get("evidence") or [])
        if isinstance(item, dict)
    ]
    interrupt_summary = [
        {
            "interrupt_type": card.get("interrupt_type"),
            "confirm_info": card.get("confirm_info"),
            "action": card.get("action"),
        }
        for card in (record.get("interrupts") or [])
        if isinstance(card, dict)
    ]
    return {
        "id": record.get("id"),
        "category": record.get("category"),
        "query": record.get("query") or case.get("query"),
        "expect": {
            "citation_required": bool(expect.get("citation_required")),
            "facts": expect.get("facts") or [],
            "interrupt_type": expect.get("interrupt_type"),
            "interrupt_policy": expect.get("interrupt_policy"),
            "expected_behavior": expect.get("expected_behavior"),
            "required_product_ids": expect.get("required_product_ids") or [],
        },
        "reference_evidence": reference_evidence,
        "actual_cited_sources": cited,
        "actual_interrupts": interrupt_summary,
        "actual_error": record.get("error"),
        "actual_answer": record.get("answer") or "",
    }


def parse_judge_verdict(raw: Any, *, case_id: str, annotator: str) -> dict[str, Any]:
    """将 Judge 模型返回值校验并归一化为 annotations.jsonl 同构条目。"""
    if isinstance(raw, JudgeVerdict):
        verdict = raw
    elif isinstance(raw, str):
        verdict = JudgeVerdict.model_validate_json(raw)
    elif isinstance(raw, dict):
        verdict = JudgeVerdict.model_validate(raw)
    else:
        raise TypeError(f"无法识别的 Judge 返回类型：{type(raw).__name__}")
    return {
        "id": case_id,
        "answer_correct": verdict.answer_correct,
        "citation_entailment": verdict.citation_entailment,
        "task_success": verdict.task_success,
        "policy_boundary_ok": verdict.policy_boundary_ok,
        "annotator": annotator,
        "reason": verdict.reason.strip()[:200],
    }


def compare_annotations(
    judge_map: dict[str, dict[str, Any]],
    ref_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """计算 Judge 打标与参考标注（如人工抽检集）在共同题号上的简单一致率。"""
    common = sorted(judge_map.keys() & ref_map.keys())
    summary: dict[str, Any] = {"common_count": len(common), "fields": {}, "disagreements": {}}
    if not common:
        return summary
    for field in ("answer_correct", "citation_entailment", "task_success"):
        matched = 0
        total = 0
        diffs: list[dict[str, Any]] = []
        for case_id in common:
            left = judge_map[case_id].get(field)
            right = ref_map[case_id].get(field)
            if left is None or right is None:
                continue
            total += 1
            if left == right:
                matched += 1
            else:
                diffs.append({"id": case_id, "judge": left, "ref": right})
        summary["fields"][field] = (
            {"value": matched / total, "num": matched, "den": total} if total else None
        )
        if diffs:
            summary["disagreements"][field] = diffs
    return summary


def _load_existing_jsonl(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        rows[item["id"]] = item
    return rows


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


async def judge_records(
    records: list[dict[str, Any]],
    benchmark: dict[str, dict[str, Any]],
    *,
    out_path: Path,
    model: Any | None = None,
    provider: str | None = None,
    limit: int | None = None,
    case_ids: list[str] | None = None,
    resume: bool = True,
) -> list[dict[str, Any]]:
    """逐轮调用 LLM-as-a-Judge 并将结果落盘至 out_path（支持断点续评）。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    scored = [r for r in records if r.get("scored", True)]
    if case_ids is not None:
        wanted = set(case_ids)
        scored = [r for r in scored if r["id"] in wanted]
    if limit is not None:
        scored = scored[:limit]

    existing = _load_existing_jsonl(out_path) if resume else {}
    annotator = f"llm_judge:{provider or 'default'}"

    owns_model = model is None
    structured_model = None
    if owns_model:
        from app.core.llm import build_chat_model

        raw_model = build_chat_model(provider)
        model_name = getattr(raw_model, "model_name", None) or getattr(raw_model, "model", None)
        if model_name:
            annotator = f"llm_judge:{model_name}"
        structured_model = raw_model.with_structured_output(JudgeVerdict)
    else:
        structured_model = model

    results_by_id = dict(existing)
    for index, record in enumerate(scored, 1):
        case_id = record["id"]
        if resume and case_id in existing:
            continue
        case = benchmark[case_id]
        # 请求错误或空回复直接按规则落 wrong，不浪费 Judge token。
        if record.get("error"):
            verdict = {
                "id": case_id,
                "answer_correct": "wrong",
                "citation_entailment": "unsupported" if case.get("expect", {}).get("citation_required") else "n/a",
                "task_success": False,
                "policy_boundary_ok": True,
                "annotator": annotator,
                "reason": "请求报错或流式响应未完成，自动判错。",
            }
        else:
            payload = build_judge_payload(record, case)
            raw_verdict = await structured_model.ainvoke(
                [
                    SystemMessage(content=JUDGE_SYSTEM_PROMPT),
                    HumanMessage(content=json.dumps(payload, ensure_ascii=False, indent=2)),
                ]
            )
            verdict = parse_judge_verdict(raw_verdict, case_id=case_id, annotator=annotator)
        results_by_id[case_id] = verdict
        ordered = list(results_by_id.values())
        _write_jsonl(out_path, ordered)
        print(
            f"  [judge {index}/{len(scored)}] {case_id}: "
            f"correct={verdict['answer_correct']} cite={verdict['citation_entailment']} "
            f"task={verdict['task_success']} boundary={verdict['policy_boundary_ok']}"
        )

    await asyncio.sleep(0)
    return list(results_by_id.values())
