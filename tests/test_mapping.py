"""纯映射测试：Track / StreamLocator / 目录行（不访问网络，不需要 qqmusic-api-python）。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fnmusic_qqmusic_source import mapping  # noqa: E402


def _song(**overrides):
    singer = [SimpleNamespace(name="歌手甲", mid="s1"), SimpleNamespace(name="歌手乙", mid="s2")]
    album = SimpleNamespace(name="专辑名", mid="a1", id=11)
    file_obj = SimpleNamespace(
        media_mid="mm1", size_128mp3=1000, size_192aac=2000, size_320mp3=3000,
        size_flac=4000, size_dolby=0, size_new=[7000, 5000, 0, 0, 0, 0, 6000],
    )
    pay = SimpleNamespace(pay_play=0, pay_month=0)
    data = dict(id=12345, mid="mid1", name="歌名", title="歌名", subtitle="Live",
                title_extra="", type=1, singer=singer, album=album, file=file_obj,
                pay=pay, interval=200)
    data.update(overrides)
    song = SimpleNamespace(**data)

    def cover_url(size=300):
        return f"https://cover/{album.mid}.jpg"

    song.cover_url = cover_url
    return song


def test_song_to_track_maps_fields_and_meta():
    track = mapping.song_to_track(_song())
    assert track["id"] == "12345" and ":" not in track["id"]
    assert track["title"] == "歌名" and track["version"] == "Live"
    assert track["artist"] == "歌手甲 / 歌手乙"
    assert track["artists"] == ["歌手甲", "歌手乙"]
    assert track["artist_id"] == "s1"
    assert track["album"] == "专辑名" and track["album_id"] == "a1"
    assert track["duration_s"] == 200.0
    assert track["ext"] == "flac" and track["file_size"] == 7000
    assert track["cover_url"] == "https://cover/a1.jpg"
    assert track["qualities"] == ["standard", "higher", "exhigh", "lossless", "jymaster", "sky"]
    assert track["meta"]["mid"] == "mid1"
    assert track["meta"]["media_mid"] == "mm1"
    assert track["meta"]["song_type"] == 1


def test_song_search_item_strips_highlight_tags():
    track = mapping.song_search_item(_song(name="<em>周杰伦</em> 歌"))
    assert track["title"] == "周杰伦 歌"


def test_track_id_falls_back_to_songmid_without_colon():
    track = mapping.song_to_track(_song(id=0, mid="002abc"))
    assert track["id"] == "002abc"


def test_track_to_song_ref_handles_missing_meta():
    assert mapping.track_to_song_ref({"id": "12345", "meta": {"mid": "m1", "media_mid": "mm", "song_type": 1}}) == ("m1", "mm", 1)
    # 宿主重启后只剩 GUID 的 id（数字 id 无法反查 songmid）时按空 mid 处理
    assert mapping.track_to_song_ref({"id": "12345"}) == ("", "", 1)
    # 数字 id 缺失时 id 本身就是 songmid
    assert mapping.track_to_song_ref({"id": "002abc"}) == ("002abc", "", 1)


def test_plaintext_tiers_cover_all_declared_qualities():
    assert set(mapping.PLAINTEXT_TIER_FILES) == set(mapping.DECLARED_QUALITIES)
    assert "hires" not in mapping.PLAINTEXT_TIER_FILES
    for tier, names in mapping.PLAINTEXT_TIER_FILES.items():
        assert names and all(not name.startswith("ENC") for name in names)


def test_map_grant_result_error_codes():
    from fnmusic_qqmusic_source.errors import SourceError

    mapping.map_grant_result(0, "M500x.mp3")  # 成功不抛
    for result, purl, code in [
        (104003, "", "no_permission"),
        (104004, "", "quality_unavailable"),
        (104013, "", "quality_unavailable"),
        (0, "", "quality_unavailable"),
        (104003, "M500x.mp3", "no_permission"),
    ]:
        try:
            mapping.map_grant_result(result, purl)
        except SourceError as exc:
            assert exc.code == code, (result, purl)
        else:  # pragma: no cover
            raise AssertionError(f"expected SourceError for {result}/{purl}")


def test_build_stream_url_joins_and_passes_absolute():
    assert mapping.build_stream_url("https://cdn.example/", "M500x.mp3") == "https://cdn.example/M500x.mp3"
    assert mapping.build_stream_url("", "M500x.mp3") == "https://isure.stream.qqmusic.qq.com/M500x.mp3"
    assert mapping.build_stream_url("https://cdn.example", "https://other/x.mp3") == "https://other/x.mp3"


def test_catalog_rows_are_normalized():
    album = SimpleNamespace(id=1, mid="amid", name="<em>专辑</em>", title="", picurl="",
                            pic="", time_public="2020-01-01", total_num=10, songnum=0,
                            singer_list=[SimpleNamespace(name="甲"), SimpleNamespace(name="乙")])
    row = mapping.album_row(album)
    assert row["id"] == "amid" and row["name"] == "专辑" and row["artist"] == "甲 / 乙"
    assert row["track_count"] == 10 and row["publish_time"] == "2020-01-01"
    artist = SimpleNamespace(id=2, mid="smid", name="<em>歌手</em>", title="", pic="http://p",
                             pic_url="", alias=[], album_num=3, song_num=9)
    arow = mapping.artist_row(artist)
    assert arow["id"] == "smid" and arow["name"] == "歌手" and arow["album_count"] == 3 and arow["track_count"] == 9
    sl = SimpleNamespace(id=7, title="歌单", picurl="http://c", desc="d", songnum=5, listennum=100)
    srow = mapping.songlist_row(sl)
    assert srow == {"id": "7", "name": "歌单", "pic_url": "http://c", "description": "d",
                    "track_count": 5, "play_count": 100}
    board = SimpleNamespace(id=4, name="榜", front_pic_url="http://f", head_pic_url="", intro="i",
                            update_time="t", total_num=50)
    brow = mapping.toplist_row(board)
    assert brow["id"] == "4" and brow["name"] == "榜" and brow["cover_url"] == "http://f" and brow["total"] == 50
