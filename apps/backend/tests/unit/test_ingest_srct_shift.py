"""源T 当期班测试（票 65）：入口/时间解析纯函数 + 四类拍闭环接缝。

样本为 2026-09-26 实测形态裁剪（BaSID var 值与 MatchTime 串结构照源，
sid 用合成值；联赛名/队名用源页字面量——官方侧与联赛名非书商敏感词）。
端点模板一律 `.test` 占位域（代称红线同 test_ingest_srct）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import corpus_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_shift
from goalx_backend.rate_limit import default_limiter

BEIJING = timezone(timedelta(hours=8))


@pytest.fixture(autouse=True)
def _wide_rate_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """放宽滑窗硬顶（同 test_ingest_srct 先例；防封语义不在此测）。"""
    from goalx_backend.rate_limit import RateSpec

    monkeypatch.setattr(srct, "REQUEST_WINDOW", RateSpec.per_minute(10**6))


# BaSID 实测形态：多 var，足球表=逗号串（含空段/重复；合成 sid）
SAMPLE_BASID = b'var Ba_Soccer="3001111,3002222,3003333,3002222,,";var Ba_Basket="999";'


def _odds_js(sid: str, league: str, match_time: str) -> bytes:
    """1x2d 形态样本（meta + game/gameDetail 数组，结构照实测裁剪）。"""
    return (
        '\ufeffvar matchname_cn="' + league + '";\n'
        'var MatchTime="' + match_time + '";\n'
        "var ScheduleID=" + sid + ";\n"
        'var hometeam_cn="\u4e3b\u961f";\nvar guestteam_cn="\u5ba2\u961f";\n'
        'game=Array("1129|146644870|Lottery Official|3.27|3.4|1.89|27.09|26.05|'
        "46.86|88.57|2.95|3.18|2.1|30.01|27.84|42.15|88.52|0.85|0.85|0.93|"
        '2025,10-1,18,10,28,00|");\n'
        'gameDetail=Array("145998374^3.35|3.65|2.19|10-18 19:12|'
        '0.97|0.98|0.97|2025;");\n'
    ).encode()


def _multi_book_page(title_marker: str) -> bytes:
    """亚盘/大小多庄页最小样本（13 格行结构照实测；书商名=代称）。"""
    row = (
        "<tr align=center><td><input type=checkbox></td>"
        "<td>\u4ee3\u79f0\u4e66\u5546</td><td>\u76d81</td>"
        "<td>0.93</td><td>半球</td><td>0.85</td>"
        "<td>0.90</td><td>半球</td><td>0.88</td>"
        "<td>0.95</td><td>半球</td><td>0.83</td>"
        "<td><a href=/changeDetail/handicap.aspx?id=1&companyID=8>详</a></td></tr>"
    )
    html = (
        f"<html><head><title>{title_marker}</title></head><body>{title_marker}"
        f"<table>{row}</table></body></html>"
    )
    return html.encode()


# 三场剧本：英超远场（每日拍面）、英超当晚场（临场拍面）、非 scope 场
SID_FAR, SID_NEAR, SID_OUT = "3001111", "3002222", "3003333"
# 开球（UTC）：远场 3 天后；当晚场 21:00 京；非 scope 次日
_KICKOFF_FAR = datetime(2026, 9, 29, 11, 30, tzinfo=UTC)  # 19:30 京
_KICKOFF_NEAR = datetime(2026, 9, 26, 13, 0, tzinfo=UTC)  # 21:00 京
_KICKOFF_OUT = datetime(2026, 9, 27, 18, 0, tzinfo=UTC)

_ODDS_ROUTES: dict[str, bytes] = {
    SID_FAR: _odds_js(SID_FAR, "英超", "2026,09-1,29,11,30,00"),
    SID_NEAR: _odds_js(SID_NEAR, "英超", "2026,09-1,26,13,00,00"),
    SID_OUT: _odds_js(SID_OUT, "墨西联", "2026,09-1,27,18,00,00"),
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        corpus_root=tmp_path / "corpus",
        srct_basid_url="https://srct.test/basid/BaSID.js",
        srct_odds_url="https://srct.test/odds/{sid}.js",
        srct_odds_referer="https://srct.test/oddslist/{sid}.htm",
        srct_asianodds_url="https://srct.test/asian/{sid}.aspx",
        srct_overdown_url="https://srct.test/overdown/{sid}.aspx",
    )


def _client(
    odds_routes: dict[str, bytes] | None = None,
    *,
    fail_odds: set[str] | None = None,
) -> httpx.Client:
    """MockTransport：入口 + 三端点路径族；fail_odds 指定场 500。"""
    routes = dict(_ODDS_ROUTES if odds_routes is None else odds_routes)
    fail = fail_odds or set()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if path.startswith("/odds/"):
            sid = path.removeprefix("/odds/").removesuffix(".js")
            if sid in fail:
                return httpx.Response(500, text="boom")
            if sid in routes:
                return httpx.Response(200, content=routes[sid])
        if path.startswith("/asian/"):
            return httpx.Response(200, content=_multi_book_page("亚指指数"))
        if path.startswith("/overdown/"):
            return httpx.Response(200, content=_multi_book_page("大小指数"))
        return httpx.Response(500, text="no-route")

    return httpx.Client(transport=httpx.MockTransport(handler))


def _run(
    tmp_path: Path,
    client: httpx.Client,
    now_utc: datetime,
    **kwargs: Any,
) -> tuple[srct_shift.ShiftStats, CorpusStore]:
    kwargs.setdefault("sleeper", lambda _s: None)
    kwargs.setdefault("jitter", None)
    kwargs.setdefault("rate_limiter", default_limiter())
    settings = kwargs.pop("settings", None) or _settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    stats = srct_shift.run_shift(
        store, settings, client, now_fn=lambda: now_utc, **kwargs
    )
    return stats, store


# —— 纯函数接缝 ————————————————————————————————————————————————


def test_parse_basid_order_dedup() -> None:
    assert srct_shift.parse_basid(SAMPLE_BASID) == [
        SID_FAR,
        SID_NEAR,
        SID_OUT,
    ]


def test_parse_basid_missing_var() -> None:
    assert srct_shift.parse_basid(b'var Ba_Basket="9";') == []


def test_parse_match_time_js_date_args() -> None:
    # 'MM-1'=0-based 月编码 → 9 月；UTC 口径（与日页标签差 8h 实证）
    got = srct_shift.parse_match_time("2026,09-1,26,03,00,00")
    assert got == datetime(2026, 9, 26, 3, 0, tzinfo=UTC)


def test_parse_match_time_garbage() -> None:
    assert srct_shift.parse_match_time("") is None
    assert srct_shift.parse_match_time(None) is None
    assert srct_shift.parse_match_time("2026,13-1,26,03,00,00") is None
    assert srct_shift.parse_match_time("2026,09-1,32,03,00,00") is None


def test_closing_lead_early_vs_late() -> None:
    # 凌晨/早场（北京午前开球）12h；晚场 2h
    early = datetime(2026, 9, 27, 1, 30, tzinfo=UTC)  # 09:30 京
    late = datetime(2026, 9, 26, 13, 0, tzinfo=UTC)  # 21:00 京
    assert srct_shift.closing_lead(early) == timedelta(hours=12)
    assert srct_shift.closing_lead(late) == timedelta(hours=2)


# —— 四类拍闭环接缝 ————————————————————————————————————————


def test_first_run_open_and_daily_beats(tmp_path: Path) -> None:
    # 10:30 京：三场全开售拍；两场 scope 场再各吃一拍 am daily
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.stopped is None
    assert stats.discovered == 3
    assert stats.open_beats == 3
    assert stats.daily_beats == 2  # 远场+当晚场（am 槽）；非 scope 不拍
    assert stats.requests == 1 + 3 + 2
    rows = store.shift_matches()
    assert rows[SID_FAR]["in_scope"] == 1
    assert rows[SID_FAR]["league"] == "英超"
    assert rows[SID_OUT]["in_scope"] == 0
    assert rows[SID_NEAR]["kickoff_utc"] == _KICKOFF_NEAR.isoformat()
    # 开售拍落 raw（拍键，全部场）；bronze 只进 scope 场（非 scope=罗丙类不进语料面）
    assert store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{SID_FAR}@open")
    assert store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{SID_OUT}@open")
    bronze = store.read_bronze(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
    assert {str(r["sid"]) for r in bronze} == {SID_FAR, SID_NEAR}


def test_rerun_idempotent_zero_refetch(tmp_path: Path) -> None:
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    _run(tmp_path, _client(), now_utc)
    stats, _ = _run(tmp_path, _client(), now_utc)
    assert stats.requests == 1  # 只剩入口清单
    assert (stats.open_beats, stats.daily_beats, stats.close_beats) == (0, 0, 0)


def test_closing_beats_three_endpoints(tmp_path: Path) -> None:
    # 首跑建档（10:30 京）→ 19:30 京（开球前 1.5h ≤ 2h 窗）临场拍三端点
    _run(tmp_path, _client(), datetime(2026, 9, 26, 2, 30, tzinfo=UTC))
    now_utc = datetime(2026, 9, 26, 11, 30, tzinfo=UTC)  # 19:30 京
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.close_beats == 3  # 当晚场三端点；远场不在临场窗
    assert stats.daily_beats == 0  # 19:30 非 daily 槽
    assert store.has(
        srct.SRCT_PROVIDER, srct.ASIANODDS_DATASET, f"{SID_NEAR}@close-asian_odds"
    )
    assert store.has(
        srct.SRCT_PROVIDER, srct.OVERDOWN_DATASET, f"{SID_NEAR}@close-over_down"
    )
    ah_bronze = store.read_bronze(srct.SRCT_PROVIDER, srct.ASIANODDS_DATASET)
    assert {str(r["sid"]) for r in ah_bronze} == {SID_NEAR}
    assert ah_bronze[0]["payload"]["books"][0]["cid"] == "8"
    # 再跑同窗：零重抓
    stats2, _ = _run(tmp_path, _client(), now_utc + timedelta(minutes=10))
    assert stats2.requests == 1
    assert stats2.close_beats == 0


def test_budget_stops_mid_run(tmp_path: Path) -> None:
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _ = _run(
        tmp_path, _client(), now_utc, budget=srct.NightBudget(request_cap=3)
    )
    assert stats.stopped == "budget"
    # 入口 + 首场开售拍发出；第 3 次 charge 触顶不发（夜班同语义）
    assert stats.requests == 2
    assert stats.open_beats == 1


def test_night_window_closed(tmp_path: Path) -> None:
    now_utc = datetime(2026, 9, 26, 18, 0, tzinfo=UTC)  # 26 日 02:00 京
    stats, _ = _run(tmp_path, _client(), now_utc, enforce_window=True)
    assert stats.stopped == "window_closed"
    assert stats.requests == 0


def test_final_collected_skip(tmp_path: Path) -> None:
    # 夜班已收口（裸 sid raw 在）→ 整场跳过不建档
    store = CorpusStore(_settings(tmp_path).corpus_root)
    store.ingest_raw(
        srct.SRCT_PROVIDER, srct.ODDS_DATASET, SID_FAR, b"collected", ext=".js"
    )
    store.close()
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.final_collected == 1
    assert SID_FAR not in store.shift_matches()
    assert stats.open_beats == 2  # 其余两场照常


def test_kicked_off_match_no_beats(tmp_path: Path) -> None:
    # 已开球场：建档行在但开球已过 → 零拍（收口归夜班）
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    _run(tmp_path, _client(), now_utc)
    later = _KICKOFF_NEAR + timedelta(minutes=30)
    stats, _ = _run(tmp_path, _client(), later)
    assert stats.requests == 1
    assert stats.close_beats == 0


def test_failed_open_beat_retries_next_run(tmp_path: Path) -> None:
    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _ = _run(tmp_path, _client(fail_odds={SID_FAR}), now_utc)
    assert stats.open_beats == 2
    assert f"{SID_FAR}@open" in stats.failed
    # 坏拍不落键：下轮同场重试成功
    stats2, store = _run(tmp_path, _client(), now_utc + timedelta(minutes=30))
    assert stats2.open_beats == 1
    assert store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{SID_FAR}@open")


# —— 票 03 缺账：BaSID 200 有体但清单变量消失（反爬变形候选） ——
def test_basid_body_without_soccer_var_face_accounted(tmp_path: Path) -> None:
    """清单空：缺账进 failed['_entry']，行为不变（零 sid 走完、JC 相位照常）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            # 有体但足球清单变量被反爬变形吃掉
            return httpx.Response(200, content=b'var Ba_Basket="999";')
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _store = _run(
        tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), now_utc
    )
    assert stats.discovered == 0
    assert "BaSID 有响应但无清单变量" in stats.failed["_entry"]
    assert stats.stopped is None  # 不早退：照常走完


