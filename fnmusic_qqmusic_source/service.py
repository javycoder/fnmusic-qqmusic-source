"""QQ 音乐业务实现：把音乐源规范 v1 的能力接到 qqmusic-api-python 上。

职责边界（docs/MUSIC_SOURCE_SPEC.md）：只对接上游、归一化结果、如实申报
storable；不实现落盘、缓存、降档、安装卸载等宿主逻辑。所有播放权限以 QQ
接口逐条返回的 ``result == 0`` 且 ``purl`` 非空为准，不绕过任何权限校验。

只使用明文档位（mapping.PLAINTEXT_TIER_FILES 中的 SongFileType），从不请求
EncryptedSongFileType，也不使用返回的 ekey。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

from . import mapping
from .errors import SourceError

logger = logging.getLogger("fnmusic_qqmusic_source")

# 二维码会话在内存中的最长保留时间（秒）；重启后丢失，重新生成即可
QR_SESSION_TTL_S = 600.0
QR_POLL_TIMEOUT_S = 8.0
CDN_DISPATCH_TTL_S = 12 * 3600.0
TOP_CATEGORY_TTL_S = 600.0
PROFILE_TTL_S = 300.0
DEFAULT_CDN_BASE = "https://isure.stream.qqmusic.qq.com/"
MEDIA_HEADERS = {
    "Referer": "https://y.qq.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
    ),
}


def default_state_dir() -> Path:
    """状态目录：优先 FNMUSIC_SOURCE_DATA_DIR（启动器注入，0700）。"""
    env = str(os.environ.get("FNMUSIC_SOURCE_DATA_DIR") or "").strip()
    if env:
        return Path(env)
    return Path.cwd() / ".state"


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    """原子写入 0600 文件（凭据只允许运行用户读取）。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def translate_error(exc: BaseException) -> SourceError:
    """把 qqmusic-api-python 的异常归一为规范错误码（不把上游文案透给客户端）。"""
    if isinstance(exc, SourceError):
        return exc
    name = type(exc).__name__
    if name in ("CredentialInvalidError", "CredentialExpiredError",
                "LoginAuthExpiredError", "LoginAccountRestrictedError"):
        return SourceError("no_permission", "登录状态无效或已过期，请重新扫码登录")
    if name in ("RatelimitedError", "LoginRateLimitError"):
        return SourceError("rate_limited", "上游限流，请稍后再试", retry_after=30)
    if name in ("NetworkError", "TimeoutNetworkError", "HTTPError", "GlobalApiError",
                "ApiDataError", "CredentialRefreshError"):
        return SourceError("upstream_unavailable", f"上游请求失败（{name}）")
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        if code == 104003 or code in (1000, 104400, 104401):
            return SourceError("no_permission", "当前账号无该曲目/档位权益")
        if code == 104604:
            return SourceError("rate_limited", "上游限流，请稍后再试", retry_after=30)
        return SourceError("upstream_unavailable", f"上游返回错误（code={code}）")
    return SourceError("upstream_unavailable", f"未预期错误（{name}）")


