"""与模型流式输出、检查点历史渲染共用的纯文本前置过渡语过滤器。"""

from typing import Any


class ToolPreambleFilter:
    """拦截单次模型调用在 tool_call 前吐出的过渡语，避免污染流式正文。

    同一次调用（同一 message.id）开头命中纯 ASCII（如 "I'll check..."）或常见中文
    工具查询过渡语（如 "我先查询一下..."）且未超出长度上限时暂存；一旦后续出现
    tool_call_chunks，立即丢弃该过渡语。其余正常文本立即放行，不影响首字流式体验；
    若某次调用已向前端输出正文后又转入 tool_call，则标记段落分隔以防后续回答粘连。
    """

    _MAX_ASCII_BUFFER_CHARS = 160
    _MAX_ZH_PREAMBLE_CHARS = 60
    _ZH_PREAMBLE_STARTERS = (
        "我先查", "我先核", "我先检", "我先看",
        "我先帮您查", "我先帮你查", "我先为您查", "我先为你查",
        "我先帮您核", "我先帮你核", "我先为您核", "我先为你核",
        "我来查", "我来核", "我来检", "我来看",
        "我来帮您查", "我来帮你查", "我来为您查", "我来为你查",
        "我查一下", "我查询", "我核实", "我核对", "我检索",
        "我帮您查", "我帮你查", "我为您查", "我为你查",
        "让我先查", "让我查", "先帮您查", "先帮你查", "先为您查", "先为你查",
        "好的，我先查", "好的,我先查", "好的我先查",
        "好的，我来查", "好的,我来查", "好的我来查",
        "好的，我帮您查", "好的，我帮你查", "好的，我为您查", "好的，我为你查",
        "请稍等", "请稍候",
        "正在为您查", "正在为你查", "正在查询", "正在核实", "正在检索",
    )

    def __init__(self) -> None:
        self._buffers: dict[str, str] = {}
        self._flushed_runs: set[str] = set()
        self._suppressed_runs: set[str] = set()
        self._flushed_anon = False
        self._pending_paragraph_break = False
        self._ended_with_newline = True

    @staticmethod
    def _run_key(message: Any) -> str | None:
        run_id = getattr(message, "id", None)
        return run_id.strip() if isinstance(run_id, str) and run_id.strip() else None

    @staticmethod
    def _is_ascii_only(text: str) -> bool:
        return all(ord(ch) < 128 for ch in text)

    @classmethod
    def _matches_zh_preamble(cls, text: str) -> bool:
        stripped = text.lstrip()
        if not stripped or len(stripped) > cls._MAX_ZH_PREAMBLE_CHARS:
            return False
        return any(
            starter.startswith(stripped) or stripped.startswith(starter)
            for starter in cls._ZH_PREAMBLE_STARTERS
        )

    @classmethod
    def _should_hold(cls, combined: str) -> bool:
        if cls._is_ascii_only(combined):
            return len(combined) <= cls._MAX_ASCII_BUFFER_CHARS
        return cls._matches_zh_preamble(combined)

    @classmethod
    def is_suppressed_tool_text(cls, text: str) -> bool:
        """判断整段工具前置文本是否会被流式前置过滤器拦截丢弃，确保检查点与流式输出一致。"""
        stripped = (text or "").strip()
        if not stripped:
            return True
        return cls._should_hold(text)

    @staticmethod
    def _is_finished(message: Any) -> bool:
        if getattr(message, "chunk_position", None) == "last":
            return True
        metadata = getattr(message, "response_metadata", None) or {}
        return bool(metadata.get("finish_reason") or metadata.get("done_reason"))

    def _emit_text(self, text: str) -> str:
        if not text:
            return ""
        if self._pending_paragraph_break:
            self._pending_paragraph_break = False
            if not self._ended_with_newline and not text.startswith("\n"):
                text = "\n\n" + text
        self._ended_with_newline = text.endswith("\n")
        return text

    def _mark_flushed(self, run_id: str | None) -> None:
        if run_id is not None:
            self._flushed_runs.add(run_id)
        else:
            self._flushed_anon = True

    def feed(self, message: Any) -> str:
        run_id = self._run_key(message)
        has_tool_call = bool(
            getattr(message, "tool_call_chunks", None)
            or getattr(message, "tool_calls", None)
        )
        if has_tool_call:
            if run_id is not None:
                self._buffers.pop(run_id, None)
                if run_id in self._flushed_runs and not self._ended_with_newline:
                    self._pending_paragraph_break = True
                self._flushed_runs.discard(run_id)
                self._suppressed_runs.add(run_id)
            else:
                self._buffers.pop("__anon__", None)
                if self._flushed_anon and not self._ended_with_newline:
                    self._pending_paragraph_break = True
                self._flushed_anon = False
            return ""

        if run_id is not None and run_id in self._suppressed_runs:
            return ""

        text = getattr(message, "text", "")
        if run_id is not None and run_id in self._flushed_runs:
            return self._emit_text(text)

        key = run_id or "__anon__"
        if not text:
            if key in self._buffers and self._is_finished(message):
                flushed = self._buffers.pop(key)
                self._mark_flushed(run_id)
                return self._emit_text(flushed)
            return ""

        combined = self._buffers.get(key, "") + text
        if self._is_finished(message) or not self._should_hold(combined):
            self._buffers.pop(key, None)
            self._mark_flushed(run_id)
            return self._emit_text(combined)

        self._buffers[key] = combined
        return ""

    def drain(self) -> list[str]:
        remaining = [
            self._emit_text(item) for item in self._buffers.values() if item
        ]
        self._buffers.clear()
        return [item for item in remaining if item]