def test_basid_legal_empty_on_sale_not_face_miss(tmp_path: Path) -> None:
    """correctness F2：var Ba_Soccer="" 合法零在售——不算缺账（无 failed）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";var Ba_Basket="999";')
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _store = _run(
        tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), now_utc
    )
    assert stats.discovered == 0
    assert "_entry" not in stats.failed  # 合法零在售不算缺账（JC 相位 mock 噪声另计）


# —— 票 05 发现面补缺：bfdata 编号直连 ——
# bfdata 行实测形态裁剪（字段位随行漂移，编号/开球参数串正则非位提取）
BFDATA_JS = (
    'var A=Array(2);var matchdate="09\u670826\u65e5";'
    'A[1]="4004444^#FF6699^\u8377\u7532^\u8377\u7532^^\u683c\u7f57\u5b81\u6839^\u9ad8\u5be7\u6839^^'
    "\u9e7f\u7279\u4e39\u65af\u5df4\u8fbe^\u9e7f\u7279\u4e39\u65af\u5df4\u9054^^20:00^2026,8,26,20,00,00^"
    "0^0^0^^^0^0^0^0^8^14^1^2^^^True^0.75^^^^^^^^^09-26^236^273^^8^0^^2026^1^16^3.25^^"
    '\u5468\u516d105^295^0^0^1^1^1^^^^0";'
    'A[2]="4005555^#006665^\u8461\u8d85^\u8461\u8d85^^\u7ef4\u585e\u4e4c^\u7ef4\u585e\u70cf^^'
    "\u91cc\u5965\u963f\u7ef4^\u91cc\u5965\u963f\u7ef4^^21:00^2026,8,26,21,00,00^"
    '0^0^0^^^^0^0^^^True^0.5^^^^^^^09-26^1805^476^^6^0^^2026^1^23^\u5468\u516d106^14^322^0^0^1^1^0^^^^0"'
).encode()


def test_parse_bfdata_code_join_projection() -> None:
    coded = srct_shift.parse_bfdata(BFDATA_JS)
    # 编号直连：code → 候选行集；JS 日期参数月 0-based（08=9月）+ 北京墙钟
    assert coded["周六105"] == [
        srct_shift.BfGapRow(
            sid="4004444",
            kickoffs=(datetime(2026, 9, 26, 20, 0, tzinfo=srct_shift.BEIJING),),
        )
    ]
    assert coded["周六106"][0].sid == "4005555"


def test_parse_bfdata_full_date_gate_beats_update_stamp() -> None:
    """correctness F3：更新时刻串先中/同码残行——全候选集+完整日期门防错补。"""
    # 行内混两个同形参数串：真开球 20:00 前先出现当日 15:30 更新时刻
    body = (
        'var A=Array(1);A[1]="4006666^x^\u8377\u7532^x^^\u4e3b^x^^\u5ba2^x^^'
        '20:00^2026,8,26,15,30,00^2026,8,26,20,00,00^\u5468\u516d107^x^0"'
    ).encode()
    coded = srct_shift.parse_bfdata(body)
    kickoffs = coded["周六107"][0].kickoffs
    assert datetime(2026, 9, 26, 20, 0, tzinfo=srct_shift.BEIJING) in kickoffs
    assert datetime(2026, 9, 26, 15, 30, tzinfo=srct_shift.BEIJING) in kickoffs
    # 同码双行（改期残行）：全收，门取开球齐的那行
    body2 = (
        "var A=Array(2);"
        'A[1]="4007777^x^\u8377\u7532^x^^\u4e3b^x^^\u5ba2^x^^18:00^2026,8,26,18,00,00^\u5468\u516d108^x^0";'
        'A[2]="4008888^x^\u8377\u7532^x^^\u4e3b^x^^\u5ba2^x^^20:00^2026,8,26,20,00,00^\u5468\u516d108^x^0"'
    ).encode()
    coded2 = srct_shift.parse_bfdata(body2)
    assert len(coded2["周六108"]) == 2  # 残行不丢，交门裁决


def _seed_jc_row(store: CorpusStore, *, code: str, kickoff_utc: str) -> None:
    store.upsert_jc_shift_match(
        {
            "match_id": "2041" + code[-3:],
            "league": "荷甲",
            "home": "格罗宁根",
            "away": "鹿特丹斯巴达",
            "kickoff_utc": kickoff_utc,
            "beats": 0,
            "finalized": 0,
            "code": code,
        }
    )


def test_gap_fill_discovers_sid_not_in_basid(tmp_path: Path) -> None:
    """JC 在售等源T → bfdata 编号直连补 sid → 并入主班建档（开球 HH:MM 门）。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(
        store, code="周六105", kickoff_utc="2026-09-26T12:00:00+00:00"
    )  # 北京 20:00
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if path == "/bfdata_ut.js":
            return httpx.Response(200, content=BFDATA_JS)
        if path.startswith("/odds/"):
            sid = path.removeprefix("/odds/").removesuffix(".js")
            if sid == "4004444":
                return httpx.Response(
                    200, content=_odds_js("4004444", "荷甲", "2026,8,26,12,00,00")
                )
            return httpx.Response(200, content=_ODDS_ROUTES.get(sid, b""))
        if path.startswith(("/asian/", "/overdown/")):
            return httpx.Response(200, content=_multi_book_page("指数页"))
        return httpx.Response(500, text="no-route")

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, store = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        now_utc,
        settings=settings,
    )
    assert stats.gap_waiting == 1
    assert stats.gap_filled == 1
    assert "4004444" in store.shift_matches()  # 建档落表（复用主班链路）
    # 取证面（2026-11-02 加固）：bfdata 每日一槽落 raw，缺账排查有据
    raw = store.raw_path("srct", "bfdata", "@gap-20260926", ext=".js")
    assert raw.exists(), "bfdata 原体未落 raw 存档"