class QQMusicService:
    """一个插件进程对应一个实例：持有上游 Client、登录态与内存缓存。"""

    def __init__(self, *, state_dir: str | Path | None = None,
                 client_factory: Callable[[Any, str], Any] | None = None) -> None:
        self.state_dir = Path(state_dir) if state_dir else default_state_dir()
        self._client_factory = client_factory or self._default_client_factory
        self._client: Any = None
        self._client_lock = asyncio.Lock()
        self._credential: Any = None
        self._credential_loaded = False
        self._credential_lock = asyncio.Lock()
        self._qr_sessions: dict[str, dict[str, Any]] = {}
        self._cdn_base = ""
        self._cdn_expires = 0.0
        self._top_boards_cache: list[Any] = []
        self._top_boards_expires = 0.0
        self._profile_cache: tuple[float, str, str] = (0.0, "", "")
        self._refresh_attempted_at = 0.0

    # ------------------------------------------------------------ 基础设施 ----
    @staticmethod
    def _default_client_factory(credential: Any, device_path: str) -> Any:
        from qqmusic_api import Client  # 依赖缺失时由启动器报导入失败
        from qqmusic_api.core.transport import NiquestsTransport

        # 上游请求不走环境里的 HTTP(S)_PROXY，也不走桌面系统的代理设置（残留代理常把
        # api.qq.com 拦掉）。上游底层的会话默认会读取这两类代理。这里经公开参数
        # transport 传入传输层，三个代理键显式给空值：空值优先于读到的代理，等于禁用。
        # 库内部各条通道（设备会话、取链、歌词等）共用这一个传输层实例，一并生效。
        transport = NiquestsTransport(proxies={"http": None, "https": None, "all": None})
        return Client(credential=credential, device_path=device_path, transport=transport)

    def _credential_path(self) -> Path:
        return self.state_dir / "credential.json"

    def _device_path(self) -> Path:
        return self.state_dir / "device.json"

    def ensure_state_dir(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    async def _get_client(self) -> Any:
        async with self._client_lock:
            if self._client is None:
                cred = await self._active_credential()
                self.ensure_state_dir()
                self._client = self._client_factory(cred, str(self._device_path()))
            return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响退出
                pass

    def _load_credential_sync(self) -> Any:
        from qqmusic_api import Credential

        path = self._credential_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cred = Credential.model_validate(raw)
        except FileNotFoundError:
            return Credential()
        except Exception:  # noqa: BLE001 - 损坏的凭据文件按未登录处理
            logger.warning("credential file unreadable, treated as logged out")
            return Credential()
        return cred if cred.is_valid() else Credential()

    def _save_credential_sync(self, cred: Any) -> None:
        self.ensure_state_dir()
        _write_private_json(self._credential_path(), cred.model_dump())

    @staticmethod
    def _credential_expired(cred: Any) -> bool:
        created = int(getattr(cred, "musickey_create_time", 0) or 0)
        ttl = int(getattr(cred, "key_expires_in", 0) or 0)
        if created <= 0 or ttl <= 0:
            return False
        return time.time() >= created + ttl

    async def _active_credential(self) -> Any:
        """当前生效凭据：已保存且有效；过期时尝试刷新一次，失败按未登录处理。"""
        from qqmusic_api import Credential

        async with self._credential_lock:
            if not self._credential_loaded:
                self._credential = self._load_credential_sync()
                self._credential_loaded = True
            cred = self._credential
            if not cred.is_valid():
                self._credential = Credential()
                return self._credential
            if not self._credential_expired(cred):
                return cred
            now = time.monotonic()
            if now - self._refresh_attempted_at < 60.0:
                return cred
            self._refresh_attempted_at = now
            try:
                client = self._client
                if client is None:
                    self.ensure_state_dir()
                    client = self._client_factory(cred, str(self._device_path()))
                    self._client = client
                refreshed = await client.login.refresh_credential(cred)
                if refreshed is not None and refreshed.is_valid():
                    self._credential = refreshed
                    client.credential = refreshed
                    self._save_credential_sync(refreshed)
                    return refreshed
            except Exception as exc:  # noqa: BLE001 - 刷新失败不影响免费内容
                logger.info("credential refresh failed: %s", type(exc).__name__)
            # 过期且刷新失败：按未登录使用匿名凭证（免费曲目仍可播放）
            self._credential = Credential()
            if self._client is not None:
                self._client.credential = self._credential
            return self._credential

    def _require_credential(self, cred: Any) -> Any:
        # 管理页没有 QQ 音乐的登录面板：登录入口是仓库里的 tools/qq_login.py
        if cred is None or not cred.is_valid():
            raise SourceError("no_permission", "未登录 QQ 音乐账号，请先用 tools/qq_login.py 扫码登录")
        return cred

    # ------------------------------------------------------------ 搜索/详情 ----
    async def search(self, *, query: str, limit: int = 20, offset: int = 0,
                     page: int = 1, platforms: Any = None) -> dict[str, Any]:
        from qqmusic_api.modules.search import SearchType

        keyword = str(query or "").strip()
        if not keyword:
            raise SourceError("invalid_request", "query 不能为空")
        limit = max(1, min(int(limit or 20), 100))
        offset = max(0, int(offset or 0))
        page = max(1, int(page or 1))
        rem = 0
        if page <= 1 and offset > 0:
            page = offset // limit + 1
            rem = offset % limit
        client = await self._get_client()
        try:
            res = await client.search.search_by_type(
                keyword, SearchType.SONG, num=limit + rem, page=page)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        songs = list(getattr(res, "song", None) or [])
        if rem:
            songs = songs[rem:rem + limit]
        items = [mapping.song_search_item(song) for song in songs]
        items = [item for item in items if item.get("id") and item.get("title")]
        nextpage = getattr(res, "nextpage", -1)
        total = getattr(res, "total_num", 0)
        return {
            "items": items,
            "has_more": nextpage != -1,
            "total": int(total or 0) if isinstance(total, (int, float)) else None,
        }

    async def track(self, track: Any) -> dict[str, Any]:
        if not isinstance(track, dict):
            raise SourceError("invalid_request", "track 必须是对象")
        raw_id = str(track.get("id") or "").strip()
        mid, _media_mid, _song_type = mapping.track_to_song_ref(track)
        lookup: Any = mid
        if not lookup:
            if raw_id.isdecimal():
                lookup = int(raw_id)
            elif raw_id:
                lookup = raw_id
            else:
                raise SourceError("invalid_request", "track.id 不能为空")
        client = await self._get_client()
        try:
            detail = await client.song.get_detail(lookup)
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "曲目不存在") from exc
            raise translate_error(exc) from exc
        song = getattr(detail, "track", None)
        if song is None or not (mapping._song_mid(song) or mapping._int(getattr(song, "id", 0))):
            raise SourceError("not_found", "曲目不存在")
        result = mapping.song_to_track(song)
        if raw_id and result["id"] != raw_id:
            # 宿主传回的 id 可能是 songmid（数字 id 缺失时的回退）：保持一致
            result["id"] = raw_id
            if not result["meta"].get("mid"):
                result["meta"]["mid"] = raw_id
        return {"track": result}

    # ------------------------------------------------------------ 取流 ----
    async def _cdn_base_url(self, client: Any) -> str:
        now = time.monotonic()
        if self._cdn_base and now < self._cdn_expires:
            return self._cdn_base
        base = DEFAULT_CDN_BASE
        ttl = 3600.0
        try:
            dispatch = await client.song.get_cdn_dispatch()
            sips = [str(sip) for sip in (getattr(dispatch, "sip", None) or []) if sip]
            if sips:
                chosen = next((sip for sip in sips if sip.startswith("https://")), sips[0])
                if chosen.startswith("http://"):
                    chosen = "https://" + chosen[len("http://"):]
                base = chosen.rstrip("/") + "/"
            expiration = getattr(dispatch, "expiration", 0)
            if isinstance(expiration, (int, float)) and expiration > 0:
                ttl = min(float(expiration), CDN_DISPATCH_TTL_S)
        except Exception as exc:  # noqa: BLE001 - 调度失败用默认 CDN 根地址
            logger.info("cdn dispatch failed: %s", type(exc).__name__)
        self._cdn_base = base
        self._cdn_expires = now + ttl
        return base

    async def stream(self, track: Any, quality: str, purpose: str = "playback") -> dict[str, Any]:
        if not isinstance(track, dict):
            raise SourceError("invalid_request", "track 必须是对象")
        tier = str(quality or "").strip().lower()
        file_types = mapping.PLAINTEXT_TIER_FILES.get(tier)
        if not file_types:
            raise SourceError("quality_unavailable", f"档位不可用：{tier or '空'}")
        mid, media_mid, song_type = mapping.track_to_song_ref(track)
        if not mid:
            raise SourceError("invalid_request", "曲目缺少 songmid，无法取流")
        client = await self._get_client()
        cred = await self._active_credential()
        last_error: SourceError | None = None
        for file_type_name in file_types:
            try:
                from qqmusic_api.modules.song import SongFileInfo, SongFileType

                file_type = getattr(SongFileType, file_type_name, None)
                if file_type is None:
                    continue
                info = SongFileInfo(
                    mid=mid, file_type=file_type, song_type=song_type,
                    media_mid=media_mid or None,
                )
                response = await client.song.get_song_urls(
                    [info], file_type=file_type, credential=cred)
            except Exception as exc:  # noqa: BLE001
                last_error = translate_error(exc)
                if last_error.code == "no_permission":
                    raise last_error from exc
                continue
            items = list(getattr(response, "data", None) or [])
            grant = next((item for item in items if str(getattr(item, "mid", "")) == mid), None)
            if grant is None and items:
                grant = items[0]
            if grant is None:
                last_error = SourceError("quality_unavailable", "上游未返回取链结果")
                continue
            result_code = int(getattr(grant, "result", -1) or 0)
            purl = str(getattr(grant, "purl", "") or "")
            if result_code == 0 and purl:
                cdn_base = await self._cdn_base_url(client)
                url = mapping.build_stream_url(cdn_base, purl)
                expiration = getattr(response, "expiration", 0)
                expires_at = (time.time() + float(expiration)
                              if isinstance(expiration, (int, float)) and expiration > 0 else None)
                ext = mapping.FILE_TYPE_EXT.get(file_type_name, "mp3")
                locator: dict[str, Any] = {
                    "kind": "url",
                    "storable": True,  # 只请求明文档位：这条流可直接解码，可存
                    "url": url,
                    "headers": dict(MEDIA_HEADERS),
                    "ext": ext,
                    "quality": tier,
                    "expires_at": expires_at,
                }
                return {"quality": tier, "locator": locator}
            if result_code == 104003:
                # 权益跟随登录账号：非标准档无权限时按「该档不可用」交给宿主降档；
                # 标准档仍无权限才是真正的无权益（no_permission）。
                # sky 有多种全景声变体：单个变体无权限继续试下一个。
                if tier != "standard":
                    last_error = SourceError("quality_unavailable", "该档位需要更高账号权益")
                    continue
                raise SourceError("no_permission", "当前账号无该曲目播放权益")
            last_error = SourceError("quality_unavailable", f"该档位未返回可播放地址（result={result_code}）")
        if last_error is not None:
            raise last_error
        raise SourceError("quality_unavailable", f"档位不可用：{tier}")

    # ------------------------------------------------------------ 歌词 ----
    async def lyric(self, track: Any) -> dict[str, Any]:
        if not isinstance(track, dict):
            raise SourceError("invalid_request", "track 必须是对象")
        raw_id = str(track.get("id") or "").strip()
        mid, _media_mid, song_type = mapping.track_to_song_ref(track)
        value: Any = mid
        if not value:
            value = int(raw_id) if raw_id.isdecimal() else raw_id
        if not value:
            raise SourceError("invalid_request", "track.id 不能为空")
        client = await self._get_client()
        try:
            # 只取正文与翻译。上游的罗马音要另外传 roma=True 才返回，而且给的是逐字
            # 歌词的 XML，不是 LRC 文本，所以不放进 klyric。
            res = await client.lyric.get_lyric(value, song_type=song_type, trans=True)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        lyric = str(getattr(res, "lyric", "") or "").strip()
        trans = str(getattr(res, "trans", "") or "").strip()
        if not lyric and not trans:
            return {"lyric": None}
        out: dict[str, Any] = {"lyric": lyric or None}
        if trans:
            out["tlyric"] = trans
        return out

    # ------------------------------------------------------------ 目录 ----
    @staticmethod
    def _netease_song_row(song: Any) -> dict[str, Any]:
        """网易 mapSongDetail 形状 + 额外别名字段（供宿主目录消费者复用）。"""
        track = mapping.song_to_track(song)
        song_id = mapping._int(getattr(song, "id", 0))
        mid = mapping._song_mid(song)
        artists = [
            {"id": str(getattr(singer, "mid", "") or mapping._int(getattr(singer, "id", 0)) or ""),
             "name": str(getattr(singer, "name", "") or getattr(singer, "title", "") or "").strip()}
            for singer in mapping._singers(song)
        ]
        artists = [artist for artist in artists if artist["name"]]
        file_obj = getattr(song, "file", None)
        qualities: dict[str, dict[str, Any]] = {}
        for tier, file_types in mapping.PLAINTEXT_TIER_FILES.items():
            for file_type in file_types:
                size = mapping._file_size_for(file_type, file_obj)
                if size > 0:
                    qualities[tier] = {
                        "ext": mapping.FILE_TYPE_EXT[file_type],
                        "file_size": size,
                        "br": 0,
                    }
                    break
        album = getattr(song, "album", None)
        album_name = track["album"]
        album_id = track["album_id"]
        cover = track["cover_url"]
        pay = getattr(song, "pay", None)
        row: dict[str, Any] = {
            "song_id": song_id or mid,
            "id": song_id or mid,
            "mid": mid,
            "name": track["title"],
            "song_name": track["title"],
            "title": track["title"],
            "artist": track["artist"],
            "artists": artists,
            "artist_id": artists[0]["id"] if artists else 0,
            "album_name": album_name,
            "album": album_name,
            "album_id": album_id,
            "album_pic_url": cover,
            "cover_url": cover,
            "duration_ms": int(float(track["duration_s"]) * 1000),
            "duration": float(track["duration_s"]),
            "has_sq": "lossless" in qualities,
            "has_hr": False,
            "qualities": qualities,
            "maxbr": 0,
            "fee": 0,
            "ext": track["ext"],
            "file_size": track["file_size"],
            "lyric": "",
            "track": track,
        }
        # 兼容网易原生详情字段（al/ar/dt）
        row["ar"] = artists
        row["al"] = {"id": album_id, "name": album_name, "picUrl": cover}
        row["dt"] = row["duration_ms"]
        if pay is not None:
            row["pay_play"] = mapping._int(getattr(pay, "pay_play", 0))
            row["pay_month"] = mapping._int(getattr(pay, "pay_month", 0))
        return row

    async def catalog(self, op: str, body: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "search": self._catalog_search,
            "song_info": self._catalog_song_info,
            "song_detail": self._catalog_song_detail,
            "album": self._catalog_album,
            "artist": self._catalog_artist,
            "artist_kind": self._catalog_artist_kind,
            "catalog_album": self._catalog_album_compact,
            "catalog_artist": self._catalog_artist_compact,
            "toplist": self._catalog_toplist,
        }
        handler = handlers.get(op)
        if handler is None:
            raise SourceError("unsupported", f"catalog op 不支持：{op or '空'}")
        return await handler(body)

    async def _catalog_search(self, body: dict[str, Any]) -> dict[str, Any]:
        from qqmusic_api.modules.search import SearchType

        keyword = str(body.get("keyword") or body.get("query") or body.get("q") or "").strip()
        if not keyword:
            raise SourceError("invalid_request", "keyword 不能为空")
        kind = str(body.get("type") or "song").strip().lower()
        limit = max(1, min(int(body.get("limit") or 20), 100))
        offset = max(0, int(body.get("offset") or 0))
        page = max(1, int(body.get("page") or 1))
        rem = 0
        if page <= 1 and offset > 0:
            page = offset // limit + 1
            rem = offset % limit
        type_map = {
            "song": SearchType.SONG, "album": SearchType.ALBUM,
            "artist": SearchType.SINGER, "singer": SearchType.SINGER,
            "playlist": SearchType.SONGLIST, "songlist": SearchType.SONGLIST,
        }
        search_type = type_map.get(kind)
        if search_type is None:
            raise SourceError("invalid_request", f"不支持的搜索类型：{kind}")
        client = await self._get_client()
        try:
            res = await client.search.search_by_type(
                keyword, search_type, num=limit + rem, page=page)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        rows: list[dict[str, Any]] = []
        if search_type == SearchType.SONG:
            songs = list(getattr(res, "song", None) or [])
            if rem:
                songs = songs[rem:rem + limit]
            rows = [self._netease_song_row(song) for song in songs]
        elif search_type == SearchType.ALBUM:
            albums = list(getattr(res, "album", None) or [])
            if rem:
                albums = albums[rem:rem + limit]
            rows = [mapping.album_row(album) for album in albums]
        elif search_type == SearchType.SINGER:
            artists = list(getattr(res, "singer", None) or [])
            if rem:
                artists = artists[rem:rem + limit]
            rows = [mapping.artist_row(artist) for artist in artists]
        else:
            playlists = list(getattr(res, "songlist", None) or [])
            if rem:
                playlists = playlists[rem:rem + limit]
            rows = [mapping.songlist_row(item) for item in playlists]
        return {"code": 200, "data": rows}

    async def _catalog_song_info(self, body: dict[str, Any]) -> dict[str, Any]:
        song_id = str(body.get("id") or "").strip()
        if not song_id:
            raise SourceError("invalid_request", "id 不能为空")
        client = await self._get_client()
        try:
            detail = await client.song.get_detail(int(song_id) if song_id.isdecimal() else song_id)
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "曲目不存在") from exc
            raise translate_error(exc) from exc
        song = getattr(detail, "track", None)
        if song is None:
            raise SourceError("not_found", "曲目不存在")
        return {"data": self._netease_song_row(song)}

    async def _catalog_song_detail(self, body: dict[str, Any]) -> dict[str, Any]:
        from qqmusic_api.modules.song import SongQueryInfo

        raw_ids = body.get("ids")
        if isinstance(raw_ids, str):
            ids = [part.strip() for part in raw_ids.split(",") if part.strip()]
        elif isinstance(raw_ids, (list, tuple)):
            ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        else:
            ids = []
        if not ids:
            raise SourceError("invalid_request", "ids 不能为空")
        if len(ids) > 100:
            ids = ids[:100]
        # 上游批量查询要求同批都是数字 id 或都是 mid，混用会被拒（code 103901）
        by_id = [SongQueryInfo(id=int(value)) for value in ids if value.isdecimal()]
        by_mid = [SongQueryInfo(mid=value) for value in ids if not value.isdecimal()]
        client = await self._get_client()
        songs: list[Any] = []
        for infos in (by_id, by_mid):
            if not infos:
                continue
            try:
                res = await client.song.query_song(infos)
            except Exception as exc:  # noqa: BLE001
                raise translate_error(exc) from exc
            songs.extend(getattr(res, "tracks", None) or [])
        rows = [self._netease_song_row(song) for song in songs]
        return {"data": rows}

    async def _album_songs(self, client: Any, album_id: Any) -> list[Any]:
        songs: list[Any] = []
        page = 1
        while page <= 50:
            res = await client.album.get_song(album_id, num=100, page=page)
            part = list(getattr(res, "song_list", None) or [])
            songs.extend(part)
            total = mapping._int(getattr(res, "total_num", 0), 0)
            if not part or (total > 0 and len(songs) >= total) or len(part) < 100:
                break
            page += 1
        return songs

    async def _catalog_album(self, body: dict[str, Any]) -> dict[str, Any]:
        album_id = str(body.get("id") or "").strip()
        if not album_id:
            raise SourceError("invalid_request", "id 不能为空")
        lookup: Any = int(album_id) if album_id.isdecimal() else album_id
        client = await self._get_client()
        try:
            detail = await client.album.get_detail(lookup)
            songs = await self._album_songs(client, lookup)
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "专辑不存在") from exc
            raise translate_error(exc) from exc
        album_obj = getattr(detail, "album", None)
        if album_obj is None:
            raise SourceError("not_found", "专辑不存在")
        row = mapping.album_row(album_obj, artists=" / ".join(
            str(getattr(singer, "name", "") or "").strip()
            for singer in (getattr(detail, "singers", None) or [])
            if getattr(singer, "name", "")
        ))
        singers = list(getattr(detail, "singers", None) or [])
        row.update({
            "album_id": row["id"], "album_name": row["name"],
            "picUrl": row["pic_url"], "cover_url": row["pic_url"],
            "desc": str(getattr(album_obj, "desc", "") or ""),
            "artist_id": str(getattr(singers[0], "mid", "") or "") if singers else "",
        })
        rows = [self._netease_song_row(song) for song in songs]
        return {"code": 200, "data": rows, "songs": rows, "album": row}

    async def _artist_detail_row(self, client: Any, mid: str) -> dict[str, Any]:
        desc = await client.singer.get_desc([mid])
        singer_list = list(getattr(desc, "singer_list", None) or [])
        if not singer_list:
            raise SourceError("not_found", "歌手不存在")
        sd = singer_list[0]
        basic = getattr(sd, "basic_info", None)
        if basic is None:
            raise SourceError("not_found", "歌手不存在")
        pic_obj = getattr(sd, "pic", None)
        pic = ""
        if pic_obj is not None:
            pic = str(getattr(pic_obj, "pic", "") or getattr(pic_obj, "big_black", "")
                      or getattr(pic_obj, "big_white", "") or "")
        name = str(getattr(basic, "name", "") or "").strip()
        artist_id = str(getattr(basic, "mid", "") or mid)
        row = {
            "id": artist_id,
            "name": name,
            "pic_url": pic,
            "picUrl": pic,
            "alias": [],
            "album_count": 0,
            "track_count": 0,
            "albumSize": 0,
            "musicSize": 0,
            "desc": str(getattr(getattr(sd, "ex_info", None), "desc", "") or ""),
        }
        # 歌曲数/专辑数取两边的 total（各一次轻量请求）
        try:
            songs = await client.singer.get_songs_list(artist_id, num=1, page=1)
            total = mapping._int(getattr(songs, "total_num", 0), 0)
            row["track_count"] = row["musicSize"] = total
        except Exception:  # noqa: BLE001
            pass
        try:
            albums = await client.singer.get_album_list(artist_id, num=1, page=1)
            total = mapping._int(getattr(albums, "total", 0), 0)
            row["album_count"] = row["albumSize"] = total
        except Exception:  # noqa: BLE001
            pass
        return row

    async def _catalog_artist(self, body: dict[str, Any]) -> dict[str, Any]:
        artist_id = str(body.get("id") or "").strip()
        if not artist_id:
            raise SourceError("invalid_request", "id 不能为空")
        limit = max(1, min(int(body.get("limit") or 20), 100))
        client = await self._get_client()
        try:
            artist = await self._artist_detail_row(client, artist_id)
            songs = await client.singer.get_songs_list(artist_id, num=limit, page=1)
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "歌手不存在") from exc
            raise translate_error(exc) from exc
        hot_songs = [self._netease_song_row(song) for song in (getattr(songs, "song_list", None) or [])]
        return {"code": 200, "data": hot_songs, "artist": artist, "hotSongs": hot_songs}

    async def _catalog_artist_kind(self, body: dict[str, Any]) -> dict[str, Any]:
        artist_id = str(body.get("id") or "").strip()
        kind = str(body.get("kind") or "").strip().lower()
        if not artist_id:
            raise SourceError("invalid_request", "id 不能为空")
        if kind in ("track", "tracks"):
            kind = "tracks"
        elif kind in ("album", "albums"):
            kind = "albums"
        else:
            raise SourceError("invalid_request", f"kind 不支持：{kind or '空'}")
        limit = max(1, min(int(body.get("limit") or 50), 100))
        offset = max(0, int(body.get("offset") or 0))
        page = max(1, int(body.get("page") or 1))
        rem = 0
        if page <= 1 and offset > 0:
            page = offset // limit + 1
            rem = offset % limit
        order = 0 if str(body.get("order") or "hot").strip().lower() == "time" else 1
        client = await self._get_client()
        try:
            if kind == "tracks":
                res = await client.singer.get_songs_list(
                    artist_id, num=limit + rem, page=page, order=order)
                items = list(getattr(res, "song_list", None) or [])
                total = mapping._int(getattr(res, "total_num", 0), 0)
                if rem:
                    items = items[rem:rem + limit]
                rows = [self._netease_song_row(song) for song in items]
            else:
                res = await client.singer.get_album_list(
                    artist_id, num=limit + rem, page=page, order=order)
                items = list(getattr(res, "album_list", None) or [])
                total = mapping._int(getattr(res, "total", 0), 0)
                if rem:
                    items = items[rem:rem + limit]
                rows = [mapping.album_row(album, artists=str(getattr(album, "singer_name", "") or ""))
                        for album in items]
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "歌手不存在") from exc
            raise translate_error(exc) from exc
        return {"code": 200, "data": rows, "total": total}

    async def _catalog_album_compact(self, body: dict[str, Any]) -> dict[str, Any]:
        result = await self._catalog_album(body)
        album = dict(result["album"])
        tracks = [row["track"] for row in result["data"] if isinstance(row.get("track"), dict)]
        album_obj = {
            "id": album["id"], "name": album["name"], "pic_url": album["pic_url"],
            "artist": album["artist"], "artist_id": album.get("artist_id", ""),
            "track_count": len(tracks), "publish_time": album.get("publish_time", ""),
            "desc": album.get("desc", ""),
        }
        return {"album": album_obj, "items": tracks, "total": len(tracks)}

    async def _catalog_artist_compact(self, body: dict[str, Any]) -> dict[str, Any]:
        artist_id = str(body.get("id") or "").strip()
        if not artist_id:
            raise SourceError("invalid_request", "id 不能为空")
        client = await self._get_client()
        try:
            artist = await self._artist_detail_row(client, artist_id)
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "歌手不存在") from exc
            raise translate_error(exc) from exc
        return {"artist": artist}

    async def _top_boards(self, client: Any) -> list[Any]:
        now = time.monotonic()
        if self._top_boards_cache and now < self._top_boards_expires:
            return self._top_boards_cache
        try:
            res = await client.top.get_category()
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        boards: list[Any] = []
        for group in (getattr(res, "group", None) or []):
            boards.extend(list(getattr(group, "toplist", None) or []))
        self._top_boards_cache = boards
        self._top_boards_expires = now + TOP_CATEGORY_TTL_S
        return boards

    async def _catalog_toplist(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_index = body.get("index")
        try:
            index = int(raw_index) if raw_index not in (None, "") else -1
        except (TypeError, ValueError):
            index = -1
        limit = max(1, min(int(body.get("limit") or 60), 100))
        client = await self._get_client()
        boards = await self._top_boards(client)
        if index < 0:
            return {"code": 200, "data": [mapping.toplist_row(board) for board in boards]}
        if index >= len(boards):
            return {"data": [], "index": index}
        board = boards[index]
        try:
            detail = await client.top.get_detail(int(getattr(board, "id", 0) or 0), num=limit, page=1)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        rows = [self._netease_song_row(song) for song in (getattr(detail, "songs", None) or [])]
        return {"data": rows, "index": index}

    # ------------------------------------------------------------ 账号 ----
    async def account(self, op: str, body: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "status": self._account_status,
            "qr_create": self._account_qr_create,
            "qr_poll": self._account_qr_poll,
            "logout": self._account_logout,
            "playlists": self._account_playlists,
            "playlist_tracks": self._account_playlist_tracks,
        }
        handler = handlers.get(op)
        if handler is None:
            raise SourceError("unsupported", f"account op 不支持：{op or '空'}")
        return await handler(body)

    async def _profile(self, client: Any, cred: Any) -> tuple[str, str]:
        now = time.monotonic()
        if self._profile_cache[0] > now:
            return self._profile_cache[1], self._profile_cache[2]
        nickname, avatar = "", ""
        euin = str(getattr(cred, "encrypt_uin", "") or "").strip()
        if euin:
            try:
                res = await asyncio.wait_for(client.user.get_homepage(euin, credential=cred), timeout=2.5)
                base = getattr(res, "base_info", None)
                nickname = str(getattr(base, "name", "") or "").strip()
                avatar = str(getattr(base, "avatar", "") or "").strip()
            except Exception:  # noqa: BLE001 - 昵称只是展示，失败不阻塞
                pass
        self._profile_cache = (now + PROFILE_TTL_S, nickname, avatar)
        return nickname, avatar

    async def _account_status(self, body: dict[str, Any]) -> dict[str, Any]:
        cred = await self._active_credential()
        if not cred.is_valid():
            return {
                "code": 200, "logged_in": False, "user_id": 0, "nickname": "",
                "data": {"code": 200, "logged_in": False, "user_id": 0, "nickname": "", "profile": None},
            }
        client = await self._get_client()
        nickname, avatar = await self._profile(client, cred)
        profile = {"userId": cred.musicid, "nickname": nickname, "avatarUrl": avatar}
        return {
            "code": 200, "logged_in": True, "user_id": cred.musicid, "nickname": nickname,
            "data": {"code": 200, "logged_in": True, "user_id": cred.musicid,
                     "nickname": nickname, "profile": profile},
        }

    def _prune_qr_sessions(self) -> None:
        now = time.monotonic()
        for key in [key for key, value in self._qr_sessions.items()
                    if now - float(value.get("created", 0)) > QR_SESSION_TTL_S]:
            self._qr_sessions.pop(key, None)

    async def _account_qr_create(self, body: dict[str, Any]) -> dict[str, Any]:
        from qqmusic_api.models.login import QRLoginType

        kind = str(body.get("type") or "qq").strip().lower()
        qr_type = {"qq": QRLoginType.QQ, "wx": QRLoginType.WX}.get(kind)
        if qr_type is None:
            raise SourceError("invalid_request", f"不支持的二维码类型：{kind}")
        client = await self._get_client()
        try:
            qr = await client.login.get_qrcode(qr_type)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        if qr is None or not getattr(qr, "identifier", "") or not getattr(qr, "data", b""):
            raise SourceError("upstream_unavailable", "上游未返回二维码")
        self._prune_qr_sessions()
        self._qr_sessions[str(qr.identifier)] = {
            "qr": qr, "type": kind, "created": time.monotonic(),
        }
        encoded = base64.b64encode(bytes(qr.data)).decode("ascii")
        mimetype = str(getattr(qr, "mimetype", "") or "image/png")
        return {
            "identifier": str(qr.identifier),
            "type": kind,
            "mimetype": mimetype,
            "data": encoded,
            "img": f"data:{mimetype};base64,{encoded}",
        }

    async def _account_qr_poll(self, body: dict[str, Any]) -> dict[str, Any]:
        from qqmusic_api.models.login import QRCodeLoginEvents

        identifier = str(body.get("identifier") or "").strip()
        if not identifier:
            raise SourceError("invalid_request", "identifier 不能为空")
        self._prune_qr_sessions()
        session = self._qr_sessions.get(identifier)
        if session is None:
            raise SourceError("not_found", "二维码不存在或已过期，请重新生成")
        qr = session["qr"]
        client = await self._get_client()
        try:
            result = await asyncio.wait_for(client.login.check_qrcode(qr), timeout=QR_POLL_TIMEOUT_S)
        except asyncio.TimeoutError:
            # 微信长轮询超时视为仍在等待扫码
            return {"event": 1, "status": "scan"}
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("LoginDeviceLimitError", "LoginAccountRestrictedError", "LoginError"):
                self._qr_sessions.pop(identifier, None)
                raise SourceError("no_permission", "登录被拒绝或账号受限") from exc
            if name == "LoginRateLimitError":
                raise SourceError("rate_limited", "登录操作过于频繁", retry_after=30) from exc
            raise translate_error(exc) from exc
        event = getattr(result, "event", None)
        if event == QRCodeLoginEvents.DONE:
            credential = getattr(result, "credential", None)
            if credential is None or not credential.is_valid():
                self._qr_sessions.pop(identifier, None)
                raise SourceError("upstream_unavailable", "登录完成但未返回有效凭据")
            self._credential = credential
            self._credential_loaded = True
            self._save_credential_sync(credential)
            client.credential = credential
            self._profile_cache = (0.0, "", "")
            self._qr_sessions.pop(identifier, None)
            return {"event": 0, "status": "done", "logged_in": True, "user_id": credential.musicid}
        if event == QRCodeLoginEvents.CONF:
            return {"event": 2, "status": "conf"}
        if event == QRCodeLoginEvents.SCAN:
            return {"event": 1, "status": "scan"}
        if event == QRCodeLoginEvents.TIMEOUT:
            self._qr_sessions.pop(identifier, None)
            return {"event": 3, "status": "timeout"}
        if event == QRCodeLoginEvents.REFUSE:
            self._qr_sessions.pop(identifier, None)
            return {"event": 4, "status": "refuse"}
        return {"event": 1, "status": "scan"}

    async def _account_logout(self, body: dict[str, Any]) -> dict[str, Any]:
        from qqmusic_api import Credential

        client = await self._get_client()
        cred = await self._active_credential()
        if cred.is_valid():
            try:
                await asyncio.wait_for(client.login.logout(credential=cred), timeout=5.0)
            except Exception as exc:  # noqa: BLE001 - 本地登出不受上游影响
                logger.info("remote logout failed: %s", type(exc).__name__)
        self._credential = Credential()
        self._credential_loaded = True
        client.credential = self._credential
        self._profile_cache = (0.0, "", "")
        try:
            self._credential_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("failed to remove credential file")
        return {}

    async def _account_playlists(self, body: dict[str, Any]) -> dict[str, Any]:
        cred = self._require_credential(await self._active_credential())
        client = await self._get_client()
        try:
            res = await client.user.get_created_songlist(cred.musicid, credential=cred)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        rows: list[dict[str, Any]] = []
        euin = str(getattr(cred, "encrypt_uin", "") or "").strip()
        if euin:
            try:
                fav = await client.user.get_fav_song(euin, page=1, num=1, credential=cred)
                rows.append({
                    "playlist_id": 201,
                    "name": "我喜欢",
                    "cover_url": "",
                    "track_count": mapping._int(getattr(fav, "total", 0), 0),
                    "created_at": 0,
                    "updated_at": 0,
                    "user_id": cred.musicid,
                    "special_type": 5,
                })
            except Exception as exc:  # noqa: BLE001 - 收藏歌单取不到不影响自建歌单
                logger.info("fav playlist summary failed: %s", type(exc).__name__)
        for item in (getattr(res, "playlists", None) or []):
            if getattr(item, "invalid", False):
                continue
            playlist_id = mapping._int(getattr(item, "id", 0), 0) or mapping._int(getattr(item, "dirid", 0), 0)
            if playlist_id <= 0:
                continue
            rows.append({
                "playlist_id": playlist_id,
                "name": mapping.strip_highlight(getattr(item, "title", "") or ""),
                "cover_url": str(getattr(item, "picurl", "") or ""),
                "track_count": mapping._int(getattr(item, "songnum", 0), 0),
                "created_at": mapping._int(getattr(item, "create_time", 0), 0),
                "updated_at": mapping._int(getattr(item, "update_time", 0), 0),
                "user_id": cred.musicid,
                "special_type": 0,
                "dirid": mapping._int(getattr(item, "dirid", 0), 0),
            })
        return {"data": rows, "account_uid": cred.musicid, "logged_in": True}

    async def _account_playlist_tracks(self, body: dict[str, Any]) -> dict[str, Any]:
        cred = self._require_credential(await self._active_credential())
        raw_id = str(body.get("id") or body.get("playlist_id") or "").strip()
        if not raw_id:
            raise SourceError("invalid_request", "id 不能为空")
        limit = max(1, min(int(body.get("limit") or 1000), 1000))
        offset = max(0, int(body.get("offset") or 0))
        page = offset // limit + 1
        rem = offset % limit
        client = await self._get_client()
        try:
            if raw_id.lower() in ("201", "fav", "favorite", "liked", "favorites"):
                euin = str(getattr(cred, "encrypt_uin", "") or "").strip()
                if not euin:
                    raise SourceError("no_permission", "登录凭据缺少账号标识，请重新扫码登录")
                res = await client.user.get_fav_song(
                    euin, page=page, num=limit + rem, credential=cred)
                songs = list(getattr(res, "songs", None) or [])
                total = mapping._int(getattr(res, "total", 0), 0)
            else:
                if not raw_id.isdecimal():
                    raise SourceError("invalid_request", "歌单 id 必须是数字")
                res = await client.songlist.get_detail(
                    int(raw_id), num=limit + rem, page=page)
                songs = list(getattr(res, "songs", None) or [])
                total = mapping._int(getattr(res, "total", 0), 0)
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            name = type(exc).__name__
            if name in ("ApiDataError", "ValidationError"):
                raise SourceError("not_found", "歌单不存在或不可访问") from exc
            raise translate_error(exc) from exc
        if rem:
            songs = songs[rem:rem + limit]
        rows = [self._netease_song_row(song) for song in songs]
        return {"data": rows, "total": total, "offset": offset, "limit": limit}
