"""人机协同中断规格注册表：将中断载荷校验与决策历史文本从 ChatService 中解耦。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.core.exceptions import ApplicationError
from app.modules.claim.schemas import (
    format_claim_validation_error,
    merge_claim_payload,
)
from app.modules.human_ticket.schemas import (
    format_handoff_validation_error,
    merge_handoff_payload,
)


class InvalidHandoffPayloadError(ApplicationError):
    status_code = 422
    code = "INVALID_HANDOFF_PAYLOAD"
    message = "人工工单信息校验失败"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class InvalidClaimPayloadError(ApplicationError):
    status_code = 422
    code = "INVALID_CLAIM_PAYLOAD"
    message = "理赔申请信息校验失败"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


@dataclass(frozen=True)
class InterruptSpec:
    """描述一种人机确认中断的识别键、表单校验逻辑与决策文本渲染方式。"""

    interrupt_type: str
    payload_key: str | None = None
    validate_payload: Callable[[dict[str, Any] | None, dict[str, Any] | None], None] | None = None
    format_decision: Callable[[dict[str, Any]], str] = lambda _d: "确认操作"
    should_defer: Callable[[dict[str, Any] | None], bool] | None = None


def _validate_handoff_override(
    base_payload: dict[str, Any] | None,
    override: dict[str, Any] | None,
) -> None:
    try:
        merge_handoff_payload(base_payload, override)
    except ValidationError as error:
        raise InvalidHandoffPayloadError(
            format_handoff_validation_error(error)
        ) from error


def _validate_claim_override(
    base_payload: dict[str, Any] | None,
    override: dict[str, Any] | None,
) -> None:
    try:
        merge_claim_payload(base_payload, override)
    except ValidationError as error:
        raise InvalidClaimPayloadError(
            format_claim_validation_error(error)
        ) from error


def _format_handoff_decision(decision: dict[str, Any]) -> str:
    action = decision.get("action")
    if action == "approve":
        return "确认提交人工服务工单"
    if action == "discard":
        return "暂不提交，取消本次转人工申请"
    reason = decision.get("reject_reason")
    return (
        f"继续调整人工服务申请，补充说明：{reason}"
        if reason
        else "继续调整人工服务申请"
    )


def _format_claim_decision(decision: dict[str, Any]) -> str:
    action = decision.get("action")
    if action == "approve":
        return "确认提交理赔申请"
    if action == "discard":
        return "暂不提交，取消本次理赔申请"
    return "重新调整理赔申请信息"


def _format_plan_decision(decision: dict[str, Any]) -> str:
    action = decision.get("action")
    operation = decision.get("operation")
    if operation in ("update", "delete"):
        verb = "删除" if operation == "delete" else "修改"
        return ("确认" if action == "approve" else "取消") + verb + "保险方案"
    if action == "approve":
        return "确认保存保险方案"
    if action == "discard":
        return "暂不生成方案，取消本次方案草稿"
    reason = decision.get("reject_reason")
    return f"取消保存保险方案，原因：{reason}" if reason else "取消保存保险方案"


INTERRUPT_SPECS: dict[str, InterruptSpec] = {
    "plan_confirm": InterruptSpec(
        interrupt_type="plan_confirm",
        format_decision=_format_plan_decision,
        should_defer=lambda d: isinstance(d, dict) and d.get("action") == "reject",
    ),
    "handoff_confirm": InterruptSpec(
        interrupt_type="handoff_confirm",
        payload_key="ticket",
        validate_payload=_validate_handoff_override,
        format_decision=_format_handoff_decision,
    ),
    "claim_confirm": InterruptSpec(
        interrupt_type="claim_confirm",
        payload_key="claim",
        validate_payload=_validate_claim_override,
        format_decision=_format_claim_decision,
    ),
}


def extract_interrupt_type(interrupt_value: Any) -> str:
    """识别当前中断的业务类型，兼容未显式携带 interrupt_type 的旧方案中断。"""
    if isinstance(interrupt_value, dict):
        explicit = interrupt_value.get("interrupt_type")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        for interrupt_type, spec in INTERRUPT_SPECS.items():
            if spec.payload_key and spec.payload_key in interrupt_value:
                return interrupt_type
    return "plan_confirm"


def format_decision_message(interrupt_type: str, decision: dict[str, Any]) -> str:
    """按中断规格生成写入对话历史的决策文本。"""
    spec = INTERRUPT_SPECS.get(interrupt_type) or INTERRUPT_SPECS["plan_confirm"]
    return spec.format_decision(decision)


def validate_interrupt_decision(
    interrupts: tuple[Any, ...],
    decision: dict[str, Any],
) -> None:
    """恢复中断审批前，依据注册规格执行业务表单校验。"""
    if not interrupts or decision.get("action") != "approve":
        return
    interrupt_value = getattr(interrupts[0], "value", None)
    interrupt_type = extract_interrupt_type(interrupt_value)
    spec = INTERRUPT_SPECS.get(interrupt_type)
    if spec is None or spec.validate_payload is None:
        return
    base_payload = (
        interrupt_value.get(spec.payload_key)
        if isinstance(interrupt_value, dict) and spec.payload_key
        else None
    )
    override = decision.get("payload")
    spec.validate_payload(
        base_payload if isinstance(base_payload, dict) else None,
        override if isinstance(override, dict) else None,
    )


def should_defer_interrupt_stream(
    interrupt_type: str,
    decision: dict[str, Any] | None,
) -> bool:
    """判断恢复中断后是否需要先等父图节点核验结束再放行流式输出。"""
    spec = INTERRUPT_SPECS.get(interrupt_type)
    if spec is None or spec.should_defer is None:
        return False
    return spec.should_defer(decision)