def test_gap_fill_time_mismatch_skips(tmp_path: Path) -> None:
    """编号相同开球不齐（改期/回收残行）：宁缺勿错不补。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(
        store, code="周六105", kickoff_utc="2026-09-26T13:00:00+00:00"
    )  # 北京 21:00 ≠ bf 20:00
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if request.url.path == "/bfdata_ut.js":
            return httpx.Response(200, content=BFDATA_JS)
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _ = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        now_utc,
        settings=settings,
    )
    assert stats.gap_filled == 0


def test_gap_fill_no_waiting_no_fetch(tmp_path: Path) -> None:
    """无等源T 场：bfdata 零请求（与 _entry 同口径的空耗纪律）。"""
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        fetched.append(path)
        if path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if path == "/bfdata_ut.js":
            return httpx.Response(200, content=BFDATA_JS)
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _ = _run(
        tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), now_utc
    )
    assert stats.gap_waiting == 0
    assert "/bfdata_ut.js" not in fetched


def test_gap_fill_bfdata_face_miss_accounted(tmp_path: Path) -> None:
    """correctness F2：有等待场而 bfdata 200 伪体（零编码行）——面级缺账
    进 failed，不静默归零（票 03 惯例对偶）。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(store, code="周六105", kickoff_utc="2026-09-26T12:00:00+00:00")
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if request.url.path == "/bfdata_ut.js":
            return httpx.Response(200, content=b"<html>blocked</html>")
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, _ = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        now_utc,
        settings=settings,
    )
    assert stats.gap_waiting == 1
    assert "零编码行" in stats.failed["gap_fill"]
    assert stats.gap_filled == 0


