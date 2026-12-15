"""把 qqmusic-api-python 的返回模型映射成音乐源规范 v1 的数据模型。

本模块只做纯映射（不发起网络请求），便于单元测试覆盖：
- Track 线协议（id 不含冒号；meta 携带取流/歌词需要的 songmid/媒体 mid/类型/档位大小）；
- StreamLocator（只请求明文档位；全部如实申报 storable=true）；
- 目录（专辑/歌手/榜单）与账号歌单的归一化行。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 音乐源规范七档 → QQ 音乐明文档位（SongFileType 枚举名）。
# 只用明文枚举；从不使用 EncryptedSongFileType，也不读取/使用返回的 ekey。
# - higher（较高）：ACC_192；无该档文件时由宿主逐级降档
# - sky（沉浸声）：QQ 没有单一「沉浸声」档，优先臻品音质 2.0（ATMOS_2），
#   逐级回退到 5.1 / 7.1.4 / 杜比全景声（均为明文枚举）
PLAINTEXT_TIER_FILES: dict[str, tuple[str, ...]] = {
    "standard": ("MP3_128",),
    "higher": ("ACC_192",),
    "exhigh": ("MP3_320",),
    "lossless": ("FLAC",),
    "jymaster": ("MASTER",),
    "sky": ("ATMOS_2", "ATMOS_51", "ATMOS_71", "ATMOS_DB"),
}

QUALITY_ORDER = ("standard", "higher", "exhigh", "lossless", "hires", "jymaster", "sky")
DECLARED_QUALITIES = ("standard", "higher", "exhigh", "lossless", "jymaster", "sky")

# 明文档位枚举的容器扩展名与名义码率（用于 Track.file_size / 元数据）
FILE_TYPE_EXT: dict[str, str] = {
    "MP3_128": "mp3", "MP3_320": "mp3", "ACC_192": "m4a", "FLAC": "flac",
    "MASTER": "flac", "ATMOS_2": "flac", "ATMOS_51": "flac", "ATMOS_71": "ogg",
    "ATMOS_DB": "mp4",
}

_HTML_TAG = re.compile(r"</?em>", re.I)


def strip_highlight(text: object) -> str:
    """搜索接口会给命中词包 <em> 标签：去掉标签保留文字。"""
    return _HTML_TAG.sub("", str(text or "")).strip()


def _int(value: object, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _size_new(file_obj: Any, index: int) -> int:
    values = getattr(file_obj, "size_new", None)
    if isinstance(values, (list, tuple)) and 0 <= index < len(values):
        return max(0, _int(values[index], 0))
    return 0


def _file_size_for(file_type: str, file_obj: Any) -> int:
    """按明文档位取文件大小；未知返回 0（宿主展示为未知）。"""
    if file_obj is None:
        return 0
    if file_type == "MP3_128":
        return max(0, _int(getattr(file_obj, "size_128mp3", 0)))
    if file_type == "ACC_192":
        return max(0, _int(getattr(file_obj, "size_192aac", 0)))
    if file_type == "MP3_320":
        return max(0, _int(getattr(file_obj, "size_320mp3", 0)))
    if file_type == "FLAC":
        return max(0, _int(getattr(file_obj, "size_flac", 0)))
    if file_type == "MASTER":
        return _size_new(file_obj, 0)
    if file_type == "ATMOS_2":
        return _size_new(file_obj, 1)
    if file_type == "ATMOS_51":
        return _size_new(file_obj, 2)
    if file_type == "ATMOS_71":
        return _size_new(file_obj, 6)
    if file_type == "ATMOS_DB":
        return max(0, _int(getattr(file_obj, "size_dolby", 0)))
    return 0


def available_qualities(file_obj: Any, *, has_pay_data: bool = False) -> list[str]:
    """曲目可提供的明文档位（按规范七档 id）。

    QQ 的 size_* 为 0 表示该档文件不存在；sky 汇总几种全景声变体。
    取链时仍以逐条 result==0 且 purl 非空为准（权益跟随登录账号）。
    """
    if file_obj is None:
        return []
    out: list[str] = []
    for tier in DECLARED_QUALITIES:
        for file_type in PLAINTEXT_TIER_FILES[tier]:
            if _file_size_for(file_type, file_obj) > 0:
                out.append(tier)
                break
    if not out and not has_pay_data:
        # 元数据缺失时至少给出标准档，避免搜索条目完全不声明档位
        out.append("standard")
    return out


def _singers(song: Any) -> list[Any]:
    singer = getattr(song, "singer", None)
    if isinstance(singer, (list, tuple)):
        return [item for item in singer if item is not None]
    return []


def _artist_names(song: Any) -> list[str]:
    names: list[str] = []
    for item in _singers(song):
        name = str(getattr(item, "name", "") or getattr(item, "title", "") or "").strip()
        if name:
            names.append(name)
    return names


def _cover_url(song: Any) -> str:
    try:
        url = song.cover_url(300)
    except Exception:  # noqa: BLE001 - 映射尽力而为，封面失败不丢曲目
        url = ""
    if not url:
        album = getattr(song, "album", None)
        try:
            url = album.cover_url(300) if album is not None else ""
        except Exception:  # noqa: BLE001
            url = ""
    return str(url or "")


def _media_mid(song: Any) -> str:
    file_obj = getattr(song, "file", None)
    return str(getattr(file_obj, "media_mid", "") or "")


def _song_mid(song: Any) -> str:
    return str(getattr(song, "mid", "") or "")


def track_id_for(song: Any) -> str:
    """曲目 id：优先数字 id，缺失时退回 songmid；不含冒号。"""
    sid = _int(getattr(song, "id", 0))
    if sid > 0:
        return str(sid)
    mid = _song_mid(song)
    return mid.replace(":", "")


def song_to_track(song: Any) -> dict[str, Any]:
    """qqmusic_api 的 Song（详情/搜索结果/歌单曲目）→ 线协议 Track。"""
    song_id = track_id_for(song)
    mid = _song_mid(song)
    album = getattr(song, "album", None)
    album_name = str(getattr(album, "name", "") or "")
    album_mid = str(getattr(album, "mid", "") or "")
    file_obj = getattr(song, "file", None)
    artists = _artist_names(song)
    file_size = _file_size_for("MP3_128", file_obj)
    # 展示容器取最高有文件的明文档位（与宿主展示「有无损标 flac」一致）
    ext = "mp3"
    for tier, file_types in (("jymaster", PLAINTEXT_TIER_FILES["jymaster"]),
                             ("lossless", PLAINTEXT_TIER_FILES["lossless"]),
                             ("exhigh", PLAINTEXT_TIER_FILES["exhigh"]),
                             ("higher", PLAINTEXT_TIER_FILES["higher"])):
        ft = file_types[0]
        if _file_size_for(ft, file_obj) > 0:
            ext = FILE_TYPE_EXT[ft]
            file_size = _file_size_for(ft, file_obj)
            break
    if file_size <= 0:
        file_size = _file_size_for("MP3_128", file_obj)
    title = strip_highlight(getattr(song, "name", "") or getattr(song, "title", "") or "")
    version = str(getattr(song, "subtitle", "") or "").strip()
    if not version:
        extra = str(getattr(song, "title_extra", "") or "").strip()
        version = extra.strip(" ()（）")
    pay = getattr(song, "pay", None)
    meta: dict[str, Any] = {
        "mid": mid,
        "song_type": _int(getattr(song, "type", 0), 0) or 1,
        "media_mid": _media_mid(song),
    }
    if pay is not None:
        # 仅用于展示/标记：播放权限始终以取链 result 为准
        meta["pay_play"] = _int(getattr(pay, "pay_play", 0), 0)
        meta["pay_month"] = _int(getattr(pay, "pay_month", 0), 0)
    qualities = available_qualities(file_obj, has_pay_data=pay is not None)
    return {
        "id": song_id,
        "title": title,
        "version": version,
        "artist": " / ".join(artists),
        "artists": artists,
        "artist_id": str(getattr(_singers(song)[0], "mid", "") or "") if _singers(song) else "",
        "album": album_name,
        "album_id": album_mid or str(_int(getattr(album, "id", 0), 0) or ""),
        "duration_s": float(_int(getattr(song, "interval", 0), 0) or 0),
        "ext": ext,
        "file_size": file_size,
        "cover_url": _cover_url(song),
        "qualities": qualities,
        "meta": meta,
    }


def song_search_item(song: Any) -> dict[str, Any]:
    """搜索结果里的 SongSearch：name 可能带 <em> 高亮，title 为干净标题。"""
    track = song_to_track(song)
    clean_name = strip_highlight(getattr(song, "name", "") or "")
    if clean_name:
        track["title"] = clean_name
    return track


def track_to_song_ref(track: dict[str, Any]) -> tuple[str, str, int]:
    """从线协议 Track 取 (songmid, media_mid, song_type)。

    宿主重启后只剩 GUID 时，会经 track 能力重建条目；meta 缺失时按 id
    直接当 songmid 使用（track_id_for 在数字 id 缺失时退回 songmid）。
    """
    meta = track.get("meta") if isinstance(track.get("meta"), dict) else {}
    raw_id = str(track.get("id") or "").strip()
    mid = str(meta.get("mid") or "").strip()
    if not mid:
        mid = raw_id if raw_id and not raw_id.isdecimal() else ""
    media_mid = str(meta.get("media_mid") or "").strip()
    song_type = _int(meta.get("song_type"), 0) or 1
    return mid, media_mid, song_type


def map_grant_result(result: int, purl: str) -> None:
    """把单条取链结果码翻译成规范错误（成功不抛）。

    104003 = 无权限（未登录或等级不够）；104004 = VKey 获取失败；
    104013 = 播放设备受限。其余非 0 或 purl 为空按档位不可用处理。
    """
    from .errors import SourceError  # 局部导入避免循环

    if result == 0 and purl:
        return
    if result == 104003:
        raise SourceError("no_permission", "当前账号无该曲目/档位权益")
    if result in (104004, 104013):
        raise SourceError("quality_unavailable", f"该档位当前不可用（result={result}）")
    raise SourceError("quality_unavailable", f"该档位未返回可播放地址（result={result}）")


def build_stream_url(cdn_base: str, purl: str) -> str:
    """CDN 根地址 + purl；purl 已是绝对地址时原样返回。"""
    if purl.startswith(("http://", "https://")):
        return purl
    base = (cdn_base or "https://isure.stream.qqmusic.qq.com/").rstrip("/") + "/"
    return base + purl.lstrip("/")


def _artist_name_of(row: Any) -> str:
    singers = getattr(row, "singer", None)
    if isinstance(singers, (list, tuple)):
        names = [str(getattr(item, "name", "") or "").strip() for item in singers]
        names = [name for name in names if name]
        if names:
            return " / ".join(names)
    return ""


def album_row(album: Any, *, artists: str = "", cover: str = "") -> dict[str, Any]:
    """专辑（搜索/歌手专辑/专辑详情）→ 宿主目录归一化行。"""
    album_id = str(getattr(album, "mid", "") or "") or str(_int(getattr(album, "id", 0), 0) or "")
    name = strip_highlight(getattr(album, "name", "") or getattr(album, "title", "") or "")
    if not artists:
        singer_list = getattr(album, "singer_list", None)
        if isinstance(singer_list, (list, tuple)):
            artists = " / ".join(
                str(getattr(item, "name", "") or "").strip()
                for item in singer_list if getattr(item, "name", "")
            )
    if not artists:
        artists = _artist_name_of(album)
    if not cover:
        try:
            cover = str(album.cover_url(300) or "")
        except Exception:  # noqa: BLE001
            cover = ""
    return {
        "id": album_id,
        "name": name,
        "pic_url": str(cover or getattr(album, "pic", "") or ""),
        "artist": artists,
        "artist_id": str(getattr(album, "artist_id", "") or ""),
        "track_count": _int(getattr(album, "total_num", 0) or getattr(album, "songnum", 0), 0),
        "publish_time": str(getattr(album, "time_public", "") or ""),
    }


def artist_row(artist: Any) -> dict[str, Any]:
    """歌手（搜索/详情）→ 宿主目录归一化行。"""
    artist_id = str(getattr(artist, "mid", "") or "") or str(_int(getattr(artist, "id", 0), 0) or "")
    name = strip_highlight(getattr(artist, "name", "") or getattr(artist, "title", "") or "")
    pic = str(getattr(artist, "pic", "") or "")
    if not pic:
        try:
            pic = str(artist.cover_url(300) or "")
        except Exception:  # noqa: BLE001
            pic = ""
    return {
        "id": artist_id,
        "name": name,
        "pic_url": pic,
        "alias": [],
        "album_count": _int(getattr(artist, "album_num", 0), 0),
        "track_count": _int(getattr(artist, "song_num", 0), 0),
    }


def songlist_row(songlist: Any) -> dict[str, Any]:
    """歌单摘要 → 宿主目录归一化行。"""
    return {
        "id": str(_int(getattr(songlist, "id", 0), 0) or getattr(songlist, "dirid", "") or ""),
        "name": strip_highlight(getattr(songlist, "title", "") or ""),
        "pic_url": str(getattr(songlist, "picurl", "") or ""),
        "description": str(getattr(songlist, "desc", "") or ""),
        "track_count": _int(getattr(songlist, "songnum", 0), 0),
        "play_count": _int(getattr(songlist, "listennum", 0), 0),
    }


def toplist_row(board: Any) -> dict[str, Any]:
    """排行榜摘要 → 宿主目录归一化行。"""
    return {
        "id": str(_int(getattr(board, "id", 0), 0) or ""),
        "name": str(getattr(board, "name", "") or ""),
        "cover_url": str(getattr(board, "front_pic_url", "") or getattr(board, "head_pic_url", "") or ""),
        "description": str(getattr(board, "intro", "") or ""),
        "update_time": str(getattr(board, "update_time", "") or ""),
        "total": _int(getattr(board, "total_num", 0), 0),
    }


def unique_keep_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out
