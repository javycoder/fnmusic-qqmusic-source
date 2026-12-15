"""QQ 音乐音乐源的 ASGI 入口（纯标准库，零 Web 框架依赖）。

路由（音乐源规范 v1，docs/MUSIC_SOURCE_SPEC.md）：
- GET  /source/v1/health      依赖就绪（可导入 qqmusic_api）后返回 {"ok": true}
- POST /source/v1/<capability>  search / track / stream / lyric / catalog / account
- 其余 404

启动器（container/run_source_plugin.py）会在外层代答 /source/v1/manifest 与
/healthz，并注入 HOST / PORT / FNMUSIC_SOURCE_DATA_DIR。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from .errors import SourceError
from .service import QQMusicService, translate_error

PREFIX = "/source/v1"
logger = logging.getLogger("fnmusic_qqmusic_source")

_SINGLE_OPS = ("search", "track", "stream", "lyric")
_MULTI_OPS = ("catalog", "account")


def _dependency_ready() -> bool:
    try:
        import qqmusic_api  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


class _Response(Exception):
    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        super().__init__(status)
        self.status = status
        self.payload = payload


def _ok(**data: Any) -> _Response:
    return _Response(200, {"ok": True, **data})


def _fail(code: str, message: str = "", *, status: int | None = None,
          retry_after: float | None = None) -> _Response:
    error = SourceError(code, message, retry_after=retry_after)
    return _Response(status if status is not None else error.status, error.to_wire())


def _service(state_dir: Any = None) -> QQMusicService:
    global _SERVICE
    if state_dir is not None:
        return QQMusicService(state_dir=state_dir)
    if _SERVICE is None:
        _SERVICE = QQMusicService()
    return _SERVICE


_SERVICE: QQMusicService | None = None


def reset_service() -> None:
    """测试用：清空进程级服务实例（下次请求重新读取环境变量）。"""
    global _SERVICE
    _SERVICE = None


async def _read_json(receive: Any) -> dict[str, Any]:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            break
    raw = b"".join(chunks)
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SourceError("invalid_request", "请求体不是 JSON") from exc
    if not isinstance(body, dict):
        raise SourceError("invalid_request", "请求体必须是 JSON 对象")
    return body


async def _dispatch(capability: str, body: dict[str, Any]) -> dict[str, Any]:
    service = _service()
    if capability == "search":
        query = str(body.get("query") or "").strip()
        if not query:
            raise SourceError("invalid_request", "query 不能为空")
        try:
            limit = int(body.get("limit") or 20)
        except (TypeError, ValueError):
            limit = 20
        try:
            offset = int(body.get("offset") or 0)
        except (TypeError, ValueError):
            offset = 0
        try:
            page = int(body.get("page") or 1)
        except (TypeError, ValueError):
            page = 1
        return {"ok": True, **await service.search(
            query=query, limit=limit, offset=offset, page=page,
            platforms=body.get("platforms"))}
    if capability == "track":
        track = body.get("track")
        if not isinstance(track, dict) or not str(track.get("id") or "").strip():
            raise SourceError("invalid_request", "track.id 不能为空")
        return {"ok": True, **await service.track(track)}
    if capability == "stream":
        track = body.get("track")
        if not isinstance(track, dict) or not str(track.get("id") or "").strip():
            raise SourceError("invalid_request", "track.id 不能为空")
        quality = str(body.get("quality") or "").strip()
        if not quality:
            raise SourceError("invalid_request", "quality 不能为空")
        purpose = str(body.get("purpose") or "playback")
        if purpose not in ("playback", "download"):
            raise SourceError("invalid_request", "purpose 必须是 playback 或 download")
        return {"ok": True, **await service.stream(track, quality, purpose)}
    if capability == "lyric":
        track = body.get("track")
        if not isinstance(track, dict) or not str(track.get("id") or "").strip():
            raise SourceError("invalid_request", "track.id 不能为空")
        return {"ok": True, **await service.lyric(track)}
    if capability == "catalog":
        op = str(body.get("op") or "").strip()
        if not op:
            raise SourceError("invalid_request", "缺少 op")
        return {"ok": True, **await service.catalog(op, body)}
    if capability == "account":
        op = str(body.get("op") or "").strip()
        if not op:
            raise SourceError("invalid_request", "缺少 op")
        return {"ok": True, **await service.account(op, body)}
    raise SourceError("unsupported", f"未知能力：{capability}")


async def _send_json(send: Any, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start", "status": status,
        "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("latin-1")),
            (b"cache-control", b"no-store"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """ASGI 3.0 应用：只处理 /source/v1/* 的 HTTP 请求。"""
    if scope.get("type") == "lifespan":
        # 支持 uvicorn 的 lifespan 协议（启动器直接用 uvicorn 跑本 app）
        while True:
            message = await receive()
            if message.get("type") == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message.get("type") == "lifespan.shutdown":
                try:
                    await _SERVICE.aclose() if _SERVICE is not None else None
                finally:
                    await send({"type": "lifespan.shutdown.complete"})
                return
        return  # pragma: no cover
    if scope.get("type") != "http":
        return
    method = str(scope.get("method") or "GET").upper()
    path = urlsplit(str(scope.get("path") or "")).path
    if method == "GET" and path in (f"{PREFIX}/health", "/healthz"):
        ready = _dependency_ready()
        await _send_json(send, 200 if ready else 503, {"ok": ready})
        return
    if method == "POST" and path.startswith(f"{PREFIX}/"):
        capability = path[len(PREFIX) + 1:]
        if capability not in _SINGLE_OPS and capability not in _MULTI_OPS:
            await _send_json(send, 404, SourceError("unsupported", "未知能力").to_wire())
            return
        try:
            body = await _read_json(receive)
            payload = await _dispatch(capability, body)
        except SourceError as exc:
            await _send_json(send, exc.status, exc.to_wire())
        except _Response as resp:  # pragma: no cover - 预留
            await _send_json(send, resp.status, resp.payload)
        except Exception as exc:  # noqa: BLE001 - 任何未预期异常不得击穿为 500 文本
            error = translate_error(exc)
            logger.warning("capability %s failed: %s", capability, type(exc).__name__)
            await _send_json(send, error.status, error.to_wire())
        else:
            await _send_json(send, 200, payload)
        return
    await _send_json(send, 404, SourceError("not_found", "未知路径").to_wire())


def main() -> None:
    """本地直跑入口：python -m fnmusic_qqmusic_source.app（监听 HOST/PORT）。"""
    import uvicorn

    host = str(os.environ.get("HOST") or "127.0.0.1")
    port = int(os.environ.get("PORT") or 8006)
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