def test_jc_code_column_migration(tmp_path: Path) -> None:
    """票 05 迁移幂等：老 checkpoint 库（jc 表无 code 列）重开自补列。"""
    import sqlite3

    root = tmp_path / "corpus"
    store = CorpusStore(root)
    store.ensure_tree()  # 建库（checkpoint 表惰性建，先显式落树）
    store.close()
    conn = sqlite3.connect(root / "checkpoint.db")
    conn.execute("DROP TABLE jc_shift_matches")
    conn.execute(
        """
        CREATE TABLE jc_shift_matches (
            match_id TEXT PRIMARY KEY, league TEXT NOT NULL DEFAULT '',
            home TEXT NOT NULL DEFAULT '', away TEXT NOT NULL DEFAULT '',
            kickoff_utc TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT,
            beats INTEGER NOT NULL DEFAULT 0, finalized INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    conn.close()
    reopened = CorpusStore(root)  # 重开：_create_checkpoint_tables 幂等补列
    _seed_jc_row(reopened, code="周六105", kickoff_utc="2026-09-26T12:00:00+00:00")
    rows = reopened.jc_shift_matches()
    assert rows["2041105"]["code"] == "周六105"  # type: ignore[index]
    reopened.close()


def test_gap_fill_out_of_scope_league_still_fills(tmp_path: Path) -> None:
    """票 05 验收语义更新钉死：原"范围外"桶被补缺取代——韩职类 JC 场
    同样走编号直连补链（建档 in_scope=0 与 Ba_Soccer 范围外场同待遇），
    不再按联赛豁免。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    store.upsert_jc_shift_match(
        {
            "match_id": "2041999",
            "league": "韩K",
            "home": "蔚山",
            "away": "全北",
            "kickoff_utc": "2026-09-26T12:00:00+00:00",
            "beats": 0,
            "finalized": 0,
            "code": "周六105",
        }
    )
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/basid/BaSID.js":
            return httpx.Response(200, content=SAMPLE_BASID)
        if path == "/bfdata_ut.js":
            return httpx.Response(200, content=BFDATA_JS)
        if path.startswith("/odds/4004444"):
            return httpx.Response(
                200, content=_odds_js("4004444", "韩K联", "2026,8,26,12,00,00")
            )
        return httpx.Response(200, content=_multi_book_page("换页"))

    now_utc = datetime(2026, 9, 26, 2, 30, tzinfo=UTC)
    stats, store = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        now_utc,
        settings=settings,
    )
    assert stats.gap_filled == 1
    assert "4004444" in store.shift_matches()


# —— 票 03 批 C：数据面稳定（C8 cached-@open 补 bronze / C5 拍后钩子）——


