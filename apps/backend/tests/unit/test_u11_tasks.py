"""U11 周拍/季度轻扫任务与晨检项测试（edge-deep 票 13，E-49）。

任务面（tasks.lottery_ann_weekly / tasks.quarterly_light_sweep）：守卫、
三件套接线（overround+league-mix 落 observations、爬拍落语料树）、
bronze 缺席诚实降级；晨检项 28/29 三态（黄态勿虚警）。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import jc_overround, league_mix

NOW = datetime(2026, 11, 17, 1, 30, tzinfo=UTC)  # 周二 09:30 北京（周拍时刻）

TTG_PRICES = ("100.0", "20.00", "8.75", "5.65", "4.60", "4.75", "5.80", "3.95")


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        observations_dir=tmp_path / "observations",
    )


def _payload(day: str, *, had: tuple[str, str, str]) -> dict[str, Any]:
    return {
        "oddsHistory": {
            "hadList": [
                {
                    "updateDate": day,
                    "updateTime": "22:00:00",
                    "h": had[0],
                    "d": had[1],
                    "a": had[2],
                }
            ],
            "ttgList": [
                {
                    "updateDate": day,
                    "updateTime": "22:00:00",
                    **dict(zip([f"s{i}" for i in range(8)], TTG_PRICES, strict=True)),
                }
            ],
        },
        "sectionsNo999": "3:0",
    }


def _stable_payloads() -> list[dict[str, Any]]:
    return [
        _payload(f"2026-11-{10 + i:02d}", had=("2.2", "3.5", "3.4")) for i in range(4)
    ] + [_payload(f"2026-07-{10 + i:02d}", had=("2.2", "3.5", "3.4")) for i in range(4)]


def _seed_scope_fixtures(db: sqlite3.Connection, *, n: int = 10) -> None:
    """league-mix 供给：窗/基期同构成（英超）。"""

    def kick(month_day: str) -> str:
        naive = datetime.fromisoformat(f"2026-{month_day}T20:00:00")
        return naive.replace(tzinfo=fx_store.CST).astimezone(UTC).isoformat()

    comp = fx_store.upsert_competition(db, "英超")
    for i in range(n):
        for month_day, tag in ((f"09-1{i}", "w"), (f"05-1{i}", "b")):
            home = fx_store.upsert_team(db, f"{tag}主{i}")
            away = fx_store.upsert_team(db, f"{tag}客{i}")
            kickoff = kick(month_day)
            fid = fx_store.upsert_fixture(db, comp, kickoff, home, away)
            db.execute(
                "INSERT INTO match_codes (fixture_id, kind, business_date, code)"
                " VALUES (?, 'jingcai', ?, ?)",
                (fid, kickoff[:10], f"{tag}{i}"),
            )
    db.commit()


INDEX_HTML = """<html><body><ul class="list-unstyled">
<li class="clearfix"><div class="float-left">
<a href="/xxgk/tzggz/20261111/10056554.html">即开型体育彩票公告</a>
</div><div class="float-right color-999">(2026-11-11)</div></li>
</ul></body></html>"""
ZCTZ_HTML = """<html><body><ul>
<li class="clearfix"><p>
<a href="/xxgk/tzgg/zctz/20261110/10056529.html">竞猜场次安排通知</a></p>
<span class="news-date fs-12">(2026-11-10)</span></li>
</ul></body></html>"""


def _mock_client() -> httpx.Client:
    pages = {
        "https://www.lottery.gov.cn/xxgk/tzgg/index.html": INDEX_HTML,
        "https://www.lottery.gov.cn/xxgk/tzgg/zctz/": ZCTZ_HTML,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=pages[str(request.url)].encode(), request=request
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def small_floors(monkeypatch: pytest.MonkeyPatch) -> None:
    """任务链路地板压小（生产常量 100 由各模块测试钉死；此处测接线非判据）。"""
    monkeypatch.setattr(jc_overround, "MIN_N", 3)
    monkeypatch.setattr(league_mix, "MIN_N", 5)


def _migrated(settings: Settings) -> None:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(settings.db_path)
    try:
        migrate(conn)
    finally:
        conn.close()


# ---- tasks.lottery_ann_weekly ----


def test_lottery_ann_weekly_guards(tmp_path: Path) -> None:
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    with pytest.raises(FileNotFoundError, match="运行面库"):
        tasks.lottery_ann_weekly(settings=settings)
    _migrated(settings)
    with pytest.raises(ValueError, match="成对"):
        tasks.lottery_ann_weekly(iso_year=2026, settings=settings)


def test_lottery_ann_weekly_full_wiring(tmp_path: Path, small_floors: None) -> None:
    """三件套：overround/league-mix 落 observations、爬拍落语料树 raw+拍行。"""
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    _migrated(settings)
    conn = connect(settings.db_path)
    try:
        _seed_scope_fixtures(conn)
    finally:
        conn.close()
    result = tasks.lottery_ann_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=NOW,
        client=_mock_client(),
        payloads=_stable_payloads(),
    )
    assert result["face"] == "lottery-ann-weekly"
    assert result["window_key"] == "2026-W46"
    assert result["overround"]["status"] == jc_overround.STATUS_OK
    assert result["league_mix"]["status"] == league_mix.STATUS_OK
    assert result["crawl"]["status"] == "ok"
    assert result["crawl"]["requests"] == 2
    conn = connect(settings.db_path)
    try:
        scanners = {
            str(row[0])
            for row in conn.execute(
                "SELECT DISTINCT scanner FROM edge_observations"
            ).fetchall()
        }
    finally:
        conn.close()
    assert {"jc-overround", "league-mix"} <= scanners
    store = CorpusStore(settings.corpus_root)
    try:
        beats = store.lottery_gov_beats()
        assert len(beats) == 1
        assert beats[0]["status"] == "ok"
    finally:
        store.close()


def test_lottery_ann_weekly_bronze_missing_degrades_overround(
    tmp_path: Path, small_floors: None
) -> None:
    """bronze 缺席：overround=insufficient+成因注记；league-mix/爬拍照跑。"""
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    _migrated(settings)
    conn = connect(settings.db_path)
    try:
        _seed_scope_fixtures(conn)
    finally:
        conn.close()
    result = tasks.lottery_ann_weekly(
        iso_year=2026,
        iso_week=46,
        settings=settings,
        now=NOW,
        client=_mock_client(),
    )
    assert result["overround"]["status"] == jc_overround.STATUS_INSUFFICIENT
    assert "不可读" in str(result["overround"]["note"])
    assert result["league_mix"]["status"] == league_mix.STATUS_OK
    assert result["crawl"]["status"] == "ok"


def test_lottery_ann_weekly_crawl_failure_does_not_kill_readings(
    tmp_path: Path, small_floors: None
) -> None:
    """爬拍失败：读数已落 observations；拍行 http_failure 留痕（诚实停）。"""
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    _migrated(settings)
    conn = connect(settings.db_path)
    try:
        _seed_scope_fixtures(conn)
    finally:
        conn.close()

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("TLS 指纹断连（前科归因）")

    with httpx.Client(transport=httpx.MockTransport(broken)) as client:
        result = tasks.lottery_ann_weekly(
            iso_year=2026,
            iso_week=46,
            settings=settings,
            now=NOW,
            client=client,
            payloads=_stable_payloads(),
        )
    assert result["overround"]["status"] == jc_overround.STATUS_OK
    assert result["crawl"]["status"] == "http_failure"
    store = CorpusStore(settings.corpus_root)
    try:
        assert store.lottery_gov_beats()[0]["status"] == "http_failure"
    finally:
        store.close()


# ---- tasks.quarterly_light_sweep ----


def test_quarterly_light_sweep_records_four_signals(tmp_path: Path) -> None:
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    _migrated(settings)
    result = tasks.quarterly_light_sweep(
        settings=settings, now=datetime(2026, 11, 1, 1, 30, tzinfo=UTC)
    )
    assert result["face"] == "quarterly-sweep"
    assert result["period"] == "2026Q4"
    names = [signal["name"] for signal in result["signals"]]
    assert {"odds_psi", "jc_rules", "league_mix", "quarterly_sweep"} <= set(names)
    conn = connect(settings.db_path)
    try:
        rows = conn.execute(
            "SELECT signal, period FROM rescan_signal_events WHERE period='2026Q4'"
        ).fetchall()
    finally:
        conn.close()
    recorded = {str(row[0]) for row in rows}
    assert {"odds_psi", "jc_rules", "league_mix", "quarterly_sweep"} <= recorded
    assert "l3l4_timer" not in recorded  # timer 是读数不落账
    # 幂等：同季重跑 UNIQUE 吸收
    tasks.quarterly_light_sweep(
        settings=settings, now=datetime(2026, 11, 20, 1, 30, tzinfo=UTC)
    )
    conn = connect(settings.db_path)
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM rescan_signal_events WHERE period='2026Q4'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == len(recorded)


def test_quarterly_light_sweep_period_boundary_beijing(tmp_path: Path) -> None:
    """period 键按北京墙钟（UTC 12-31 16:30+ = 次年 1 月 1 日 → Q1）。"""
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    _migrated(settings)
    result = tasks.quarterly_light_sweep(
        settings=settings, now=datetime(2026, 12, 31, 16, 30, tzinfo=UTC)
    )
    assert result["period"] == "2027Q1"


def test_quarterly_light_sweep_guard(tmp_path: Path) -> None:
    from goalx_backend import tasks

    settings = _settings(tmp_path)
    with pytest.raises(FileNotFoundError, match="运行面库"):
        tasks.quarterly_light_sweep(settings=settings)


# ---- 晨检项 28/29 ----


def test_check_lottery_gov_beats_lifecycle(tmp_path: Path) -> None:
    from goalx_backend.data.ingest import lottery_gov
    from goalx_backend.morning_check import check_lottery_gov_beats

    store = CorpusStore(_settings(tmp_path).corpus_root)
    store.ensure_tree()
    # 未开拍：部署前合法态绿面（news_pit 先例——不绿冒充，但非故障）
    item = check_lottery_gov_beats(store, now=NOW)
    assert item.status == "ok"
    assert "未开拍" in item.detail
    with _mock_client() as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=NOW,
            sleeper=lambda _: None,
            # observed_at 钉注入钟：默认真实墙钟与固定假钟 now 混用会让
            # >8 天缺周线随真实日期漂移（2026-11-22 起永久红）
            clock=NOW.isoformat,
        )
    item = check_lottery_gov_beats(store, now=NOW)
    assert item.status == "ok"
    assert "新 2" in item.detail
    # 缺周：>8 天黄
    stale = check_lottery_gov_beats(
        store, now=datetime(2026, 11, 30, 1, 30, tzinfo=UTC)
    )
    assert stale.status == "degraded"
    assert "缺周" in stale.detail

    # 失败拍：黄 + 前科归因注记
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("断连")

    with httpx.Client(transport=httpx.MockTransport(broken)) as client:
        broken_at = datetime(2026, 12, 1, 1, 30, tzinfo=UTC)
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=broken_at,
            sleeper=lambda _: None,
            clock=broken_at.isoformat,  # observed_at 钉注入钟（同上）
        )
    failed = check_lottery_gov_beats(
        store, now=datetime(2026, 12, 1, 1, 35, tzinfo=UTC)
    )
    assert failed.status == "degraded"
    assert "http_failure" in failed.detail
    store.close()


def test_check_lottery_gov_beats_cause_split(tmp_path: Path) -> None:
    """项 28 成因分立（corr-F4/F2）：cap 停走=安全阀（非出网失败归因）；
    empty_parse=页面结构漂移/WAF 软封禁疑似（人查 raw）。"""
    from goalx_backend.data.ingest import lottery_gov
    from goalx_backend.morning_check import check_lottery_gov_beats

    store = CorpusStore(_settings(tmp_path).corpus_root)
    store.ensure_tree()
    # cap 拍（request_cap=1 只拍首页）→ 黄 + 安全阀成因、不带 TLS/WAF 字样
    with _mock_client() as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=NOW,
            request_cap=1,
            sleeper=lambda _: None,
            clock=NOW.isoformat,  # observed_at 钉注入钟（勿混真实墙钟）
        )
    item = check_lottery_gov_beats(store, now=NOW)
    assert item.status == "degraded"
    assert "安全阀" in item.detail
    assert "TLS" not in item.detail
    assert "WAF" not in item.detail
    # 次周 200+无详情锚页（WAF 挑战页形态）→ empty_parse 黄显
    challenge = "<html><body>访问验证：请完成人机验证后继续。</body></html>"

    def challenge_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=challenge.encode(), request=request)

    with httpx.Client(transport=httpx.MockTransport(challenge_handler)) as client:
        challenge_at = datetime(2026, 11, 24, 1, 30, tzinfo=UTC)
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=challenge_at,
            sleeper=lambda _: None,
            clock=challenge_at.isoformat,  # observed_at 钉注入钟（同上）
        )
    item = check_lottery_gov_beats(store, now=datetime(2026, 11, 24, 1, 35, tzinfo=UTC))
    assert item.status == "degraded"
    assert "empty_parse" in item.detail
    assert "人查 raw" in item.detail
    store.close()


def test_check_u11_readings_states(db: sqlite3.Connection) -> None:
    from goalx_backend.morning_check import check_u11_readings

    now = datetime(2026, 11, 17, 1, 5, tzinfo=UTC)
    # 未首跑：黄（不绿冒充）
    item = check_u11_readings(db, now=now)
    assert item.status == "degraded"
    assert "overround=未首跑" in item.detail
    assert "league_mix=未首跑" in item.detail
    # 双绿：两读数齐备未越门
    jc_overround.land_week(db, {"window_key": "2026-W46", "status": "ok", "plays": {}})
    league_mix.land_week(
        db,
        {"window_key": "2026-W46", "status": "ok", "coverage": {"n_window": 1}},
    )
    item = check_u11_readings(db, now=now)
    assert item.status == "ok"
    assert "overround=ok" in item.detail
    assert "league_mix=ok" in item.detail
    # 越门=唤醒读数（黄不红——人裁定夺）
    jc_overround.land_week(
        db,
        {
            "window_key": "2026-W47",
            "status": "drift",
            "plays": {"had": {"crossed": True}},
        },
    )
    item = check_u11_readings(db, now=now)
    assert item.status == "degraded"
    assert "人裁定夺" in item.detail
    # 供给不足=黄 + 注记原文（勿虚警）
    league_mix.land_week(
        db,
        {
            "window_key": "2026-W47",
            "status": "insufficient",
            "note": "供给不足-黄（间歇）",
        },
    )
    item = check_u11_readings(db, now=now)
    assert item.status == "degraded"
    assert "间歇" in item.detail
    # 周键缺档：抹掉 W47 行（deferred 周=无行）后落 W48 → 黄点名缺周
    db.execute(
        "DELETE FROM edge_observations WHERE scanner='league-mix'"
        " AND window_key='2026-W47'"
    )
    league_mix.land_week(db, {"window_key": "2026-W48", "status": "ok"})
    item = check_u11_readings(db, now=now)
    assert item.status == "degraded"
    assert "2026-W47" in item.detail
    assert "lottery-ann" in item.detail
    # 陈旧：>8 天黄。留痕时刻是真实墙钟写的——「现在」取相对真实钟的 9 天后，
    # 不钉固定日历日（钉死会在真实时间追上留痕+8 天之后永远红）
    stale = check_u11_readings(db, now=datetime.now(UTC) + timedelta(days=9))
    assert stale.status == "degraded"
    assert ">8 天线" in stale.detail


def test_check_u11_readings_exposes_overround_play_levels(
    db: sqlite3.Connection,
) -> None:
    """项 29（corr-F5）：面级 ok 不掩分玩法供给黄——detail 透出分玩法摘要。"""
    from goalx_backend.morning_check import check_u11_readings

    now = datetime(2026, 11, 17, 1, 5, tzinfo=UTC)
    league_mix.land_week(db, {"window_key": "2026-W46", "status": "ok"})
    jc_overround.land_week(
        db,
        {
            "window_key": "2026-W46",
            "status": "ok",  # 面级 ok（玩法级黄被面级掩住——corr-F5 旧病）
            "plays": {
                "had": {"status": "ok", "n_win": 120, "n_prev": 120},
                "crs": {"status": "insufficient", "n_win": 0, "n_prev": 0},
            },
        },
    )
    item = check_u11_readings(db, now=now)
    assert item.status == "ok"  # 面级读数不升格（玩法级黄只在 detail 可见）
    assert "had=ok" in item.detail
    assert "crs 供给不足" in item.detail
