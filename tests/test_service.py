"""服务与 ASGI 层测试：用假的 qqmusic_api 模块（不访问网络，不需要真依赖）。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------- 假上游 ----
class FakeError(Exception):
    def __init__(self, code: int = 0, name: str = "FakeError"):
        super().__init__(name)
        self.code = code


class FakeClient:
    """可编程的假 qqmusic_api.Client：记录调用并返回预设结果。"""

    def __init__(self, credential=None, device_path=None, transport=None):
        self.credential = credential
        self.device_path = device_path
        self.transport = transport
        self.calls: list[tuple] = []
        self.closed = False
        self.grant_queue: list[list[SimpleNamespace]] = []
        self.grant_error: Exception | None = None
        self.search_error: Exception | None = None
        self.login_qr = SimpleNamespace(data=b"\x89PNGfake", mimetype="image/png",
                                        identifier="qr-ident-1", qr_type="qq")
        self.qr_result = SimpleNamespace(event="SCAN", credential=None)
        self.songs = [SimpleNamespace(
            id=101, mid="mid101", name="<em>晴天</em>", title="晴天", subtitle="",
            title_extra="", type=1,
            singer=[SimpleNamespace(name="周杰伦", mid="s1")],
            album=SimpleNamespace(name="叶惠美", mid="a1", id=1),
            file=SimpleNamespace(media_mid="mm101", size_128mp3=1000, size_192aac=0,
                                 size_320mp3=3000, size_flac=4000, size_dolby=0,
                                 size_new=[0, 0, 0, 0, 0, 0, 0]),
            pay=SimpleNamespace(pay_play=0, pay_month=1), interval=269,
        )]
        self.detail_song = self.songs[0]
        self.lyric_data = SimpleNamespace(lyric="[00:00.00]歌词", trans="[00:00.00]lyrics", roma="")
        self.album_songs = [self.songs[0]]
        self.artist_songs = [self.songs[0]]
        self.artist_albums = [SimpleNamespace(id=1, mid="a1", name="叶惠美", time_public="2003",
                                              total_num=11, songname=0, songnum=11, singer_name="周杰伦",
                                              singer=[SimpleNamespace(name="周杰伦")], pmid="", pic="")]
        self.top_boards = [SimpleNamespace(id=4, name="热歌榜", front_pic_url="http://f",
                                           head_pic_url="", intro="i", update_time="t", total_num=50)]
        self.top_songs = [self.songs[0]]
        self.playlists = [SimpleNamespace(id=7, dirid=1, title="我的歌单", picurl="http://p",
                                          songnum=2, listennum=0, invalid=False,
                                          create_time=1, update_time=2)]
        self.fav_song = SimpleNamespace(songs=[self.songs[0]], total=1)
        self.songlist_detail = SimpleNamespace(songs=[self.songs[0]], total=1)
        self._attach()

    # -- 各模块的假实现：只用 SimpleNamespace 暴露 __call__ 链
    def _attach(self):
        self.search = SimpleNamespace(search_by_type=self._search_by_type)
        self.song = SimpleNamespace(
            get_detail=self._song_get_detail, get_song_urls=self._get_song_urls,
            get_cdn_dispatch=self._get_cdn_dispatch, query_song=self._query_song)
        self.lyric = SimpleNamespace(get_lyric=self._get_lyric)
        self.album = SimpleNamespace(get_detail=self._get_album_detail, get_song=self._get_album_song)
        self.singer = SimpleNamespace(
            get_desc=self._get_desc, get_songs_list=self._get_songs_list,
            get_album_list=self._get_album_list)
        self.top = SimpleNamespace(get_category=self._get_category, get_detail=self._get_top_detail)
        self.songlist = SimpleNamespace(get_detail=self._songlist_get_detail)
        self.user = SimpleNamespace(
            get_created_songlist=self._get_created_songlist, get_fav_song=self._get_fav_song)
        self.login = SimpleNamespace(
            get_qrcode=self._get_qrcode, check_qrcode=self._check_qrcode,
            logout=self._logout, refresh_credential=self._refresh_credential)

    async def close(self):
        self.closed = True

    async def _search_by_type(self, keyword, search_type, num=10, page=1, **kwargs):
        self.calls.append(("search_by_type", keyword, int(search_type), num, page))
        if self.search_error:
            raise self.search_error
        items = self.songs if int(search_type) == 0 else []
        return SimpleNamespace(song=items, singer=[], album=[], songlist=[],
                               nextpage=page + 1 if page < 2 else -1, total_num=2)

    async def _song_get_detail(self, value):
        self.calls.append(("get_detail", value))
        return SimpleNamespace(track=self.detail_song)

    async def _query_song(self, infos):
        self.calls.append(("query_song", len(infos)))
        return SimpleNamespace(tracks=self.songs)

    async def _get_song_urls(self, file_info, file_type=None, credential=None):
        self.calls.append(("get_song_urls", file_info[0].mid, file_type.name,
                           file_info[0].media_mid, bool(credential and credential.is_valid())))
        if self.grant_error:
            raise self.grant_error
        if self.grant_queue:
            return SimpleNamespace(data=self.grant_queue.pop(0), expiration=7200)
        return SimpleNamespace(data=[SimpleNamespace(
            mid=file_info[0].mid, filename=f"{file_type.s}mm.{file_type.e}", purl="M500mm.mp3",
            vkey="v", ekey="", result=0)], expiration=7200)

    async def _get_cdn_dispatch(self):
        return SimpleNamespace(retcode=0, sip=["http://aqqmusic.tc.qq.com/"], expiration=3600)

    async def _get_lyric(self, value, song_type=1, **kwargs):
        self.calls.append(("get_lyric", value, song_type))
        return self.lyric_data

    async def _get_album_detail(self, value):
        return SimpleNamespace(
            album=SimpleNamespace(id=1, mid="a1", name="叶惠美", time_public="2003-07-31",
                                  desc="专辑简介", total_num=11, songnum=11, pmid="", pic=""),
            singers=[SimpleNamespace(name="周杰伦", mid="s1")])

    async def _get_album_song(self, value, num=10, page=1):
        return SimpleNamespace(song_list=self.album_songs if page == 1 else [],
                               total_num=len(self.album_songs))

    async def _get_desc(self, mids, **kwargs):
        sd = SimpleNamespace(
            basic_info=SimpleNamespace(id=1, mid=mids[0], name="周杰伦", pmid="p"),
            ex_info=SimpleNamespace(desc="简介"),
            pic=SimpleNamespace(pic="http://pic", big_black="", big_white=""))
        return SimpleNamespace(singer_list=[sd])

    async def _get_songs_list(self, mid, num=10, page=1, order=1):
        self.calls.append(("get_songs_list", mid, num, page, order))
        return SimpleNamespace(song_list=self.artist_songs, total_num=len(self.artist_songs))

    async def _get_album_list(self, mid, num=10, page=1, order=1):
        return SimpleNamespace(album_list=self.artist_albums, total=len(self.artist_albums))

    async def _get_category(self):
        group = SimpleNamespace(id=1, name="巅峰榜", toplist=self.top_boards)
        return SimpleNamespace(group=[group])

    async def _get_top_detail(self, top_id, num=10, page=1, **kwargs):
        info = SimpleNamespace(id=top_id, name="热歌榜", total_num=50)
        return SimpleNamespace(info=info, songs=self.top_songs)

    async def _get_created_songlist(self, uin, credential=None):
        return SimpleNamespace(playlists=self.playlists, total=len(self.playlists))

    async def _get_fav_song(self, euin, page=1, num=10, credential=None):
        return self.fav_song

    async def _songlist_get_detail(self, songlist_id, num=10, page=1, **kwargs):
        return self.songlist_detail

    async def _refresh_credential(self, credential=None):
        return credential

    async def _get_qrcode(self, qr_type):
        self.calls.append(("get_qrcode", str(qr_type)))
        return self.login_qr

    async def _check_qrcode(self, qr):
        return self.qr_result

    async def _logout(self, credential=None):
        self.calls.append(("logout",))


class FakeCredential:
    def __init__(self, **data):
        self.openid = data.get("openid", "")
        self.refresh_token = data.get("refresh_token", "")
        self.access_token = data.get("access_token", "")
        self.expired_at = data.get("expired_at", 0)
        self.musicid = data.get("musicid", 0)
        self.musickey = data.get("musickey", "")
        self.unionid = data.get("unionid", "")
        self.str_musicid = data.get("str_musicid", "")
        self.refresh_key = data.get("refresh_key", "")
        self.musickey_create_time = data.get("musickey_create_time", 0)
        self.key_expires_in = data.get("key_expires_in", 0)
        self.first_login = data.get("first_login", 0)
        self.bind_account_type = data.get("bind_account_type", 0)
        self.need_refresh_key_in = data.get("need_refresh_key_in", 0)
        self.encrypt_uin = data.get("encrypt_uin", "")
        self.login_type = data.get("login_type", 0)

    def is_valid(self):
        return self.musicid > 0 and bool(self.musickey)

    def is_expired(self):
        import time
        return bool(self.musickey_create_time and self.key_expires_in
                    and time.time() >= self.musickey_create_time + self.key_expires_in)

    def model_dump(self):
        return {key: getattr(self, key) for key in (
            "openid", "refresh_token", "access_token", "expired_at", "musicid", "musickey",
            "unionid", "str_musicid", "refresh_key", "musickey_create_time", "key_expires_in",
            "first_login", "bind_account_type", "need_refresh_key_in", "encrypt_uin", "login_type")}

    @classmethod
    def model_validate(cls, data):
        return cls(**{key: value for key, value in data.items() if hasattr(cls(), key)})


class FakeLoginModule:
    async def refresh_credential(self, credential=None):
        return credential

    async def logout(self, credential=None):
        return None


@pytest.fixture
def fake_api(monkeypatch, tmp_path):
    """把假 qqmusic_api 模块注入 sys.modules，并把状态目录指向 tmp_path。"""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("FNMUSIC_SOURCE_DATA_DIR", str(state_dir))
    created: list[FakeClient] = []

    def factory(credential, device_path):
        client = FakeClient(credential=credential, device_path=device_path)
        created.append(client)
        return client

    modules = {}

    def mod(name):
        module = types.ModuleType(name)
        modules[name] = module
        monkeypatch.setitem(sys.modules, name, module)
        return module

    root = mod("qqmusic_api")
    root.Client = FakeClient
    root.Credential = FakeCredential
    root.LoginError = FakeError
    root.__version__ = "0.9.1"

    class FakeTransport:
        """替身版的 NiquestsTransport：只记录收到的代理设置。"""

        def __init__(self, *, proxies=None):
            self.proxies = proxies

    # 默认客户端工厂会经公开参数传入传输层，替身也要有这个模块
    transport_mod = mod("qqmusic_api.core.transport")
    transport_mod.NiquestsTransport = FakeTransport

    class FakeLoginType:
        QQ = "qq"
        WX = "wx"

    login_models = mod("qqmusic_api.models.login")
    login_models.QRLoginType = FakeLoginType
    login_models.QRCodeLoginEvents = SimpleNamespace(
        DONE="DONE", SCAN="SCAN", CONF="CONF", TIMEOUT="TIMEOUT", REFUSE="REFUSE")

    search_mod = mod("qqmusic_api.modules.search")
    search_mod.SearchType = SimpleNamespace(SONG=0, SINGER=1, ALBUM=2, SONGLIST=3)

    song_mod = mod("qqmusic_api.modules.song")

    class FakeFileType:
        def __init__(self, name, s="M500", e=".mp3"):
            self.name = name
            self.s = s
            self.e = e

    names = {
        "MP3_128": ("M500", ".mp3"), "ACC_192": ("C600", ".m4a"), "MP3_320": ("M800", ".mp3"),
        "FLAC": ("F000", ".flac"), "MASTER": ("AI00", ".flac"), "ATMOS_2": ("Q000", ".flac"),
        "ATMOS_51": ("Q001", ".flac"), "ATMOS_71": ("Q003", ".ogg"), "ATMOS_DB": ("D004", ".mp4"),
    }
    for name, (s, e) in names.items():
        setattr(song_mod, name, None)
    # 用枚举式命名空间承载所有明文档位；Encrypted* 不存在（误用会 AttributeError）
    song_mod.SongFileType = SimpleNamespace(**{name: FakeFileType(name, s, e) for name, (s, e) in names.items()})

    class SongFileInfo:
        def __init__(self, mid, file_type=None, song_type=None, media_mid=None):
            self.mid, self.file_type, self.song_type, self.media_mid = mid, file_type, song_type, media_mid

    class SongQueryInfo:
        def __init__(self, id=None, mid=None, song_type=None):
            self.id, self.mid, self.song_type = id, mid, song_type

    song_mod.SongFileInfo = SongFileInfo
    song_mod.SongQueryInfo = SongQueryInfo

    from fnmusic_qqmusic_source import app as app_mod
    from fnmusic_qqmusic_source.service import QQMusicService

    app_mod.reset_service()
    yield SimpleNamespace(state_dir=state_dir, created=created, factory=factory,
                          service_cls=QQMusicService, app_mod=app_mod)
    app_mod.reset_service()


def _service(fake_api):
    return fake_api.service_cls(state_dir=fake_api.state_dir, client_factory=fake_api.factory)


# ---------------------------------------------------------------- 服务 ----
def test_search_maps_items_and_pagination(fake_api):
    svc = _service(fake_api)

    async def run():
        page = await svc.search(query="晴天", limit=5, page=2)
        assert page["items"][0]["id"] == "101" and page["items"][0]["title"] == "晴天"
        assert page["items"][0]["meta"]["mid"] == "mid101"
        assert page["has_more"] is False and page["total"] == 2
        assert fake_api.created[0].calls[0] == ("search_by_type", "晴天", 0, 5, 2)
        # offset 换算为页码与页内偏移
        await svc.search(query="晴天", limit=5, offset=5, page=1)
        assert fake_api.created[0].calls[-1] == ("search_by_type", "晴天", 0, 5, 2)
        await svc.aclose()

    asyncio.run(run())


def test_search_rejects_empty_query(fake_api):
    svc = _service(fake_api)

    async def run():
        with pytest.raises(Exception) as caught:
            await svc.search(query="  ")
        assert getattr(caught.value, "code", "") == "invalid_request"
        await svc.aclose()

    asyncio.run(run())


def test_track_uses_meta_mid_and_keeps_id(fake_api):
    svc = _service(fake_api)

    async def run():
        result = await svc.track({"id": "101", "meta": {"mid": "mid101", "media_mid": "mm101", "song_type": 1}})
        assert result["track"]["id"] == "101"
        assert fake_api.created[0].calls[-1] == ("get_detail", "mid101")
        # meta 缺失时按数字 id 查询
        await svc.track({"id": "101"})
        assert fake_api.created[0].calls[-1] == ("get_detail", 101)
        await svc.aclose()

    asyncio.run(run())


def test_stream_maps_plaintext_tiers_and_marks_storable(fake_api):
    svc = _service(fake_api)
    track = {"id": "101", "meta": {"mid": "mid101", "media_mid": "mm101", "song_type": 1}}

    async def run():
        out = await svc.stream(track, "standard")
        assert out["quality"] == "standard"
        locator = out["locator"]
        assert locator["kind"] == "url" and locator["storable"] is True
        assert locator["url"] == "https://aqqmusic.tc.qq.com/M500mm.mp3"
        assert locator["ext"] == "mp3" and locator["expires_at"] > 0
        assert locator["headers"]["Referer"] == "https://y.qq.com/"
        assert fake_api.created[0].calls[-1] == ("get_song_urls", "mid101", "MP3_128", "mm101", False)
        for tier, expected in (("higher", "ACC_192"), ("exhigh", "MP3_320"), ("lossless", "FLAC"),
                               ("jymaster", "MASTER"), ("sky", "ATMOS_2")):
            await svc.stream(track, tier)
            assert fake_api.created[0].calls[-1][2] == expected
        await svc.aclose()

    asyncio.run(run())


def test_stream_sky_falls_back_across_atmos_variants(fake_api):
    svc = _service(fake_api)
    track = {"id": "101", "meta": {"mid": "mid101"}}
    client = fake_api.created

    async def run():
        # 第一次（ATMOS_2）无权限，第二次（ATMOS_51）成功
        client_holder = {}

        async def fake_get_client():
            return client_holder["c"]

        # 先建立 client，再改 grant_queue
        svc._client = None
        real_factory = fake_api.factory

        def factory(credential, device_path):
            c = real_factory(credential, device_path)
            client_holder["c"] = c
            return c

        svc._client_factory = factory
        c = await svc._get_client()
        c.grant_queue = [
            [SimpleNamespace(mid="mid101", purl="", result=104003, ekey="")],
            [SimpleNamespace(mid="mid101", purl="Q001mm.flac", result=0, ekey="")],
        ]
        out = await svc.stream(track, "sky")
        assert out["quality"] == "sky" and out["locator"]["ext"] == "flac"
        assert out["locator"]["url"].endswith("Q001mm.flac")
        assert [call[2] for call in c.calls if call[0] == "get_song_urls"] == ["ATMOS_2", "ATMOS_51"]
        await svc.aclose()

    asyncio.run(run())


def test_stream_no_permission_and_quality_unavailable(fake_api):
    svc = _service(fake_api)
    track = {"id": "101", "meta": {"mid": "mid101"}}
    from fnmusic_qqmusic_source.errors import SourceError

    async def run():
        c = await svc._get_client()
        c.grant_queue = [[SimpleNamespace(mid="mid101", purl="", result=104003, ekey="")]]
        with pytest.raises(SourceError) as caught:
            await svc.stream(track, "standard")
        assert caught.value.code == "no_permission"
        # 非标准档无权限 → quality_unavailable（交给宿主降档）
        c.grant_queue = [[SimpleNamespace(mid="mid101", purl="", result=104003, ekey="")]]
        with pytest.raises(SourceError) as caught:
            await svc.stream(track, "lossless")
        assert caught.value.code == "quality_unavailable"
        # 未知档位
        with pytest.raises(SourceError) as caught:
            await svc.stream(track, "hires")
        assert caught.value.code == "quality_unavailable"
        # 缺少 songmid
        with pytest.raises(SourceError) as caught:
            await svc.stream({"id": "101"}, "standard")
        assert caught.value.code == "invalid_request"
        await svc.aclose()

    asyncio.run(run())


def test_stream_never_uses_encrypted_file_type_or_ekey(fake_api):
    """只用明文档位：返回的 ekey 被忽略，请求类型名不含加密前缀。"""
    svc = _service(fake_api)
    track = {"id": "101", "meta": {"mid": "mid101"}}

    async def run():
        c = await svc._get_client()
        c.grant_queue = [[SimpleNamespace(mid="mid101", purl="M500mm.mp3", result=0, ekey="SECRET-EKEY")]]
        out = await svc.stream(track, "standard")
        assert out["locator"]["storable"] is True
        assert "SECRET-EKEY" not in json.dumps(out)
        file_types = [call[2] for call in c.calls if call[0] == "get_song_urls"]
        assert file_types and all(ft in {"MP3_128", "ACC_192", "MP3_320", "FLAC", "MASTER",
                                         "ATMOS_2", "ATMOS_51", "ATMOS_71", "ATMOS_DB"} for ft in file_types)
        await svc.aclose()

    asyncio.run(run())


def test_lyric_maps_translation_and_empty(fake_api):
    svc = _service(fake_api)

    async def run():
        out = await svc.lyric({"id": "101", "meta": {"mid": "mid101", "song_type": 1}})
        assert out["lyric"] == "[00:00.00]歌词" and out["tlyric"] == "[00:00.00]lyrics"
        c = await svc._get_client()
        c.lyric_data = SimpleNamespace(lyric="", trans="", roma="")
        out = await svc.lyric({"id": "101", "meta": {"mid": "mid101"}})
        assert out == {"lyric": None}
        # 上游即使带回罗马音，也不放进 klyric：那是逐字歌词的 XML，不是 LRC 文本
        c.lyric_data = SimpleNamespace(lyric="词", trans="", roma="<?xml …")
        out = await svc.lyric({"id": "101", "meta": {"mid": "mid101"}})
        assert out == {"lyric": "词"}
        await svc.aclose()

    asyncio.run(run())


def test_default_client_factory_disables_environment_proxies(fake_api):
    """默认客户端工厂：传入的传输层对三个代理键都给空值（禁用环境与系统代理）。"""
    client = fake_api.service_cls._default_client_factory(None, str(fake_api.state_dir / "device.json"))
    assert client.transport.proxies == {"http": None, "https": None, "all": None}


def test_catalog_operations_and_unsupported(fake_api):
    svc = _service(fake_api)

    async def run():
        res = await svc.catalog("search", {"keyword": "周杰伦", "type": "song", "limit": 3})
        assert res["data"][0]["name"] == "晴天" and res["data"][0]["song_id"] == 101
        res = await svc.catalog("song_info", {"id": "101"})
        assert res["data"]["name"] == "晴天"
        res = await svc.catalog("song_detail", {"ids": ["101"]})
        assert res["data"][0]["name"] == "晴天"
        res = await svc.catalog("album", {"id": "a1"})
        assert res["album"]["name"] == "叶惠美" and len(res["songs"]) == 1
        res = await svc.catalog("artist", {"id": "s1"})
        assert res["artist"]["name"] == "周杰伦" and len(res["hotSongs"]) == 1
        res = await svc.catalog("artist_kind", {"id": "s1", "kind": "albums"})
        assert res["data"][0]["name"] == "叶惠美" and res["total"] == 1
        res = await svc.catalog("catalog_album", {"id": "a1"})
        assert res["album"]["name"] == "叶惠美" and res["items"][0]["id"] == "101"
        res = await svc.catalog("catalog_artist", {"id": "s1"})
        assert res["artist"]["name"] == "周杰伦"
        res = await svc.catalog("toplist", {"index": -1})
        assert res["data"][0]["name"] == "热歌榜"
        res = await svc.catalog("toplist", {"index": 0, "limit": 2})
        assert res["data"][0]["name"] == "晴天"
        from fnmusic_qqmusic_source.errors import SourceError
        with pytest.raises(SourceError) as caught:
            await svc.catalog("nope", {})
        assert caught.value.code == "unsupported"
        await svc.aclose()

    asyncio.run(run())


def test_account_status_qr_login_persistence_and_logout(fake_api):
    svc = _service(fake_api)

    async def run():
        status = await svc.account("status", {})
        assert status["logged_in"] is False and status["data"]["logged_in"] is False
        # 未登录访问歌单 → no_permission
        from fnmusic_qqmusic_source.errors import SourceError
        with pytest.raises(SourceError) as caught:
            await svc.account("playlists", {})
        assert caught.value.code == "no_permission"

        created = await svc.account("qr_create", {"type": "qq"})
        assert created["identifier"] == "qr-ident-1"
        assert base64.b64decode(created["data"]) == b"\x89PNGfake"
        assert created["img"].startswith("data:image/png;base64,")

        # 未确认 → scan；已扫描 → conf
        c = await svc._get_client()
        c.qr_result = SimpleNamespace(event="SCAN", credential=None)
        assert (await svc.account("qr_poll", {"identifier": "qr-ident-1"}))["event"] == 1
        c.qr_result = SimpleNamespace(event="CONF", credential=None)
        assert (await svc.account("qr_poll", {"identifier": "qr-ident-1"}))["event"] == 2

        # 确认 → 写凭据 0600，状态变已登录
        cred = FakeCredential(musicid=999, musickey="Q_H_L_x", encrypt_uin="euin",
                              musickey_create_time=0, key_expires_in=0)
        c.qr_result = SimpleNamespace(event="DONE", credential=cred)
        poll = await svc.account("qr_poll", {"identifier": "qr-ident-1"})
        assert poll["event"] == 0 and poll["logged_in"] is True and poll["user_id"] == 999
        cred_file = fake_api.state_dir / "credential.json"
        assert cred_file.is_file()
        if os.name != "nt":
            assert (cred_file.stat().st_mode & 0o777) == 0o600
        saved = json.loads(cred_file.read_text(encoding="utf-8"))
        assert saved["musicid"] == 999 and saved["musickey"] == "Q_H_L_x"
        assert (await svc.account("status", {}))["logged_in"] is True
        assert c.credential is cred

        # 已登录歌单列表（含「我喜欢」）与歌单曲目
        pls = await svc.account("playlists", {})
        assert pls["account_uid"] == 999 and pls["logged_in"] is True
        ids = [row["playlist_id"] for row in pls["data"]]
        assert 7 in ids and 201 in ids
        row7 = next(row for row in pls["data"] if row["playlist_id"] == 7)
        assert row7["name"] == "我的歌单" and row7["track_count"] == 2 and row7["user_id"] == 999
        fav = await svc.account("playlist_tracks", {"id": "201", "limit": 50, "offset": 0})
        assert fav["total"] == 1 and fav["data"][0]["name"] == "晴天"
        listed = await svc.account("playlist_tracks", {"id": "7"})
        assert listed["data"][0]["song_id"] == 101

        # 凭据持久化：新实例沿用同一账号
        svc2 = fake_api.service_cls(state_dir=fake_api.state_dir, client_factory=fake_api.factory)
        assert (await svc2.account("status", {}))["logged_in"] is True
        await svc2.aclose()

        # 登出：删除凭据文件、清空内存凭据
        await svc.account("logout", {})
        assert not cred_file.exists()
        assert (await svc.account("status", {}))["logged_in"] is False
        await svc.aclose()

    asyncio.run(run())


def test_qr_poll_unknown_identifier_and_expired_events(fake_api):
    svc = _service(fake_api)
    from fnmusic_qqmusic_source.errors import SourceError

    async def run():
        with pytest.raises(SourceError) as caught:
            await svc.account("qr_poll", {"identifier": "ghost"})
        assert caught.value.code == "not_found"
        await svc.account("qr_create", {"type": "wx"})
        c = await svc._get_client()
        for event, expected in (("TIMEOUT", 3), ("REFUSE", 4)):
            await svc.account("qr_create", {"type": "qq"})
            c.qr_result = SimpleNamespace(event=event, credential=None)
            assert (await svc.account("qr_poll", {"identifier": "qr-ident-1"}))["event"] == expected
        await svc.aclose()

    asyncio.run(run())


def test_expired_credential_refreshes_then_falls_back_anonymous(fake_api):
    svc = _service(fake_api)
    fake_api.state_dir.mkdir(parents=True, exist_ok=True)
    old = FakeCredential(musicid=5, musickey="Q_H_L_old", musickey_create_time=1, key_expires_in=1)
    (fake_api.state_dir / "credential.json").write_text(json.dumps(old.model_dump()), encoding="utf-8")

    async def run():
        cred = await svc._active_credential()
        # 假 refresh_credential 原样返回（仍过期），但 is_valid 仍为真 → 仍可用
        assert cred.is_valid() and cred.musickey == "Q_H_L_old"
        await svc.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------- ASGI ----
def _call(app, method, path, body=None):
    import httpx

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://plugin.test") as client:
            return await client.request(method, path, json=body)

    return asyncio.run(run())


def test_asgi_health_manifest_and_envelopes(fake_api):
    app = fake_api.app_mod.app
    resp = _call(app, "GET", "/source/v1/health")
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    # 空请求体：每个能力都返回 ok:false + 规范错误码
    for capability in ("search", "track", "stream", "lyric", "catalog", "account"):
        resp = _call(app, "POST", f"/source/v1/{capability}", {})
        payload = resp.json()
        assert payload["ok"] is False and payload["error"]["code"] in (
            "invalid_request", "unsupported"), capability
    # 未声明能力 / 未知路径
    resp = _call(app, "POST", "/source/v1/teleport", {})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "unsupported"
    resp = _call(app, "GET", "/nope")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"
    # 非 JSON 请求体
    import httpx

    async def raw():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://plugin.test") as client:
            return await client.post("/source/v1/search", content=b"not json")

    resp = asyncio.run(raw())
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_request"


def test_asgi_search_track_stream_lyric_roundtrip(fake_api):
    app = fake_api.app_mod.app
    resp = _call(app, "POST", "/source/v1/search", {"query": "晴天", "limit": 2, "offset": 0, "page": 1})
    payload = resp.json()
    assert payload["ok"] is True and payload["items"][0]["id"] == "101"
    track = payload["items"][0]
    resp = _call(app, "POST", "/source/v1/track", {"track": track})
    assert resp.json()["track"]["title"] == "晴天"
    resp = _call(app, "POST", "/source/v1/stream", {"track": track, "quality": "standard", "purpose": "playback"})
    locator = resp.json()["locator"]
    assert resp.json()["ok"] is True and locator["storable"] is True and locator["kind"] == "url"
    resp = _call(app, "POST", "/source/v1/stream", {"track": track, "quality": "lossless", "purpose": "download"})
    assert resp.json()["ok"] is True and resp.json()["locator"]["storable"] is True
    resp = _call(app, "POST", "/source/v1/lyric", {"track": track})
    assert resp.json()["lyric"] == "[00:00.00]歌词"
    resp = _call(app, "POST", "/source/v1/catalog", {"op": "toplist", "index": -1})
    assert resp.json()["ok"] is True and resp.json()["data"][0]["name"] == "热歌榜"


def test_asgi_lifespan_and_service_reset(fake_api):
    app = fake_api.app_mod.app
    sent: list[dict] = []
    messages = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message)

    asyncio.run(app({"type": "lifespan"}, receive, send))
    assert sent[0]["type"] == "lifespan.startup.complete"
    assert sent[1]["type"] == "lifespan.shutdown.complete"