def _open_bronze_rows(store: CorpusStore, sid: str) -> list[dict[str, object]]:
    """该 sid 回指 @open 拍键工件的 bronze 行（补追加验收口径）。"""
    key = f"{sid}@open"
    sha = store.raw_sha(srct.SRCT_PROVIDER, srct.ODDS_DATASET, key)
    return [
        row
        for row in store.read_bronze(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
        if str(row["sid"]) == sid and row.get("raw_sha") == sha
    ]


def test_cached_open_beat_repairs_missing_bronze(tmp_path: Path) -> None:
    """C8：@open raw 已落而 bronze 缺（ingest_raw→append 夹缝崩溃窗）→
    cached 路径零重抓重解析补追加；fresh 场照常拍。"""
    settings = _settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    # 崩溃窗形状：FAR 的 @open raw 在、无 bronze、无建档行
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        f"{SID_FAR}@open",
        _ODDS_ROUTES[SID_FAR],
        ext=".js",
    )
    store.close()

    # 12:30 京：无 am/pm 槽、无临场窗——FAR 的唯一 bronze 行只能是补追加
    now_utc = datetime(2026, 9, 26, 4, 30, tzinfo=UTC)
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.bronze_repaired == 1
    assert stats.daily_beats == 0
    assert stats.raw_new == 2  # 仅 NEAR/OUT 开售拍；FAR 的 @open 不重抓
    assert stats.requests == 1 + 2  # 入口 + 两新开售拍
    assert stats.open_beats == 3
    rows = _open_bronze_rows(store, SID_FAR)
    assert len(rows) == 1  # 补追加恰好一行、raw_sha 回指 @open 工件
    # 建档照常回补（cached 路径既有语义）
    assert store.shift_matches()[SID_FAR]["league"] == "英超"
    store.close()


def test_cached_open_beat_with_bronze_present_not_touched(tmp_path: Path) -> None:
    """C8：@open raw+bronze 俱在（仅建档行缺）→ 补判定不动 bronze、零修复。"""
    settings = _settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        f"{SID_FAR}@open",
        _ODDS_ROUTES[SID_FAR],
        ext=".js",
    )
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.ODDS_DATASET,
                "sid": SID_FAR,
                "fetched_at": "2026-09-26T01:00:00+00:00",
                "parser_version": srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
                "raw_sha": store.raw_sha(
                    srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{SID_FAR}@open"
                ),
                "payload": srct.parse_odds_page(_ODDS_ROUTES[SID_FAR]),
            }
        ],
    )
    store.close()

    # 12:30 京：无日拍——bronze 若被动过必是补判定，恰一行原样在
    now_utc = datetime(2026, 9, 26, 4, 30, tzinfo=UTC)
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.bronze_repaired == 0
    assert len(_open_bronze_rows(store, SID_FAR)) == 1  # 不重复追加
    assert store.shift_matches()[SID_FAR]["beats"] == 1  # 仅开售拍建档
    store.close()


def test_post_beat_hooks_swallow_torn_gzip_eoferror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C5：拍后收尾钩子捕获集含 EOFError——撕裂 gzip member 只降级该面，
    拍班本体成功返回（否则 remat 全量 3h 白跑外整班 run 失败）。"""
    from goalx_backend import tasks

    monkeypatch.setattr(
        tasks.srct_shift, "run_shift", lambda *a, **k: srct_shift.ShiftStats()
    )

    def _torn(*_a: object, **_k: object) -> dict[str, object]:
        raise EOFError("Compressed file ended before the end-of-stream marker")

    def _torn_remat(*_a: object, **kwargs: object) -> dict[str, object]:
        assert kwargs.get("allow_full") is False
        raise EOFError("Compressed file ended before the end-of-stream marker")

    monkeypatch.setattr(tasks, "mapping_sync", _torn)
    monkeypatch.setattr(tasks, "srct_remat_run", _torn_remat)
    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
    )
    payload = tasks.srct_shift_run(no_window=True, settings=settings, client=_client())
    assert "degraded" in payload["mapping_sync"]
    assert "degraded" in payload["remat"]
    assert payload["raw_new"] == 0  # 拍班本体（monkeypatch 空转）照常返回


def test_open_bronze_repair_after_match_row_upsert(tmp_path: Path) -> None:
    """C8 correctness F3：建档行已在而 @open bronze 缺（upsert→append 夹缝
    崩溃窗）→ 补判仍触发——被推迟/越线场再无后续拍可救。"""
    settings = _settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    # 崩溃窗形状：@open raw 在、无 bronze、建档行已提交（fresh 路径 upsert
    # 后 append 前被杀）
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        f"{SID_FAR}@open",
        _ODDS_ROUTES[SID_FAR],
        ext=".js",
    )
    store.upsert_shift_match(
        {
            "sid": SID_FAR,
            "league": "英超",
            "home": "主队",
            "away": "客队",
            "kickoff_utc": _KICKOFF_FAR.isoformat(),
            "in_scope": 1,
            "beats": 1,
            "last_beat_at": "2026-09-26T01:00:00+00:00",
        }
    )
    store.close()

    now_utc = datetime(2026, 9, 26, 4, 30, tzinfo=UTC)  # 无日拍槽：归因唯一
    stats, store = _run(tmp_path, _client(), now_utc)
    assert stats.bronze_repaired == 1
    assert stats.open_beats == 2  # FAR 已建档不吃开售拍
    assert stats.requests == 1 + 2  # 入口 + NEAR/OUT
    assert len(_open_bronze_rows(store, SID_FAR)) == 1
    store.close()


def test_open_bronze_repair_defers_on_torn_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C5 correctness F1：补判的 bronze 无锁读撞撕裂 member → 推迟到下轮
    不炸拍班（补判自身不许复活 C5 死法）。"""
    settings = _settings(tmp_path)
    store = CorpusStore(settings.corpus_root)
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        f"{SID_FAR}@open",
        _ODDS_ROUTES[SID_FAR],
        ext=".js",
    )
    store.close()

    def _torn(*_args: object, **_kwargs: object) -> set[str]:
        raise EOFError("Compressed file ended before the end-of-stream marker")

    monkeypatch.setattr(CorpusStore, "bronze_sids", _torn)
    now_utc = datetime(2026, 9, 26, 4, 30, tzinfo=UTC)
    stats, store = _run(tmp_path, _client(), now_utc)  # 不上抛即验收
    assert stats.bronze_repaired == 0  # 补判推迟
    assert stats.stopped is None  # 拍班本体完整跑完
    monkeypatch.undo()  # 下轮（撕裂窗过去）：cached 路径补判自愈
    stats2, store2 = _run(tmp_path, _client(), now_utc)
    assert stats2.bronze_repaired == 1
    assert len(_open_bronze_rows(store2, SID_FAR)) == 1
    store.close()
    store2.close()


