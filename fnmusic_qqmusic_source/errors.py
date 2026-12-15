"""音乐源规范 v1 的错误码与异常。

宿主只按 ``error.code`` 决策；音乐源内部统一抛 :class:`SourceError`，
由 ASGI 层转成 ``{"ok": false, "error": {"code": ..., "message": ...}}``。
"""
from __future__ import annotations

ERROR_CODES = (
    "invalid_request",
    "unsupported",
    "not_found",
    "no_permission",
    "quality_unavailable",
    "rate_limited",
    "upstream_unavailable",
)

STATUS_BY_CODE = {
    "invalid_request": 400,
    "unsupported": 404,
    "not_found": 404,
    "no_permission": 403,
    "quality_unavailable": 409,
    "rate_limited": 429,
    "upstream_unavailable": 502,
}


class SourceError(Exception):
    """一次能力调用失败；code 必为规范错误码之一。"""

    def __init__(self, code: str, message: str = "", *,
                 retry_after: float | None = None) -> None:
        if code not in ERROR_CODES:
            code = "upstream_unavailable"
        super().__init__(f"[{code}] {message}" if message else code)
        self.code = code
        self.message = message
        self.retry_after = retry_after

    @property
    def status(self) -> int:
        return STATUS_BY_CODE.get(self.code, 502)

    def to_wire(self) -> dict:
        error: dict = {"code": self.code}
        if self.message:
            error["message"] = self.message
        if self.retry_after is not None:
            error["retry_after"] = self.retry_after
        return {"ok": False, "error": error}