# —— 范围重评（范围标签修正后既有 in_scope=0 行重判）+ 补写 bronze 的抓取时刻 ——

# 瑞超的源页原标签：2026-11-26 前不在范围 → 开售拍首见即定 in_scope=0
_SWEDISH = "瑞典超"
_SEEN_AT = "2026-11-20T10:00:00+00:00"  # 开售拍原抓取时刻（建档期冻结钟）
# 完场已久（不在任何当期班页里）
_PAST_KICKOFF = datetime(2026, 9, 20, 11, 30, tzinfo=UTC).isoformat()
_RECLASS_SID = "9300001"


def _seed_out_of_scope(
    store: CorpusStore, sid: str, *, league: str, open_raw: bytes | None
) -> None:
    """种一行 in_scope=0 建档（可选在档 @open raw）——首见即定范围的存量形态。"""
    if open_raw is not None:
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{sid}@open", open_raw, ext=".js"
        )
    store.upsert_shift_match(
        {
            "sid": sid,
            "league": league,
            "home": "主队",
            "away": "客队",
            "kickoff_utc": _PAST_KICKOFF,
            "in_scope": 0,
            "beats": 1,
            "last_beat_at": _SEEN_AT,
        }
    )


def _odds_bronze(store: CorpusStore) -> list[tuple[str, str]]:
    """odds_1x2d bronze 行 (sid, fetched_at) 序（文件序=追加序）。"""
    return [
        (str(r["sid"]), str(r["fetched_at"]))
        for r in store.read_bronze(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
    ]


def test_reclassify_scope_flips_rows_and_backfills_open_bronze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """范围重评：in_scope=0 且 league 现可解析的行改写 in_scope=1（既有列
    保留）并补 @open bronze（fetched_at=台账原抓取时刻，不盖重评时钟）；
    不可解析的行不动；raw 不在台账只改行不补；sid 已有 bronze 行（如夜班
    收口行）不追加——后行胜出下再补一行开盘页会把收口行挤出最新视图。
    二次调用零动作。"""
    store = CorpusStore(_settings(tmp_path).corpus_root)
    page = _odds_js("9300001", _SWEDISH, "2026,09-1,20,11,30,00")
    final = _odds_js("9300004", _SWEDISH, "2026,09-1,20,11,30,00")
    with monkeypatch.context() as seeded:
        seeded.setattr(corpus_store, "utc_now_iso", lambda: _SEEN_AT)
        _seed_out_of_scope(store, "9300001", league=_SWEDISH, open_raw=page)
        _seed_out_of_scope(store, "9300002", league="墨西联", open_raw=page)
        _seed_out_of_scope(store, "9300003", league=_SWEDISH, open_raw=None)
        _seed_out_of_scope(store, "9300004", league=_SWEDISH, open_raw=page)
        # 9300004 已被夜班收口（裸 sid bronze 行在）
        store.ingest_raw(
            srct.SRCT_PROVIDER, srct.ODDS_DATASET, "9300004", final, ext=".js"
        )
        store.append_bronze(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            [
                {
                    "provider": srct.SRCT_PROVIDER,
                    "dataset": srct.ODDS_DATASET,
                    "sid": "9300004",
                    "fetched_at": "2026-11-21T10:00:00+00:00",
                    "parser_version": srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
                    "raw_sha": store.raw_sha(
                        srct.SRCT_PROVIDER, srct.ODDS_DATASET, "9300004"
                    ),
                    "payload": srct.parse_odds_page(final),
                }
            ],
        )
    before = store.shift_matches()

    stats = srct_shift.ShiftStats()
    result = srct_shift.reclassify_scope(store, stats)
    assert result == srct_shift.ScopeReclass(
        reclassified=3, bronze_backfilled=1, raw_missing=1
    )
    assert stats.bronze_repaired == 1
    rows = store.shift_matches()
    assert rows["9300002"] == before["9300002"]  # 标签不可解析：整行原样
    assert rows["9300002"]["in_scope"] == 0
    for sid in ("9300001", "9300003", "9300004"):
        assert rows[sid]["in_scope"] == 1
        assert rows[sid]["first_seen_at"] == _SEEN_AT
        assert rows[sid]["beats"] == 1
        assert rows[sid]["last_beat_at"] == _SEEN_AT
        assert rows[sid]["kickoff_utc"] == _PAST_KICKOFF
    # bronze：只补 9300001 的 @open 行（时刻=台账原抓取时刻）；9300004 的
    # 收口行不被开盘页盖过；9300002/9300003 无行
    assert _odds_bronze(store) == [
        ("9300004", "2026-11-21T10:00:00+00:00"),
        ("9300001", _SEEN_AT),
    ]
    appended = store.read_bronze(srct.SRCT_PROVIDER, srct.ODDS_DATASET)[-1]
    assert appended["raw_sha"] == store.raw_sha(
        srct.SRCT_PROVIDER, srct.ODDS_DATASET, "9300001@open"
    )
    # 二次调用零动作（一条 WHERE in_scope=0 查询 + 标签判定）
    snapshot = _odds_bronze(store)
    again = srct_shift.reclassify_scope(store, srct_shift.ShiftStats())
    assert again == srct_shift.ScopeReclass(
        reclassified=0, bronze_backfilled=0, raw_missing=0
    )
    assert _odds_bronze(store) == snapshot
    store.close()


def test_run_shift_reclassifies_finished_row_off_entry_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每拍入口调用：完场后已不在当期班页的存量行也救回（零网络），首拍
    付全量并在 stats 留痕；次拍空扫零动作。"""
    store = CorpusStore(_settings(tmp_path).corpus_root)
    page = _odds_js(_RECLASS_SID, _SWEDISH, "2026,09-1,20,11,30,00")
    with monkeypatch.context() as seeded:
        seeded.setattr(corpus_store, "utc_now_iso", lambda: _SEEN_AT)
        _seed_out_of_scope(store, _RECLASS_SID, league=_SWEDISH, open_raw=page)
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";var Ba_Basket="999";')
        return httpx.Response(500, text="no-route")

    now_utc = datetime(2026, 11, 29, 4, 30, tzinfo=UTC)
    stats, store = _run(
        tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), now_utc
    )
    assert (stats.scope_reclassified, stats.scope_bronze_backfilled) == (1, 1)
    assert stats.requests == 1  # 只剩入口清单：重评零网络
    assert not [k for k in stats.failed if _RECLASS_SID in k]  # 重评无失败留痕
    assert store.shift_matches()[_RECLASS_SID]["in_scope"] == 1
    assert _odds_bronze(store) == [(_RECLASS_SID, _SEEN_AT)]
    stats2, _ = _run(
        tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), now_utc
    )
    assert (stats2.scope_reclassified, stats2.scope_bronze_backfilled) == (0, 0)
    assert stats2.bronze_repaired == 0
    store.close()


def test_reclassify_scope_defers_on_torn_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """读档故障（无锁读撞撕裂 member）：行留 in_scope=0 留待下拍——先补
    bronze 后改行的次序不破，不炸；故障窗过去后重评自愈。"""
    store = CorpusStore(_settings(tmp_path).corpus_root)
    page = _odds_js(_RECLASS_SID, _SWEDISH, "2026,09-1,20,11,30,00")
    with monkeypatch.context() as seeded:
        seeded.setattr(corpus_store, "utc_now_iso", lambda: _SEEN_AT)
        _seed_out_of_scope(store, _RECLASS_SID, league=_SWEDISH, open_raw=page)

    def _torn(*_args: object, **_kwargs: object) -> set[str]:
        raise EOFError("Compressed file ended before the end-of-stream marker")

    monkeypatch.setattr(CorpusStore, "bronze_sids", _torn)
    stats = srct_shift.ShiftStats()
    assert srct_shift.reclassify_scope(store, stats) == srct_shift.ScopeReclass(0, 0, 0)
    assert store.shift_matches()[_RECLASS_SID]["in_scope"] == 0
    monkeypatch.undo()
    stats2 = srct_shift.ShiftStats()
    result = srct_shift.reclassify_scope(store, stats2)
    assert (result.reclassified, result.bronze_backfilled) == (1, 1)
    assert _odds_bronze(store) == [(_RECLASS_SID, _SEEN_AT)]
    store.close()


def test_night_window_closed_skips_scope_reclass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """夜窗让位：窗口内整班不跑，范围重评同样不写库（08:00 后首拍再做）。"""
    store = CorpusStore(_settings(tmp_path).corpus_root)
    page = _odds_js(_RECLASS_SID, _SWEDISH, "2026,09-1,20,11,30,00")
    with monkeypatch.context() as seeded:
        seeded.setattr(corpus_store, "utc_now_iso", lambda: _SEEN_AT)
        _seed_out_of_scope(store, _RECLASS_SID, league=_SWEDISH, open_raw=page)
    store.close()
    now_utc = datetime(2026, 11, 28, 18, 0, tzinfo=UTC)  # 29 日 02:00 京
    stats, store = _run(tmp_path, _client(), now_utc, enforce_window=True)
    assert stats.stopped == "window_closed"
    assert stats.scope_reclassified == 0
    assert store.shift_matches()[_RECLASS_SID]["in_scope"] == 0
    assert _odds_bronze(store) == []
    store.close()


def test_beat_bronze_timestamp_fresh_now_repair_ledger_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """补写 bronze 的抓取时刻：raw 在而 bronze 缺的补写行 fetched_at=台账原
    抓取时刻（页是开售拍当时看到的——as-of 重放/观测时刻不错档）；真正
    新抓的拍仍取当前时钟。"""
    store = CorpusStore(_settings(tmp_path).corpus_root)
    with monkeypatch.context() as seeded:
        seeded.setattr(corpus_store, "utc_now_iso", lambda: _SEEN_AT)
        store.ingest_raw(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            f"{SID_FAR}@open",
            _ODDS_ROUTES[SID_FAR],
            ext=".js",
        )
    store.close()
    run_start = datetime.now(UTC).replace(microsecond=0)
    now_utc = datetime(2026, 9, 26, 4, 30, tzinfo=UTC)  # 12:30 京：无日拍槽
    stats, store = _run(tmp_path, _client(), now_utc)
    run_end = datetime.now(UTC)
    assert stats.bronze_repaired == 1  # FAR 走 C8 补判
    repaired = _open_bronze_rows(store, SID_FAR)
    assert [str(r["fetched_at"]) for r in repaired] == [_SEEN_AT]
    assert repaired[0]["fetched_at"] == store.raw_fetched_at(
        srct.SRCT_PROVIDER, srct.ODDS_DATASET, f"{SID_FAR}@open"
    )
    # 新抓拍（NEAR 本拍首见的开售拍）：行时刻落在本次运行窗内（非台账冻结钟）
    for _sid, fetched_at in _odds_bronze(store):
        if _sid == SID_FAR:
            continue
        assert run_start <= datetime.fromisoformat(fetched_at) <= run_end
    store.close()


def test_gap_fill_valid_zero_coded_matches_no_error(tmp_path: Path) -> None:
    """规则 R1 相邻边界 A：合法非竞彩响应（总场次>0，编码场=0）不判故障。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(store, code="周四001", kickoff_utc="2026-12-24T12:00:00+00:00")
    store.close()

    non_coded_js = (
        'var A=Array(2);var matchdate="12月24日";'
        'A[1]="5001111^#FF6699^土甲^土甲^^主队A^主队A^^客队A^客队A^^20:00^2026,11,24,20,00,00^0^0^0^^^0^0^0";'
        'A[2]="5002222^#006665^埃及超^埃及超^^主队B^主队B^^客队B^客队B^^21:00^2026,11,24,21,00,00^0^0^0^^^0^0^0"'
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";')
        if request.url.path == "/bfdata_ut.js":
            return httpx.Response(200, content=non_coded_js)
        return httpx.Response(500, text="no-route")

    stats, _ = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        datetime(2026, 12, 24, 1, 0, tzinfo=UTC),
        settings=settings,
    )
    assert "gap_fill" not in stats.failed
    assert stats.gap_status == "valid_zero_coded_matches(total=2, coded=0)"


def test_gap_fill_invalid_payload_marks_failed(tmp_path: Path) -> None:
    """规则 R1 相邻边界 A：结构损坏或总场次=0 的响应判 source_payload_invalid。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(store, code="周四001", kickoff_utc="2026-12-24T12:00:00+00:00")
    store.close()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";')
        if request.url.path == "/bfdata_ut.js":
            return httpx.Response(200, content=b"var A=Array(0);")
        return httpx.Response(500, text="no-route")

    stats, _ = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        datetime(2026, 12, 24, 1, 0, tzinfo=UTC),
        settings=settings,
    )
    assert stats.gap_status == "source_payload_invalid"
    assert "source_payload_invalid" in stats.failed["gap_fill"]


def test_gap_fill_truncated_tail_marks_source_payload_invalid(tmp_path: Path) -> None:
    """回归：前几行合法但尾部截断的 HTTP 200 必须判 source_payload_invalid。"""
    settings = _settings(tmp_path).model_copy(
        update={"srct_bfdata_url": "https://srct.test/bfdata_ut.js"}
    )
    store = CorpusStore(settings.corpus_root)
    _seed_jc_row(store, code="周四001", kickoff_utc="2026-12-24T12:00:00+00:00")
    store.close()

    truncated_js = (
        'var A=Array(159);var matchdate="12月24日";'
        'A[1]="5001111^#FF6699^土甲^土甲^^主A^主A^^客A^客A^^20:00^2026,11,24,20,00,00^0^0^0^^^0^0^0";'
        'A[2]="5002222^trunc'
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/basid/BaSID.js":
            return httpx.Response(200, content=b'var Ba_Soccer="";')
        if request.url.path == "/bfdata_ut.js":
            return httpx.Response(200, content=truncated_js)
        return httpx.Response(500, text="no-route")

    stats, _ = _run(
        tmp_path,
        httpx.Client(transport=httpx.MockTransport(handler)),
        datetime(2026, 12, 24, 1, 0, tzinfo=UTC),
        settings=settings,
    )
    assert stats.gap_status == "source_payload_invalid"
    assert "source_payload_invalid" in stats.failed["gap_fill"]


def test_srct_shift_post_beat_runs_in_isolated_child_and_degrades_on_broken_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default post-beat runs via spawn child and degrades on BrokenProcessPool."""
    from concurrent.futures.process import BrokenProcessPool

    from goalx_backend import tasks

    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "research.db",
    )
    monkeypatch.setattr(
        tasks.srct_shift, "run_shift", lambda *a, **k: srct_shift.ShiftStats()
    )

    child_calls: list[tuple[object, Settings]] = []

    def _fake_child(fn: object, cfg: Settings) -> dict[str, object]:
        child_calls.append((fn, cfg))
        return {
            "mapping_sync": {"linked": 2},
            "remat": {"mode": "skip"},
        }

    monkeypatch.setattr(tasks, "_run_segment_in_child", _fake_child)
    payload = tasks.srct_shift_run(no_window=True, settings=settings, client=_client())
    assert len(child_calls) == 1
    assert child_calls[0][0] is tasks._srct_shift_post_beat_worker
    assert payload["mapping_sync"] == {"linked": 2}
    assert payload["remat"] == {"mode": "skip"}

    def _broken_child(_fn: object, _cfg: Settings) -> dict[str, object]:
        raise BrokenProcessPool("child killed")

    monkeypatch.setattr(tasks, "_run_segment_in_child", _broken_child)
    degraded = tasks.srct_shift_run(no_window=True, settings=settings, client=_client())
    assert "post_beat_child_lost" in str(degraded["mapping_sync"]["degraded"])
    assert "post_beat_child_lost" in str(degraded["remat"]["degraded"])

    # Direct worker invocation returns both keys on I/O/EOF errors.
    def _boom_map(*, settings: Settings) -> dict[str, object]:
        assert settings is settings_arg
        raise OSError("torn gzip")

    def _boom_remat(*, allow_full: bool, settings: Settings) -> dict[str, object]:
        assert allow_full is False
        assert settings is settings_arg
        raise EOFError("eof")

    settings_arg = settings
    monkeypatch.setattr(tasks, "mapping_sync", _boom_map)
    monkeypatch.setattr(tasks, "srct_remat_run", _boom_remat)
    worker_out = tasks._srct_shift_post_beat_worker(settings_arg)
    assert "torn gzip" in str(worker_out["mapping_sync"]["degraded"])
    assert "eof" in str(worker_out["remat"]["degraded"])
