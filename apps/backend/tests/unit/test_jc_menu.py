"""同锚菜单重建（data/jc_menu）：前向原文回放与历史 Silver 两口径的行为断言。"""

from __future__ import annotations

import gzip
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import jc_menu, observations
from goalx_backend.data.ingest import sporttery
from goalx_backend.markets import CRS_KEYS, HAFU_KEYS
from goalx_backend.models import (
    MatchCodeInput,
    ObservationInput,
    ObservationPurpose,
    SaleStatusInput,
)

T0 = datetime(2026, 10, 17, 10, 0, tzinfo=UTC)
MIN = timedelta(minutes=5)
# 计算器端点的 crs「其他」档键是 s1sh/s1sd/s1sa（历史端点才是 s-1sh）
CRS_KEYS_CALC = tuple(key.replace("s-1s", "s1s") for key in CRS_KEYS)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _markets(
    *,
    had: tuple[str, str, str] = ("2.10", "3.20", "3.40"),
    hhad: tuple[str, str, str] = ("2.95", "3.40", "2.05"),
    line: str = "+1",
    update: str = "20:00:00",
) -> dict[str, object]:
    stamp = {"updateDate": "2026-10-17", "updateTime": update}
    return {
        "had": {"h": had[0], "d": had[1], "a": had[2], **stamp},
        "hhad": {
            "h": hhad[0],
            "d": hhad[1],
            "a": hhad[2],
            "goalLine": line,
            "goalLineValue": "irrelevant",
            **stamp,
        },
        "crs": {**dict.fromkeys(CRS_KEYS_CALC, "12.00"), **stamp},
        "ttg": {**{f"s{n}": "8.00" for n in range(8)}, **stamp},
        "hafu": {**dict.fromkeys(HAFU_KEYS, "8.00"), **stamp},
    }


def _match(
    match_id: str,
    markets: dict[str, object],
    *,
    sell_status: int | None = 1,
    single: int | None = None,
    betting_single: int = 0,
    teams: tuple[str, str] | None = None,
) -> dict[str, object]:
    home, away = teams or (f"假主队{match_id}", f"假客队{match_id}")
    out: dict[str, object] = {
        "matchId": int(match_id),
        # 编号逐场不同：match_codes 以 (kind, business_date, code) 为自然键
        "matchNumStr": f"周六{int(match_id):03d}",
        "leagueAbbName": "英超",
        "leagueAllName": "英格兰超级联赛",
        "homeTeamAllName": home,
        "awayTeamAllName": away,
        "matchDate": "2026-10-17",
        "matchTime": "22:00:00",
        "bettingSingle": betting_single,
        **markets,
    }
    if sell_status is not None:
        out["sellStatus"] = sell_status
    if single is not None:
        out["poolList"] = [{"poolCode": "had", "single": single}]
    return out


def _payload(
    *matches: dict[str, object], business_date: str = "2026-10-17"
) -> dict[str, object]:
    return {
        "errorCode": "0",
        "value": {
            "matchInfoList": [
                {"businessDate": business_date, "subMatchList": list(matches)}
            ]
        },
    }


def _capture(db, raw_root: Path, payload: dict[str, object], at: datetime) -> int:
    """落一份真实采集证据（原文 + 观测行 + 快照 + 销售状态），返回 observation_id。"""
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    stats = sporttery.capture_jingcai(db, Settings(), client, raw_root=raw_root, now=at)
    assert stats.observation_id is not None
    return stats.observation_id


def _fixture_id(db, match_id: str) -> int:
    row = fx_store.find_fixture_by_source_match(db, "jingcai", match_id)
    assert row is not None
    return int(row["id"])


# ---- 前向：原文回放 ----


def test_same_price_captures_form_confirmation_chain(db, tmp_path: Path) -> None:
    """三份同价抓取：confirmations=3、content_hashes 去重、confirmed_from=最早。"""
    same = _payload(_match("101", _markets()))
    changed = _payload(
        _match("101", _markets()), _match("102", _markets(had=("5.00", "3.10", "1.60")))
    )
    _capture(db, tmp_path, same, T0)
    _capture(db, tmp_path, same, T0 + MIN)  # 字节级同一份原文 → 同 sha
    _capture(db, tmp_path, changed, T0 + 2 * MIN)
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 3 * MIN)
    )
    assert menu is not None
    assert menu.source == "forward"
    assert menu.match_id == "101"
    assert menu.anchor_ms == _ms(T0 + 3 * MIN)
    assert menu.skipped == {}
    had = menu.market("had")
    assert had is not None
    assert had.confirmations == 3
    assert had.confirmed_from == _ms(T0)
    assert had.last_seen_at == _ms(T0 + 2 * MIN)
    assert len(had.content_hashes) == 2  # 三份抓取两个不同原文
    assert len(set(had.content_hashes)) == 2
    for code in ("hhad", "crs", "ttg", "hafu"):
        other = menu.market(code)
        assert other is not None
        assert other.confirmations == 3
        assert other.confirmed_from == _ms(T0)


def test_price_change_truncates_chain_per_market(db, tmp_path: Path) -> None:
    """价变即截断：had 变价后链只剩挂单本身；未变的 ttg 链继续向旧。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    _capture(
        db,
        tmp_path,
        _payload(_match("101", _markets(had=("2.20", "3.20", "3.30")))),
        T0 + MIN,
    )
    _capture(
        db,
        tmp_path,
        _payload(_match("101", _markets(had=("2.20", "3.20", "3.30")))),
        T0 + 2 * MIN,
    )
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 3 * MIN)
    )
    assert menu is not None
    had = menu.market("had")
    ttg = menu.market("ttg")
    assert had is not None
    assert ttg is not None
    assert had.prices == {"h": 2.20, "d": 3.20, "a": 3.30}
    assert had.confirmations == 2  # 挂单 + 前一份同价；再往前 had 已变价
    assert had.confirmed_from == _ms(T0 + MIN)
    assert ttg.confirmations == 3
    assert ttg.confirmed_from == _ms(T0)
    # 改线同样截断：hhad 换盘后链只剩挂单
    line_moved = _markets(line="-1")
    _capture(db, tmp_path, _payload(_match("101", line_moved)), T0 + 3 * MIN)
    menu2 = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 4 * MIN)
    )
    assert menu2 is not None
    hhad = menu2.market("hhad")
    assert hhad is not None
    assert hhad.goal_line == -1.0
    assert hhad.confirmations == 1


def test_withdrawn_listing_is_not_on_sale(db, tmp_path: Path) -> None:
    """撤售：挂单里 sellStatus=2 → 全玩法 not_on_sale（端点语义：2=未开售/撤售）。"""
    _capture(
        db,
        tmp_path,
        _payload(_match("101", _markets(), sell_status=2, single=1)),
        T0,
    )
    menu = jc_menu.menu_at_anchor(db, tmp_path, _fixture_id(db, "101"), _ms(T0 + MIN))
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.sale_state == "not_on_sale"
    assert had.single_eligible is True  # poolList 池级单关旗
    ttg = menu.market("ttg")
    assert ttg is not None
    assert ttg.sale_state == "not_on_sale"
    assert ttg.single_eligible is False  # 比赛级否决（bettingSingle=0）
    assert had.parlay_eligible is False  # 未开售的玩法不可能过关（已知，非未知）
    # 比赛级不否决、池里又没给 ttg 单关旗 → 未知（None，不伪造）
    _capture(
        db,
        tmp_path,
        _payload(_match("303", _markets(), single=1, betting_single=1)),
        T0 + MIN,
    )
    unknown = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "303"), _ms(T0 + 2 * MIN)
    )
    assert unknown is not None
    ttg_unknown = unknown.market("ttg")
    assert ttg_unknown is not None
    assert ttg_unknown.sale_state == "on_sale"
    assert ttg_unknown.single_eligible is None


def test_stop_interval_and_stopped_before_anchor(db, tmp_path: Path) -> None:
    """停售区间：下一份不含该场 → gone_seen_at；消失在锚前 → 锚时 stopped。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    other = _payload(_match("202", _markets()))
    _capture(db, tmp_path, other, T0 + MIN)  # 该场从在售列表消失
    fid = _fixture_id(db, "101")
    # 锚在消失之前：仍 in-sale，但带 [last_seen_at, gone_seen_at) 证据区间
    before = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + MIN) - 60_000)
    assert before is not None
    had = before.market("had")
    assert had is not None
    assert had.sale_state == "on_sale"
    assert had.gone_seen_at == _ms(T0 + MIN)
    assert had.last_seen_at == _ms(T0)
    assert had.stopped_seen_at is None
    # 锚在消失之后：从在售列表消失是唯一停售信号 → 锚时已停售
    after = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    assert after is not None
    had_after = after.market("had")
    assert had_after is not None
    assert had_after.sale_state == "stopped"
    assert had_after.gone_seen_at == _ms(T0 + MIN)
    assert had_after.prices == had.prices  # 价格仍是末次挂单
    # 探针显式停售行（比赛级）时刻可读，且不被较旧玩法行盖住
    fx_store.append_sale_status(
        db,
        SaleStatusInput(
            fixture_id=fid,
            market_code=None,
            sale_state="stopped",
            observed_at=(T0 + MIN).isoformat(),
        ),
    )
    db.commit()
    probed = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    assert probed is not None
    had_probed = probed.market("had")
    assert had_probed is not None
    assert had_probed.sale_state == "stopped"
    assert had_probed.stopped_seen_at == _ms(T0 + MIN)


def test_relisted_fixture_uses_the_match_id_listed_at_anchor(
    db, tmp_path: Path
) -> None:
    """改期重挂：同一场先后挂两个官方编号，锚时挂在哪个编号下由抓取说话。"""
    teams = ("重挂主队", "重挂客队")
    _capture(
        db,
        tmp_path,
        _payload(
            _match("101", _markets(update="19:00:00"), teams=teams),
            business_date="2026-10-17",
        ),
        T0,
    )
    _capture(
        db,
        tmp_path,
        _payload(
            _match("909", _markets(update="20:00:00"), teams=teams),
            business_date="2026-10-20",
        ),
        T0 + MIN,
    )
    fid = _fixture_id(db, "101")
    assert _fixture_id(db, "909") == fid  # 两个编号同挂一场
    old = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0) + 30_000)
    assert old is not None
    assert old.match_id == "101"
    assert old.business_date == "2026-10-17"
    old_had = old.market("had")
    assert old_had is not None
    assert old_had.published_at == jc_menu.iso_to_ms("2026-10-17T11:00:00+00:00")
    new = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    assert new is not None
    assert new.match_id == "909"
    assert new.business_date == "2026-10-20"
    had = new.market("had")
    assert had is not None
    assert had.confirmations == 1  # 换号前的同价抓取不算这个编号的确认
    assert had.content_hashes != old_had.content_hashes


def test_no_listing_at_or_before_anchor_is_none(db, tmp_path: Path) -> None:
    """锚前无挂单 → None：锚早于全部抓取，或该场只在锚后的抓取里出现。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    fid = _fixture_id(db, "101")
    assert jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 - MIN)) is None
    # 无竞彩码的场次同样 None（原因 no_jingcai_match_code）
    competition = fx_store.upsert_competition(db, "英超")
    home = fx_store.upsert_team(db, "无码主队")
    away = fx_store.upsert_team(db, "无码客队")
    bare = fx_store.upsert_fixture(
        db, competition, "2026-10-17T14:00:00+00:00", home, away
    )
    assert jc_menu.menu_at_anchor(db, tmp_path, bare, _ms(T0 + MIN)) is None
    assert jc_menu.REASON_NO_LISTING == "no_listing_at_or_before_anchor"


def test_hash_mismatch_and_missing_raw_are_skipped(db, tmp_path: Path) -> None:
    """哈希不符/原文缺失的抓取跳过：不计证据、按原因计数，链跨过它继续。"""
    sha_at: dict[datetime, str] = {}
    # 同价但源自报时刻逐份不同 → 原文字节/sha 各异（链按价格判同，不看源自报时刻）
    for at, update in (
        (T0, "19:00:00"),
        (T0 + MIN, "20:00:00"),
        (T0 + 2 * MIN, "21:00:00"),
    ):
        obs_id = _capture(
            db, tmp_path, _payload(_match("101", _markets(update=update))), at
        )
        row = db.execute(
            "SELECT raw_sha256 FROM quote_observations WHERE id = ?", (obs_id,)
        ).fetchone()
        sha_at[at] = str(row[0])
    # 锚落在中间一份之后、最新一份之前：中间那份被坏证据顶掉时挂单应落到 T0
    (tmp_path / "sporttery" / f"{sha_at[T0 + MIN]}.json.gz").write_bytes(
        gzip.compress(b'{"errorCode":"0","value":{}}')
    )
    fid = _fixture_id(db, "101")
    around = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + MIN) + 30_000)
    assert around is not None
    assert around.skipped == {"hash_mismatch": 1}
    around_had = around.market("had")
    assert around_had is not None
    assert around_had.last_seen_at == _ms(T0)
    # 最新一份：只记了哈希、raw_ref 为空（落盘失败的观测行）
    fx_store.record_quote_observation(
        db,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=(T0 + 3 * MIN).isoformat(),
            endpoint=jc_menu.CALC_ENDPOINT,
            parse_version="sporttery_calculator_v5",
            raw_sha256="cd" * 32,
            raw_ref=None,
            summary="matches=0",
        ),
    )
    db.commit()
    menu = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 4 * MIN))
    assert menu is not None
    assert menu.skipped == {"hash_mismatch": 1, "raw_missing": 1}
    had = menu.market("had")
    assert had is not None
    assert had.last_seen_at == _ms(T0 + 2 * MIN)
    # 坏证据（哈希不符）夹在中间：那段状态未知，链在它这里截断——跳过的抓取不构成
    # 证据，也不能被无声越过（T0 那份再好也不计入连续确认）
    assert had.confirmations == 1
    assert had.confirmed_from == _ms(T0 + 2 * MIN)
    assert had.content_hashes == (sha_at[T0 + 2 * MIN],)
    assert had.confirmation_refs[0][2] == sha_at[T0 + 2 * MIN]


def test_forward_menu_is_deterministic(db, tmp_path: Path) -> None:
    """同一锚重跑得到逐值相同的菜单（纯读回放）。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0 + MIN)
    fid = _fixture_id(db, "101")
    first = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    second = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    assert first == second
    assert first is not None


def test_grid_complete_rules(db, tmp_path: Path) -> None:
    """五玩法完整判据：HAD 3、HHAD 3+整数盘线、TTG 8、CRS 31、HAFU 9。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    menu = jc_menu.menu_at_anchor(db, tmp_path, _fixture_id(db, "101"), _ms(T0 + MIN))
    assert menu is not None
    for code in ("had", "hhad", "ttg", "crs", "hafu"):
        assert menu.grid_complete(code), code
    crs = menu.market("crs")
    assert crs is not None
    assert len(crs.prices) == 31
    assert {"0:0", "h_other", "d_other", "a_other"} <= set(crs.prices)
    assert not menu.grid_complete("goals4")  # 闭集外玩法恒不完整
    # 缺一格 ttg / hhad 带非整数线 → 不完整
    broken = _markets()
    broken["ttg"] = {k: v for k, v in dict(broken["ttg"]).items() if k != "s7"}
    broken["hhad"] = {**dict(broken["hhad"]), "goalLine": "+0.5"}
    _capture(db, tmp_path, _payload(_match("303", broken)), T0 + MIN)
    partial = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "303"), _ms(T0 + 2 * MIN)
    )
    assert partial is not None
    assert partial.grid_complete("had")
    assert not partial.grid_complete("ttg")
    assert not partial.grid_complete("hhad")


# ---- 历史：Silver 源时钟 ----

KICKOFF_MS = _ms(datetime(2026, 10, 17, 14, 0, tzinfo=UTC))
HOUR = 3_600_000


def _silver_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE jc_sp_change_event (
            match_id VARCHAR, playtype VARCHAR, outcome VARCHAR, goal_line DOUBLE,
            published_at TIMESTAMP WITH TIME ZONE, observed_at TIMESTAMP WITH TIME ZONE,
            source_order INTEGER, odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
            sp DOUBLE, kickoff TIMESTAMP WITH TIME ZONE, league VARCHAR)
        """
    )
    return con


def _insert(
    con: duckdb.DuckDBPyConnection,
    match_id: str,
    playtype: str,
    published_ms: int,
    *,
    outcome: str | None = None,
    goal_line: float | None = None,
    observed_ms: int | None = None,
    order: int = 0,
    triple: tuple[float, float, float] | None = None,
    sp: float | None = None,
) -> None:
    con.execute(
        "INSERT INTO jc_sp_change_event VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '英超')",
        [
            match_id,
            playtype,
            outcome,
            goal_line,
            datetime.fromtimestamp(published_ms / 1000, tz=UTC),
            None
            if observed_ms is None
            else datetime.fromtimestamp(observed_ms / 1000, tz=UTC),
            order,
            None if triple is None else triple[0],
            None if triple is None else triple[1],
            None if triple is None else triple[2],
            sp,
            datetime.fromtimestamp(KICKOFF_MS / 1000, tz=UTC),
        ],
    )


def test_silver_menu_takes_latest_published_at_or_before_anchor() -> None:
    """Silver 口径：按源时钟取锚前最新变价；observed ≤ 锚的可见旗标如实给。"""
    con = _silver_db()
    anchor = KICKOFF_MS - HOUR
    old, new = anchor - HOUR, anchor - 600_000
    # had 两笔变价：锚取最新一笔；本机 observed 晚于锚（历史回填常态）
    _insert(
        con,
        "M1",
        "had",
        old,
        observed_ms=anchor + HOUR,
        order=0,
        triple=(1.90, 3.30, 4.00),
    )
    _insert(
        con,
        "M1",
        "had",
        new,
        observed_ms=anchor + HOUR,
        order=1,
        triple=(1.85, 3.40, 4.10),
    )
    # hhad 盘口迁移：旧线 −1、新线 +1 → 取最新一行（带自己的盘线）
    _insert(
        con,
        "M1",
        "hhad",
        old,
        goal_line=-1.0,
        observed_ms=old,
        order=0,
        triple=(3.0, 3.2, 2.0),
    )
    _insert(
        con,
        "M1",
        "hhad",
        new,
        goal_line=1.0,
        observed_ms=new,
        order=1,
        triple=(2.1, 3.3, 3.2),
    )
    # 长格式：ttg/crs/hafu 各给一格（其余档缺席 → 网格不完整）
    _insert(con, "M1", "ttg", new, outcome="3", observed_ms=new, sp=3.70)
    _insert(con, "M1", "crs", new, outcome="00s00", observed_ms=new, sp=32.0)
    _insert(con, "M1", "crs", new, outcome="-1sh", observed_ms=new, sp=40.0)
    _insert(con, "M1", "hafu", old, outcome="hh", observed_ms=old, sp=12.5)
    menu = jc_menu.menu_at_anchor_silver(con, "M1", anchor)
    assert menu is not None
    assert menu.source == "silver"
    assert menu.fixture_id is None
    assert menu.kickoff_ms == KICKOFF_MS
    had = menu.market("had")
    assert had is not None
    assert had.prices == {"h": 1.85, "d": 3.40, "a": 4.10}  # published ≤ 锚取最新
    assert had.published_at == new
    assert had.locally_visible is False  # 本机可见时钟：observed 晚于锚
    assert had.last_seen_at == anchor + HOUR
    assert had.confirmations == 0  # Silver 丢同值心跳，没有未变价确认
    assert had.content_hashes == ()
    hhad = menu.market("hhad")
    assert hhad is not None
    assert hhad.goal_line == 1.0
    assert hhad.prices == {"h": 2.1, "d": 3.3, "a": 3.2}
    crs = menu.market("crs")
    assert crs is not None
    assert crs.prices == {"0:0": 32.0, "h_other": 40.0}  # Silver 码 → 规范码
    assert menu.grid_complete("had")
    assert menu.grid_complete("hhad")
    assert not menu.grid_complete("crs")
    # 锚落在两笔 had 之间：取得到的那一笔旧价
    mid = jc_menu.menu_at_anchor_silver(con, "M1", old + 60_000)
    assert mid is not None
    mid_had = mid.market("had")
    assert mid_had is not None
    assert mid_had.prices == {"h": 1.90, "d": 3.30, "a": 4.00}
    # 锚早于全部变价 → None
    assert jc_menu.menu_at_anchor_silver(con, "M1", old - 1) is None
    assert jc_menu.menu_at_anchor_silver(con, "NOPE", anchor) is None
    con.close()


def test_silver_local_visibility_and_index() -> None:
    """本机可见 = 所选行 observed 全部 ≤ 锚；索引给开球与有行玩法集。"""
    con = _silver_db()
    anchor = KICKOFF_MS - HOUR
    pub = anchor - 600_000
    _insert(con, "V1", "had", pub, observed_ms=pub, order=0, triple=(2.0, 3.0, 4.0))
    _insert(con, "V1", "ttg", pub, outcome="0", observed_ms=pub, sp=30.0)
    _insert(con, "L1", "had", pub, observed_ms=None, order=0, triple=(2.0, 3.0, 4.0))
    _insert(
        con,
        "L1",
        "had",
        pub - 60_000,
        observed_ms=pub - 60_000,
        order=0,
        triple=(2.1, 3.0, 3.9),
    )
    menu = jc_menu.menu_at_anchor_silver(con, "V1", anchor)
    assert menu is not None
    visible = menu.market("had")
    assert visible is not None
    assert visible.locally_visible is True
    late = jc_menu.menu_at_anchor_silver(con, "L1", anchor)
    assert late is not None
    unseen = late.market("had")
    assert unseen is not None
    assert unseen.locally_visible is False  # 所选行 observed 晚于锚/缺 → 不可见
    index = jc_menu.silver_match_index(con)
    assert index["V1"].kickoff_ms == KICKOFF_MS
    assert index["V1"].playtypes == {"had", "ttg"}
    assert index["L1"].playtypes == {"had"}
    batch = jc_menu.silver_menus_at_anchors(
        con, {"V1": anchor, "L1": anchor, "X": anchor}
    )
    assert set(batch) == {"V1", "L1", "X"}
    assert batch["X"] is None
    con.close()


def test_empty_silver_gives_empty_results() -> None:
    """空表：索引与菜单读口给空/None 而不报错。"""
    con = _silver_db()
    assert jc_menu.silver_match_index(con) == {}
    assert jc_menu.silver_menus_at_anchors(con, {}) == {}
    assert jc_menu.menu_at_anchor_silver(con, "M", KICKOFF_MS) is None
    con.close()


# ---- fixtures 读口 ----


def test_observation_read_ports_order_and_bounds(db, tmp_path: Path) -> None:
    """observations_asof 从新到旧且 ≤ 锚；observations_after 从旧到新且 > 锚。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0 + MIN)
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0 + 2 * MIN)
    endpoint = jc_menu.CALC_ENDPOINT
    older = list(
        fx_store.observations_asof(
            db, _ms(T0 + MIN), source="sporttery", endpoint=endpoint
        )
    )
    assert [row["observed_at"] for row in older] == [
        (T0 + MIN).isoformat(),
        T0.isoformat(),
    ]
    newer = list(
        fx_store.observations_after(
            db, _ms(T0 + MIN), source="sporttery", endpoint=endpoint, limit=1
        )
    )
    assert [row["observed_at"] for row in newer] == [(T0 + 2 * MIN).isoformat()]
    assert (
        list(
            fx_store.observations_asof(
                db, _ms(T0 - MIN), source="sporttery", endpoint=endpoint
            )
        )
        == []
    )


def test_jingcai_code_and_match_level_state_read_ports(db, tmp_path: Path) -> None:
    """无码场 None；有码场给官方 matchId；比赛级停售行可单独读到。"""
    assert fx_store.jingcai_codes_for_fixture(db, 999) == []
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    fid = _fixture_id(db, "101")
    codes = fx_store.jingcai_codes_for_fixture(db, fid)
    assert [str(code["source_match_id"]) for code in codes] == ["101"]
    as_of = (T0 + MIN).isoformat()
    before = fx_store.latest_match_sale_state_asof(db, fid, as_of)
    assert before is not None
    assert str(before["sale_state"]) == "on_sale"  # 采集逐拍落比赛级行
    fx_store.append_sale_status(
        db,
        SaleStatusInput(
            fixture_id=fid,
            market_code=None,
            sale_state="stopped",
            observed_at=T0.isoformat(),
        ),
    )
    db.commit()
    row = fx_store.latest_match_sale_state_asof(db, fid, as_of)
    assert row is not None
    assert str(row["sale_state"]) == "stopped"


def test_quote_observation_without_raw_ref_is_recorded(db) -> None:
    """raw_ref 为空的观测行照常落库（哈希在、原文缺）——回放按 raw_missing 跳过。"""
    obs_id = fx_store.record_quote_observation(
        db,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=T0.isoformat(),
            endpoint=jc_menu.CALC_ENDPOINT,
            parse_version="sporttery_calculator_v5",
            raw_sha256="ab" * 32,
            raw_ref=None,
            summary="matches=0",
        ),
    )
    assert obs_id > 0
    menu = jc_menu.menu_at_anchor(db, Path("/nonexistent"), 123, _ms(T0 + MIN))
    assert menu is None  # 无竞彩码场次：连回放都不进


@pytest.mark.parametrize(
    ("line", "expected"),
    [("+1", 1.0), ("-1", -1.0), (None, None), ("abc", None)],
)
def test_line_of(line: str | None, expected: float | None) -> None:
    quote = sporttery.MarketQuote(market_code="hhad", captured_at="x", goal_line=line)
    assert jc_menu._line_of(quote) == expected


# ---- 同拍完整菜单基线（quant-data-repair 票 03）与 CLI 接线 ----


def test_menu_baseline_counts_same_beat_complete_menus(db, tmp_path: Path) -> None:
    """基线：锚时在售且网格完整的场按玩法计数；「锚前窗口内」另计（挂单早于窗口=0）。"""
    from goalx_backend.evaluation import menu_baseline as mb

    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0 + MIN)
    # 开球 2026-10-17 22:00 北京=14:00Z，名义停售锚=13:00Z；挂单 10:05Z 距锚近 3 小时
    wide = mb.menu_baseline(db, tmp_path, window_ms=4 * 3_600_000)
    assert wide["fixtures"] == 1
    assert wide["by_market"]["had"] == {
        "fixtures_with_quotes": 1,
        "menu_at_anchor": 1,
        "on_sale": 1,
        "grid_complete": 1,
        "within_window": 1,
        "single_flagged": 0,
        # 抓取同时落了 HAD 玩法级在售状态行 → 严口径与宽口径同值
        "market_status_seen": 1,
        "grid_complete_statused": 1,
        "within_window_statused": 1,
        "within_window_review": 1,
    }
    assert wide["by_market"]["crs"]["grid_complete"] == 1
    tight = mb.menu_baseline(db, tmp_path)  # 缺省 15 分钟窗
    assert tight["by_market"]["had"]["grid_complete"] == 1
    assert tight["by_market"]["had"]["within_window"] == 0
    assert tight["detail"][0]["complete"] == ["had", "hhad", "ttg", "crs", "hafu"]


def test_cli_menu_baseline_and_recollect_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """jc-menu-baseline 落盘并回显汇总；srct-odds-recollect 不带 --apply 只列清单。"""
    import argparse
    import json

    from goalx_backend import cli
    from goalx_backend.db import connect, migrate

    face = connect(tmp_path / "face.db")
    migrate(face)
    settings = Settings(db_path=tmp_path / "face.db", observations_dir=tmp_path)
    try:
        _capture(face, tmp_path, _payload(_match("101", _markets())), T0)
    finally:
        face.close()
    out = tmp_path / "baseline.json"
    cli._cmd_jc_menu_baseline(
        argparse.Namespace(
            window_minutes=15, fixture_id=None, out=str(out), as_of=None
        ),
        settings=settings,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["by_market"]["had"]["grid_complete"] == 1
    assert report["as_of_ms"] is None
    # --as-of 钉测量时点：早于抓取 → 锚前无挂单
    frozen = tmp_path / "baseline-frozen.json"
    cli._cmd_jc_menu_baseline(
        argparse.Namespace(
            window_minutes=15,
            fixture_id=None,
            out=str(frozen),
            as_of="2026-10-17T17:00:00+08:00",  # 09:00Z，早于 10:00Z 那拍
        ),
        settings=settings,
    )
    frozen_report = json.loads(frozen.read_text(encoding="utf-8"))
    assert frozen_report["as_of_ms"] == _ms(T0) - 3_600_000
    assert frozen_report["detail"][0]["no_listing"] is True
    sids_file = tmp_path / "sids.txt"
    sids_file.write_text("1131009\n# 注释\n1131047\n", encoding="utf-8")
    cli._cmd_srct_odds_recollect(
        argparse.Namespace(
            sids_file=str(sids_file),
            from_census=None,
            classes=None,
            reason="空页复核",
            apply=False,
            request_cap=10,
            out=None,
        ),
        settings=settings,
    )
    listing = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert listing == {
        "sids": ["1131009", "1131047"],
        "apply": False,
        "reason": "空页复核",
    }
    parser = cli.build_parser()
    menu_args = parser.parse_args(
        ["jc-menu", "--match-id", "104510", "--anchor-ms", "1"]
    )
    assert menu_args.match_id == "104510"
    funnel_args = parser.parse_args(
        [
            "ticket-funnel",
            "--from-day",
            "2026-01-01",
            "--to-day",
            "2026-01-31",
            "--out",
            "x",
        ]
    )
    assert funnel_args.from_day == "2026-01-01"


def test_listing_not_on_sale_beats_older_market_status(db, tmp_path: Path) -> None:
    """correctness V3：玩法级 on_sale 行在 T0；T0+5min 的挂单原文显示已撤售。

    状态行没跟上（只落了原文与观测行）——锚时菜单必须报 not_on_sale。
    """
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    withdrawn = _payload(_match("101", _markets(), sell_status=2))
    body = json.dumps(withdrawn).encode()
    digest, ref = observations.save_raw(tmp_path, "sporttery", body)
    fx_store.record_quote_observation(
        db,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=(T0 + MIN).isoformat(),
            endpoint=jc_menu.CALC_ENDPOINT,
            parse_version="sporttery_calculator_v5",
            raw_sha256=digest,
            raw_ref=ref,
            summary="matches=1",
        ),
    )
    db.commit()
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 2 * MIN)
    )
    assert menu is not None
    for code in ("had", "hhad", "ttg"):
        block = menu.market(code)
        assert block is not None
        assert block.sale_state == "not_on_sale"


# ---- 过关许可证据（quant-data-repair 票 03 第三批 C1：原文 poolList / allUpList）----


def _switched(
    match: dict[str, object],
    *,
    all_up: int = 1,
    status: str = "Selling",
    singles: dict[str, int] | None = None,
    formulas: dict[str, list[str]] | None = None,
) -> tuple[dict[str, object], dict[str, object] | None]:
    """给一场加 poolList（五池各一条）并返回 (match, payload 级 allUpList)。

    singles 缺省：ttg/crs/hafu 单关开、had/hhad 关（归档实测的常见形状）。
    """
    default = {"had": 0, "hhad": 0, "ttg": 1, "crs": 1, "hafu": 1}
    match["poolList"] = [
        {
            "poolCode": code.upper(),
            "allUp": all_up,
            "single": (singles or default)[code],
            "bettingAllup": 1,
            "poolStatus": status,
        }
        for code in ("had", "hhad", "ttg", "crs", "hafu")
    ]
    listing = (
        None
        if formulas is None
        else {
            code.upper(): [
                {"fValue": 1, "formula": formula, "formulaType": 2, "poolCode": code}
                for formula in names
            ]
            for code, names in formulas.items()
        }
    )
    return match, listing


def _switched_payload(
    match_id: str,
    *,
    all_up: int = 1,
    sell_status: int | None = 1,
    formulas: dict[str, list[str]] | None = None,
    had: tuple[str, str, str] = ("2.10", "3.20", "3.40"),
    update: str = "20:00:00",
    singles: dict[str, int] | None = None,
) -> dict[str, object]:
    """带 poolList 的单场载荷；``update`` 逐拍不同 → 原文字节与 sha 各异。"""
    match, listing = _switched(
        _match(match_id, _markets(had=had, update=update), sell_status=sell_status),
        all_up=all_up,
        singles=singles,
        formulas=formulas,
    )
    payload = _payload(match)
    if listing is not None:
        payload["value"]["allUpList"] = listing
    return payload


def test_parlay_permission_is_chain_confirmed_with_refs(db, tmp_path: Path) -> None:
    """过关许可随确认链带出：开关、玩法状态、确认次数与逐次原文引用、过关公式。"""
    formulas = {"had": ["2x1", "8x1", "Single"], "hafu": ["2x1", "4x1", "Single"]}
    ids = [
        _capture(
            db,
            tmp_path,
            _switched_payload("101", formulas=formulas, had=("2.10", "3.20", "3.40")),
            T0,
        ),
        _capture(
            db,
            tmp_path,
            _switched_payload("101", formulas=formulas, had=("2.10", "3.20", "3.40")),
            T0 + MIN,
        ),
        _capture(
            db,
            tmp_path,
            _switched_payload("101", formulas=formulas, had=("2.10", "3.20", "3.40")),
            T0 + 2 * MIN,
        ),
    ]
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 3 * MIN)
    )
    assert menu is not None
    # 过关公式取自锚时挂单那份原文（payload 级，整份共用）
    assert menu.parlay_formulas == {
        "had": frozenset({"2x1", "8x1", "Single"}),
        "hafu": frozenset({"2x1", "4x1", "Single"}),
    }
    had = menu.market("had")
    assert had is not None
    assert had.parlay_eligible is True
    assert had.pool_status == "Selling"
    assert had.parlay_confirmations == 3
    assert had.parlay_confirmed_from == _ms(T0)
    # 引用按回放顺序（挂单在前、向旧），与 confirmation_refs 同约定
    assert [ref[0] for ref in had.parlay_confirmation_refs] == ids[::-1]
    assert [ref[1] for ref in had.parlay_confirmation_refs] == [
        _ms(T0 + 2 * MIN),
        _ms(T0 + MIN),
        _ms(T0),
    ]
    assert all(len(ref[2]) == 64 for ref in had.parlay_confirmation_refs)
    hafu = menu.market("hafu")
    assert hafu is not None
    assert hafu.parlay_eligible is True
    assert hafu.parlay_confirmations == 3


def test_switch_change_truncates_permission_chain_not_price_chain(
    db, tmp_path: Path
) -> None:
    """开关变了只截断开关链：价未变的确认照算，过关许可只数到开关相同的那些拍。"""
    _capture(
        db,
        tmp_path,
        _switched_payload("101", all_up=0, sell_status=2),
        T0,  # 开售前：列出未开售，同价
    )
    _capture(db, tmp_path, _switched_payload("101"), T0 + MIN)
    _capture(db, tmp_path, _switched_payload("101"), T0 + 2 * MIN)
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 3 * MIN)
    )
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.confirmations == 3  # 三拍同价
    assert had.parlay_eligible is True
    assert had.parlay_confirmations == 2  # 开售前那拍 allUp=0，不计入过关许可确认
    assert had.parlay_confirmed_from == _ms(T0 + MIN)
    assert len(had.parlay_confirmation_refs) == 2


def test_parlay_denied_when_switch_off_at_anchor(db, tmp_path: Path) -> None:
    """锚时挂单的开关是关的（停过关）→ parlay_eligible=False（已知不可过关）。"""
    _capture(db, tmp_path, _switched_payload("101"), T0)
    _capture(db, tmp_path, _switched_payload("101", all_up=0), T0 + MIN)
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 2 * MIN)
    )
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.parlay_eligible is False
    assert had.parlay_confirmations == 0  # 关着的开关不构成「可过关」确认
    assert had.parlay_confirmation_refs == ()


def test_parlay_permission_unknown_without_pool_list(db, tmp_path: Path) -> None:
    """原文没有 poolList（旧载荷）→ 过关许可未知、玩法状态未知，不伪造。"""
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    menu = jc_menu.menu_at_anchor(db, tmp_path, _fixture_id(db, "101"), _ms(T0 + MIN))
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.parlay_eligible is None
    assert had.pool_status is None
    assert had.parlay_confirmations == 0
    assert menu.parlay_formulas is None


def test_gone_before_anchor_makes_parlay_known_closed(db, tmp_path: Path) -> None:
    """锚前已从在售列表消失：停售即不可过关（parlay_eligible=False，不是未知）。"""
    _capture(db, tmp_path, _switched_payload("101"), T0)
    _capture(db, tmp_path, _switched_payload("202"), T0 + MIN)  # 101 消失
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 2 * MIN)
    )
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.sale_state == "stopped"
    assert had.parlay_eligible is False


def test_bad_evidence_truncates_permission_chain(db, tmp_path: Path) -> None:
    """坏证据夹在中间：开关链同价链一样在它这里截断，不无声越过。"""
    stamps = ("19:00:00", "20:00:00", "21:00:00")
    obs = [
        _capture(db, tmp_path, _switched_payload("101", update=update), at)
        for update, at in zip(stamps, (T0, T0 + MIN, T0 + 2 * MIN), strict=True)
    ]
    sha = db.execute(
        "SELECT raw_sha256 FROM quote_observations WHERE id = ?", (obs[1],)
    ).fetchone()[0]
    (tmp_path / "sporttery" / f"{sha}.json.gz").write_bytes(
        gzip.compress(b'{"errorCode":"0","value":{}}')
    )
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 3 * MIN)
    )
    assert menu is not None
    assert menu.skipped == {"hash_mismatch": 1}
    had = menu.market("had")
    assert had is not None
    assert had.confirmations == 1
    assert had.parlay_confirmations == 1
    assert had.parlay_confirmed_from == _ms(T0 + 2 * MIN)


def test_single_switch_falls_back_to_raw_without_market_row(db, tmp_path: Path) -> None:
    """没有结构化玩法级行时（v5 前的 hhad/hafu 行），单关开关取原文 poolList。"""
    # 只落原文与观测行、不落销售状态行（模拟旧行缺席），再手工挂上竞彩码
    body = json.dumps(_switched_payload("303")).encode()
    digest, ref = observations.save_raw(tmp_path, "sporttery", body)
    fx_store.record_quote_observation(
        db,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=(T0 + MIN).isoformat(),
            endpoint=jc_menu.CALC_ENDPOINT,
            parse_version="sporttery_calculator_v6",
            raw_sha256=digest,
            raw_ref=ref,
            summary="matches=1",
        ),
    )
    competition = fx_store.upsert_competition(db, "英超")
    home = fx_store.upsert_team(db, "假主队303")
    away = fx_store.upsert_team(db, "假客队303")
    fixture = fx_store.upsert_fixture(
        db, competition, "2026-10-17T14:00:00+00:00", home, away
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fixture,
            kind="jingcai",
            business_date="2026-10-17",
            code="周六303",
            source_match_id="303",
            is_single=False,
        ),
    )
    db.commit()
    menu = jc_menu.menu_at_anchor(db, tmp_path, fixture, _ms(T0 + 2 * MIN))
    assert menu is not None
    hafu = menu.market("hafu")
    assert hafu is not None
    assert hafu.single_eligible is True  # 原文 poolList：ttg/crs/hafu 单关开
    assert hafu.parlay_eligible is True
    had = menu.market("had")
    assert had is not None
    assert had.single_eligible is False  # 原文 poolList：had 单关关
    assert had.sale_state == "on_sale"  # 挂单自身明确在售


def test_single_switch_takes_the_newer_evidence(db, tmp_path: Path) -> None:
    """单关开关取更新的证据：挂单原文比结构化玩法级行新 → 用原文 poolList。"""
    # 结构化行：T0 那拍 had 单关关
    _capture(
        db,
        tmp_path,
        _switched_payload(
            "101", singles={"had": 0, "hhad": 0, "ttg": 1, "crs": 1, "hafu": 1}
        ),
        T0,
    )
    # 只有原文与观测行、没有销售状态行的更新一拍：had 单关开
    body = json.dumps(
        _switched_payload(
            "101", singles={"had": 1, "hhad": 0, "ttg": 1, "crs": 1, "hafu": 1}
        )
    ).encode()
    digest, ref = observations.save_raw(tmp_path, "sporttery", body)
    fx_store.record_quote_observation(
        db,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=(T0 + MIN).isoformat(),
            endpoint=jc_menu.CALC_ENDPOINT,
            parse_version="sporttery_calculator_v6",
            raw_sha256=digest,
            raw_ref=ref,
            summary="matches=1",
        ),
    )
    db.commit()
    menu = jc_menu.menu_at_anchor(
        db, tmp_path, _fixture_id(db, "101"), _ms(T0 + 2 * MIN)
    )
    assert menu is not None
    had = menu.market("had")
    assert had is not None
    assert had.single_eligible is True  # 原文 poolList（更新）
    assert had.parlay_eligible is True


# ---- 测量时点截止（quant-data-repair 票 03 第三批 C3）：复现复审快照 ----

# 下列用例的开球 2026-10-17 22:00 北京=14:00Z，名义停售锚=13:00Z


def test_menu_as_of_cuts_off_later_evidence(db, tmp_path: Path) -> None:
    """``as_of_ms``：晚于测量时点的抓取不是证据（挂单、停售、销售状态都截止）。"""
    early = datetime(2026, 10, 17, 10, 0, tzinfo=UTC)
    late = datetime(2026, 10, 17, 12, 59, 59, tzinfo=UTC)
    gone = datetime(2026, 10, 17, 12, 30, 0, tzinfo=UTC)
    _capture(db, tmp_path, _payload(_match("101", _markets(update="18:00:00"))), early)
    other = _payload(_match("202", _markets()))
    _capture(db, tmp_path, other, gone)  # 该场从在售列表消失
    _capture(db, tmp_path, _payload(_match("101", _markets(update="21:00:00"))), late)
    fid = _fixture_id(db, "101")
    anchor = _ms(datetime(2026, 10, 17, 13, 0, tzinfo=UTC))
    now = jc_menu.menu_at_anchor(db, tmp_path, fid, anchor)
    assert now is not None
    had_now = now.market("had")
    assert had_now is not None
    assert had_now.sale_state == "on_sale"  # 消失后又重挂：锚时挂单是 12:59:59 那拍
    assert had_now.last_seen_at == _ms(late)
    assert had_now.published_at == jc_menu.iso_to_ms("2026-10-17T13:00:00+00:00")
    # 测量时点 12:00Z：之后的抓取与状态行都不算——仍是在售的早一拍
    snapshot = jc_menu.menu_at_anchor(db, tmp_path, fid, anchor, as_of_ms=_ms(gone) - 1)
    assert snapshot is not None
    assert snapshot.anchor_ms == anchor  # 名义锚不变
    had_then = snapshot.market("had")
    assert had_then is not None
    assert had_then.sale_state == "on_sale"
    assert had_then.last_seen_at == _ms(early)
    assert had_then.published_at == jc_menu.iso_to_ms("2026-10-17T10:00:00+00:00")
    # 测量时点落在消失之后、重挂之前：锚前消失即停售
    between = jc_menu.menu_at_anchor(db, tmp_path, fid, anchor, as_of_ms=_ms(gone))
    assert between is not None
    had_between = between.market("had")
    assert had_between is not None
    assert had_between.sale_state == "stopped"


def test_menu_baseline_as_of_and_review_window(db, tmp_path: Path) -> None:
    """基线：``as_of_ms`` 冻结测量时点；窗口列按复审定义（最后一条玩法级状态行）。"""
    from goalx_backend.evaluation import menu_baseline as mb

    stamps = (
        (datetime(2026, 10, 17, 10, 0, tzinfo=UTC), "18:00:00"),
        (datetime(2026, 10, 17, 12, 59, 59, tzinfo=UTC), "21:00:00"),
    )
    for at, update in stamps:
        _capture(db, tmp_path, _payload(_match("101", _markets(update=update))), at)
    current = mb.menu_baseline(db, tmp_path)
    had = current["by_market"]["had"]
    assert had["grid_complete_statused"] == 1
    assert had["within_window"] == 1  # 挂单时刻（12:59:59Z）在锚前 15 分钟内
    assert had["within_window_review"] == 1  # 最后一条玩法级状态行同拍
    assert had["single_flagged"] == 0
    assert current["detail"][0]["status_at_ms"]["had"] == _ms(stamps[1][0])
    assert current["detail"][0]["within_window_review"] == [
        "had",
        "hhad",
        "ttg",
        "crs",
        "hafu",
    ]
    # 测量时点 12:00Z：只见 10:00Z 那拍——母体不变（仍在售、网格完整），窗口内=0
    frozen = mb.menu_baseline(
        db, tmp_path, as_of_ms=_ms(datetime(2026, 10, 17, 12, 0, tzinfo=UTC))
    )
    had_then = frozen["by_market"]["had"]
    assert had_then["grid_complete_statused"] == 1
    assert had_then["within_window"] == 0
    assert had_then["within_window_review"] == 0
    assert frozen["as_of_ms"] == _ms(datetime(2026, 10, 17, 12, 0, tzinfo=UTC))
    assert frozen["detail"][0]["status_at_ms"]["had"] == _ms(stamps[0][0])


def test_menu_baseline_single_flag_follows_status_row(db, tmp_path: Path) -> None:
    """单关旗按复审定义取结构化玩法级状态行：没有行的场（原文有开关）不计。"""
    from goalx_backend.evaluation import menu_baseline as mb

    _capture(db, tmp_path, _switched_payload("101"), T0)  # 10:00Z，早于锚 13:00Z
    report = mb.menu_baseline(db, tmp_path)
    # had 行 single=0；ttg/crs/hafu 行 single=1；hhad 行 single=0
    flags = {m: report["by_market"][m]["single_flagged"] for m in mb.MARKETS}
    assert flags == {"had": 0, "hhad": 0, "ttg": 1, "crs": 1, "hafu": 1}


# ---- 销售状态时间线（quant-data-repair 票 03 第三批 C2）----


def test_sale_timeline_segments_with_refs(db, tmp_path: Path) -> None:
    """时间线：状态相同的连续观测并段，逐次带 (observation_id, 时刻, sha256)。"""
    on = _switched_payload("101", update="18:00:00")
    on_later = _switched_payload("101", update="18:00:00")
    off = _switched_payload("101", all_up=0, sell_status=2, update="18:00:00")
    back = _switched_payload("101", update="19:00:00")
    other = _payload(_match("202", _markets()))
    ids = [
        _capture(db, tmp_path, on, T0),
        _capture(db, tmp_path, on_later, T0 + MIN),
        _capture(db, tmp_path, off, T0 + 2 * MIN),
        _capture(db, tmp_path, back, T0 + 3 * MIN),
        _capture(db, tmp_path, other, T0 + 4 * MIN),
        _capture(db, tmp_path, other, T0 + 5 * MIN),
    ]
    fid = _fixture_id(db, "101")
    timeline = jc_menu.sale_timeline(db, tmp_path, fid, "had")
    assert timeline.fixture_id == fid
    assert timeline.market_code == "had"
    assert timeline.match_id == "101"
    assert timeline.gaps == ()
    assert timeline.skipped == {}
    assert [segment.state for segment in timeline.segments] == [
        "on_sale",
        "not_on_sale",
        "on_sale",
        "stopped",
    ]
    first, paused, resumed, stopped = timeline.segments
    # 首段：两次在售观测并成一段，段止于下一次看到不同状态的时刻
    assert (first.first_seen_at, first.last_seen_at, first.next_seen_at) == (
        _ms(T0),
        _ms(T0 + MIN),
        _ms(T0 + 2 * MIN),
    )
    assert [o.observation_id for o in first.observations] == ids[:2]
    seen = first.observations[0]
    assert seen.observed_at == _ms(T0)
    assert len(seen.raw_sha256) == 64
    assert seen.parlay_eligible is True
    assert seen.single_eligible is False  # had 未指定单关
    assert seen.pool_status == "Selling"
    assert seen.price_updated_at == jc_menu.iso_to_ms("2026-10-17T10:00:00+00:00")
    # 列出未开售：过关与单关开关全关（归档实测）
    assert paused.observations[0].parlay_eligible is False
    assert paused.observations[0].single_eligible is False
    assert (paused.first_seen_at, paused.next_seen_at) == (
        _ms(T0 + 2 * MIN),
        _ms(T0 + 3 * MIN),
    )
    assert resumed.state == "on_sale"  # 恢复
    # 末段：从在售列表消失=停售；之后一直是该状态，next=None
    assert stopped.observations[0].observation_id == ids[4]
    assert stopped.parlay_eligible is False
    assert (stopped.first_seen_at, stopped.last_seen_at, stopped.next_seen_at) == (
        _ms(T0 + 4 * MIN),
        _ms(T0 + 5 * MIN),
        None,
    )


def test_sale_timeline_gap_not_offered_and_until(db, tmp_path: Path) -> None:
    """坏证据是空隙（段在此断开）；场在列表但无该玩法价块=not_offered；until 截止。"""
    stamps = ("18:00:00", "19:00:00", "20:00:00")
    ids = [
        _capture(
            db,
            tmp_path,
            _switched_payload("101", update=update),
            T0 + index * MIN,
        )
        for index, update in enumerate(stamps)
    ]
    sha = db.execute(
        "SELECT raw_sha256 FROM quote_observations WHERE id = ?", (ids[1],)
    ).fetchone()[0]
    (tmp_path / "sporttery" / f"{sha}.json.gz").write_bytes(
        gzip.compress(b'{"errorCode":"0","value":{}}')
    )
    # 第 4 拍：场在列表但 hhad 价块与 poolList 条目都没有
    no_hhad = _switched_payload("101", update="21:00:00")
    sub = no_hhad["value"]["matchInfoList"][0]["subMatchList"][0]  # type: ignore[index]
    del sub["hhad"]  # type: ignore[typeddict-item]
    sub["poolList"] = [  # type: ignore[typeddict-item]
        p
        for p in sub["poolList"]
        if p["poolCode"] != "HHAD"  # type: ignore[index]
    ]
    later = _capture(db, tmp_path, no_hhad, T0 + 3 * MIN)
    _capture(db, tmp_path, _switched_payload("101", update="22:00:00"), T0 + 4 * MIN)
    fid = _fixture_id(db, "101")
    hhad = jc_menu.sale_timeline(db, tmp_path, fid, "hhad")
    assert hhad.skipped == {"hash_mismatch": 1}
    assert hhad.gaps == (_ms(T0 + MIN),)
    # 空隙前一段止于空隙；空隙后的观测另起一段（那段状态未知，不并段）
    assert [(s.state, len(s.observations)) for s in hhad.segments] == [
        ("on_sale", 1),
        ("on_sale", 1),
        ("not_offered", 1),
        ("on_sale", 1),
    ]
    assert hhad.segments[0].next_seen_at == _ms(T0 + MIN)
    assert hhad.segments[2].observations[0].observation_id == later
    assert hhad.segments[2].parlay_eligible is None
    # 测量时点截止：之后的抓取不算
    until = jc_menu.sale_timeline(db, tmp_path, fid, "hhad", until_ms=_ms(T0 + 2 * MIN))
    assert [s.state for s in until.segments] == ["on_sale", "on_sale"]


def test_overlay_forward_status_onto_silver_menu() -> None:
    """历史 Silver 菜单叠加前向原文的销售证据：状态/开关/引用带过来，价格不动。"""
    grid = jc_menu.GRID_SELECTIONS
    silver = jc_menu.AnchorMenu(
        source=jc_menu.SOURCE_SILVER,
        anchor_ms=1_000,
        match_id="M1",
        fixture_id=None,
        kickoff_ms=None,
        business_date=None,
        markets={
            "had": jc_menu.MarketMenu(
                market_code="had",
                prices=dict.fromkeys(grid["had"], 2.0),
                goal_line=None,
                sale_state=None,
                single_eligible=None,
                parlay_eligible=None,
                last_seen_at=900,
                published_at=800,
                confirmations=0,
                confirmed_from=None,
                content_hashes=(),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=False,
            )
        },
    )
    ref = (5, 700, "ab" * 32)
    forward = jc_menu.AnchorMenu(
        source=jc_menu.SOURCE_FORWARD,
        anchor_ms=1_000,
        match_id="M1",
        fixture_id=7,
        kickoff_ms=None,
        business_date=None,
        markets={
            "had": jc_menu.MarketMenu(
                market_code="had",
                prices={"h": 1.9, "d": 3.1, "a": 4.2},
                goal_line=None,
                sale_state="on_sale",
                single_eligible=False,
                parlay_eligible=True,
                last_seen_at=700,
                published_at=600,
                confirmations=3,
                confirmed_from=500,
                content_hashes=("ab" * 32,),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=True,
                pool_status="Selling",
                parlay_confirmations=2,
                parlay_confirmation_refs=(ref,),
            ),
            # 只在前向有的玩法：不带价格进 Silver 菜单
            "ttg": jc_menu.MarketMenu(
                market_code="ttg",
                prices=dict.fromkeys(grid["ttg"], 8.0),
                goal_line=None,
                sale_state="on_sale",
                single_eligible=True,
                parlay_eligible=True,
                last_seen_at=700,
                published_at=600,
                confirmations=1,
                confirmed_from=700,
                content_hashes=(),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=True,
            ),
        },
        parlay_formulas={"had": frozenset({"2x1", "8x1"})},
    )
    merged = jc_menu.overlay_forward_status(silver, forward)
    assert merged.source == jc_menu.SOURCE_SILVER  # 仍是历史菜单（价格按源时钟）
    assert set(merged.markets) == {"had"}
    had = merged.markets["had"]
    assert had.prices == dict.fromkeys(grid["had"], 2.0)  # 价格不动
    assert had.published_at == 800
    assert had.locally_visible is False
    assert had.sale_state == "on_sale"
    assert had.parlay_eligible is True
    assert had.single_eligible is False
    assert had.pool_status == "Selling"
    assert had.parlay_confirmations == 2
    assert had.parlay_confirmation_refs == (ref,)
    assert merged.parlay_formulas == {"had": frozenset({"2x1", "8x1"})}
    # 没有前向证据（原文覆盖不到）：原样返回
    assert jc_menu.overlay_forward_status(silver, None) is silver
    # 不是同一个锚的证据不叠
    with pytest.raises(ValueError, match="同一个锚"):
        jc_menu.overlay_forward_status(silver, replace(forward, anchor_ms=2_000))


def test_raw_coverage_summary(db, tmp_path: Path) -> None:
    """原文覆盖面：抓取数、去重原文数、首末观测时刻、涉及的场次数。"""
    raw_root = tmp_path / "raw"
    assert jc_menu.raw_coverage_summary(db, raw_root) == {
        "captures": 0,
        "distinct_payloads": 0,
        "first_observed_at": None,
        "last_observed_at": None,
        "fixtures_with_raw": 0,
    }
    _capture(db, tmp_path, _payload(_match("101", _markets())), T0)
    _capture(
        db, tmp_path, _payload(_match("101", _markets())), T0 + MIN
    )  # 字节级同一份
    _capture(db, tmp_path, _payload(_match("202", _markets())), T0 + 2 * MIN)
    summary = jc_menu.raw_coverage_summary(db, tmp_path)
    assert summary["captures"] == 3
    assert summary["distinct_payloads"] == 2
    assert summary["first_observed_at"] == _ms(T0)
    assert summary["last_observed_at"] == _ms(T0 + 2 * MIN)
    assert summary["fixtures_with_raw"] == 2


def test_cli_sale_timeline_and_raw_coverage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """jc-sale-timeline / jc-raw-coverage 落盘或回显；ticket-funnel 有不叠加的开关。"""
    import argparse
    import json

    from goalx_backend import cli
    from goalx_backend.db import connect, migrate

    face = connect(tmp_path / "face.db")
    migrate(face)
    settings = Settings(db_path=tmp_path / "face.db", observations_dir=tmp_path)
    try:
        _capture(face, tmp_path, _switched_payload("101"), T0)
        fixture = _fixture_id(face, "101")
    finally:
        face.close()
    out = tmp_path / "timeline.json"
    cli._cmd_jc_sale_timeline(
        argparse.Namespace(fixture_id=fixture, market="had", until=None, out=str(out)),
        settings=settings,
    )
    timeline = json.loads(out.read_text(encoding="utf-8"))
    assert [segment["state"] for segment in timeline["segments"]] == ["on_sale"]
    seen = timeline["segments"][0]["observations"][0]
    assert seen["parlay_eligible"] is True
    assert len(seen["raw_sha256"]) == 64
    capsys.readouterr()  # 丢掉落盘回显
    cli._cmd_jc_raw_coverage(argparse.Namespace(out=None), settings=settings)
    coverage = json.loads(capsys.readouterr().out)
    assert coverage["captures"] == 1
    assert coverage["fixtures_with_raw"] == 1
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "jc-sale-timeline",
            "--fixture-id",
            "3",
            "--market",
            "hhad",
            "--until",
            "2026-11-28T17:01:01+08:00",
        ]
    )
    assert (args.fixture_id, args.market, args.until) == (
        3,
        "hhad",
        "2026-11-28T17:01:01+08:00",
    )
    plain = parser.parse_args(
        [
            "ticket-funnel",
            "--from-day",
            "2026-11-01",
            "--to-day",
            "2026-11-02",
            "--out",
            "x",
        ]
    )
    assert plain.no_status_overlay is False
    parser.parse_args(["jc-raw-coverage"])


# ---- 复审「同官方 ID 五市全格」规则（quant-data-repair 票 03 第三批 C5）----

#: 复审原 SQL（identity-review-20261128/coverage-jc-history.py，逐字；只差表名）
_REVIEW_SQL = """
WITH tick AS (
  select sp.match_id, any_value(s.sid) sid, playtype, outcome,
    arg_max_null(
      case when playtype in ('had','hhad') then
        odds_h>1 and odds_d>1 and odds_a>1 and isfinite(odds_h) and
        isfinite(odds_d) and isfinite(odds_a) and
        (playtype='had' or (isfinite(goal_line) and trunc(goal_line)=goal_line))
      else sp>1 and isfinite(sp) end,
      struct_pack(t:=published_at,o:=source_order)
    ) AS good
  from jc_sp_change_event sp join stops s using(match_id)
  where epoch_ms(published_at) <= s.stop
  group by sp.match_id,playtype,outcome
)
select match_id, any_value(sid) sid, playtype, count(*) n,
  count(*) filter(where good is true) AS usable
from tick group by 1,3
having usable = case playtype when 'had' then 1 when 'hhad' then 1
  when 'ttg' then 8 when 'crs' then 31 when 'hafu' then 9 end
"""


def _seed_full_grids(con: duckdb.DuckDBPyConnection, match_id: str, pub: int) -> None:
    """给一场落五玩法全格（had/hhad 一行；ttg 8、crs 31、hafu 9 个选项）。"""
    _insert(con, match_id, "had", pub, order=0, triple=(1.9, 3.3, 4.0))
    _insert(con, match_id, "hhad", pub, goal_line=-1.0, order=0, triple=(2.9, 3.2, 2.0))
    for n in range(8):
        _insert(con, match_id, "ttg", pub, outcome=str(n), order=0, sp=8.0)
    for i in range(31):
        _insert(
            con, match_id, "crs", pub, outcome=f"0{i % 7}s0{i % 5}", order=0, sp=20.0
        )
    for i, code in enumerate(HAFU_KEYS):
        _insert(con, match_id, "hafu", pub, outcome=code, order=i, sp=9.0)


def test_review_grids_matches_the_review_sql() -> None:
    """纯函数判定与复审原 SQL 逐玩法等价（含各种无效行形态）。"""
    import math

    import pyarrow as pa

    con = _silver_db()
    stop = KICKOFF_MS - HOUR
    pub = stop - 600_000
    # M1：五玩法全格（hhad 盘线整数）
    _seed_full_grids(con, "M1", pub)
    # M2：had 最新一行缺一价（更早一行齐全也不算）；hhad 最新一行盘线非整数；
    #     ttg 的 "7" 最新一行 SP 无效；crs/hafu 齐全
    _seed_full_grids(con, "M2", pub - 60_000)
    _insert(con, "M2", "had", pub, order=1, triple=(2.1, None, 4.1))
    _insert(con, "M2", "hhad", pub, goal_line=0.5, order=1, triple=(2.9, 3.2, 2.0))
    _insert(con, "M2", "ttg", pub, outcome="7", order=1, sp=0.5)
    # M3：唯一一行的价发布在停售锚之后 → 锚前没有行
    _insert(con, "M3", "had", stop + 1, order=0, triple=(2.0, 3.0, 4.0))
    con.register(
        "stops",
        pa.table(
            {
                "match_id": ["M1", "M2", "M3"],
                "sid": ["s1", "s2", "s3"],
                "stop": [stop] * 3,
            }
        ),
    )
    sql_sets: dict[str, set[str]] = {}
    for row in con.execute(_REVIEW_SQL).fetchall():
        sql_sets.setdefault(str(row[0]), set()).add(str(row[2]))
    events = jc_menu.silver_events(con, ["M1", "M2", "M3"])
    for match_id in ("M1", "M2", "M3"):
        assert jc_menu.review_grids(events[match_id], stop) == sql_sets.get(
            match_id, set()
        ), match_id
    assert sql_sets["M1"] == {"had", "hhad", "ttg", "crs", "hafu"}
    assert sql_sets["M2"] == {"crs", "hafu"}
    assert "M3" not in sql_sets
    assert not jc_menu._price_ok(math.nan)
    assert jc_menu._price_ok(1.01)
    con.unregister("stops")
    con.close()


# ---- 同拍确认关联读口（quant-data-repair 票 03 第三批 C4）----


def test_confirmation_link_joins_same_beat_prices_without_raw(
    db, tmp_path: Path
) -> None:
    """
    去重场景：同价两拍只留一套快照行，第二拍由确认关联不经原文连出同拍完整价。

    与原文重放逐键一致（价、盘线、价钟、销售态、单关/过关开关、玩法状态、
    过关公式、原文 sha256）。
    """
    payload = _switched_payload(
        "101", update="20:00:00", formulas={"had": ["2x1", "8x1", "Single"]}
    )
    first = _capture(db, tmp_path, payload, T0)
    second = _capture(db, tmp_path, payload, T0 + MIN)  # 字节级同一份原文
    fid = _fixture_id(db, "101")
    # 去重：快照行只挂在第一拍——盘上按 observation_id 连不出第二拍的同拍价
    snapshot_obs = {
        int(row[0])
        for row in db.execute(
            "SELECT DISTINCT observation_id FROM odds_snapshots"
            " WHERE fixture_id = ? AND source = 'sporttery'",
            (fid,),
        )
    }
    assert snapshot_obs == {first}
    sha = db.execute(
        "SELECT raw_sha256 FROM quote_observations WHERE id = ?", (second,)
    ).fetchone()[0]
    # 读口一：锚前最近一条有确认关联的观测（不读原文）
    assert jc_menu.latest_confirmation_asof(db, fid, _ms(T0 + 2 * MIN)) == second
    assert jc_menu.latest_confirmation_asof(db, fid, _ms(T0) + 1) == first
    assert jc_menu.latest_confirmation_asof(db, fid, _ms(T0) - 1) is None
    assert jc_menu.latest_confirmation_asof(db, 999, _ms(T0 + 2 * MIN)) is None
    # 读口二：由 observation_id 连出同拍完整菜单
    confirmed = jc_menu.confirmed_menu(db, second, fid)
    assert confirmed is not None
    assert confirmed.source == jc_menu.SOURCE_FORWARD
    assert (confirmed.fixture_id, confirmed.match_id) == (fid, "101")
    assert confirmed.anchor_ms == _ms(T0 + MIN)  # 这一看的时刻
    assert confirmed.business_date == "2026-10-17"
    assert confirmed.skipped == {}
    assert jc_menu.confirmed_menu(db, first, 999) is None  # 没有该场的确认关联
    replayed = jc_menu.menu_at_anchor(db, tmp_path, fid, _ms(T0 + 2 * MIN))
    assert replayed is not None
    assert set(confirmed.markets) == set(replayed.markets)
    assert set(confirmed.markets) == {"had", "hhad", "ttg", "crs", "hafu"}
    for code in confirmed.markets:
        linked = confirmed.market(code)
        raw_based = replayed.market(code)
        assert linked is not None, code
        assert raw_based is not None, code
        assert linked.prices == raw_based.prices, code
        assert linked.last_seen_at == raw_based.last_seen_at == _ms(T0 + MIN), code
        assert linked.goal_line == raw_based.goal_line, code
        assert linked.published_at == raw_based.published_at, code
        assert linked.sale_state == raw_based.sale_state, code
        assert linked.single_eligible == raw_based.single_eligible, code
        assert linked.parlay_eligible == raw_based.parlay_eligible, code
        assert linked.pool_status == raw_based.pool_status, code
        # 引用回到这一拍的观测行与原文
        assert linked.confirmation_refs == ((second, _ms(T0 + MIN), sha),)
        assert linked.content_hashes == (sha,)
        assert sha in raw_based.content_hashes
    assert confirmed.market("had") is not None
    assert confirmed.market("had").parlay_confirmation_refs == (  # type: ignore[union-attr]
        (second, _ms(T0 + MIN), sha),
    )
    assert confirmed.parlay_formulas == replayed.parlay_formulas
    assert confirmed.parlay_formulas == {"had": frozenset({"2x1", "8x1", "Single"})}


def test_confirmation_menu_does_not_touch_raw(db, tmp_path: Path) -> None:
    """原文整份不可得（目录不存在）时，确认关联读口照常给出同拍价。"""
    _capture(db, tmp_path, _switched_payload("101", update="20:00:00"), T0)
    obs = db.execute(
        "SELECT MAX(id) FROM quote_observations WHERE source='sporttery'"
    ).fetchone()[0]
    fid = _fixture_id(db, "101")
    assert jc_menu.menu_at_anchor(db, tmp_path / "gone", fid, _ms(T0 + MIN)) is None
    confirmed = jc_menu.confirmed_menu(db, int(obs), fid)
    assert confirmed is not None
    had = confirmed.market("had")
    assert had is not None
    assert had.prices == {"h": 2.1, "d": 3.2, "a": 3.4}


def test_confirmation_menu_flags_ambiguous_natural_key(db, tmp_path: Path) -> None:
    """自然键歧义（同价钟下同一选项两个价）fail-closed：该玩法不进菜单并计数。"""
    _capture(db, tmp_path, _switched_payload("101", update="20:00:00"), T0)
    obs = int(
        db.execute(
            "SELECT MAX(id) FROM quote_observations WHERE source='sporttery'"
        ).fetchone()[0]
    )
    fid = _fixture_id(db, "101")
    # 手工塞一行同自然键前缀、不同价的快照（现实中未观测到，防御）
    db.execute(
        """
        INSERT OR IGNORE INTO odds_snapshots
            (fixture_id, market_code, selection_code, source, purpose, odds,
             captured_at, observed_at, created_at)
        VALUES (?, 'had', 'h', 'sporttery', 'backtest', 9.9,
                '2026-10-17T12:00:00+00:00', '2026-10-17T10:00:00+00:00',
                '2026-10-17T10:00:00+00:00')
        """,
        (fid,),
    )
    db.commit()
    confirmed = jc_menu.confirmed_menu(db, obs, fid)
    assert confirmed is not None
    assert "had" not in confirmed.markets
    assert confirmed.skipped == {"ambiguous_natural_key": 1}
    assert confirmed.market("ttg") is not None  # 其余玩法照常


def test_v7_ticket_reader_uses_one_published_page_and_actual_clocks(db, tmp_path):
    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply
    from goalx_backend.data.selection import Unpriced

    now = T0 + timedelta(hours=2)
    payload = _switched_payload("101", formulas={"had": ["2x1", "4x1"]})
    oid = _capture(db, tmp_path, payload, now)
    fid = _fixture_id(db, "101")
    page = decision_supply.menu_receipt(db, now)
    assert page
    assert page.oid == oid
    assert page.seen == now
    book = decision.read_book(db, now)
    assert len(book) == 54
    assert all(isinstance(item.value, Unpriced) for item in book.values())
    v = book[fid, "had", "h"].value
    assert v.quote_published_at_utc == now == v.quote_confirmed_at_utc
    assert v.ticket_accepted_at_utc is None
    assert "missing_reference" in v.reasons
    assert not decision.read_book(db, now - timedelta(seconds=1))
    assert decision.read_book(db, now + MIN)
    assert not decision.read_book(db, now + MIN + timedelta(seconds=1))
    _capture(db, tmp_path, _payload(), now + timedelta(seconds=1))
    assert not decision.read_book(db, now + timedelta(seconds=2))
    assert decision.read_book(db, now)[fid, "had", "h"].value == v


def test_official_page_play_permissions_and_early_close_are_independent(db, tmp_path):
    from goalx_backend.betting import decision

    now = T0 + timedelta(hours=2)
    payload = _switched_payload("101", formulas={"had": ["2x1", "4x1"]})
    plays = payload["value"]["matchInfoList"][0]["subMatchList"][0]["poolList"]
    plays[1]["poolStatus"] = "Suspended"
    del plays[2]["poolStatus"]
    plays[3].update(poolCloseDate="2026-10-17", poolCloseTime="20:00:00")
    _capture(db, tmp_path, payload, now)
    fid = _fixture_id(db, "101")
    book = decision.read_book(db, now)
    assert not book[fid, "had", "h"].value.reasons[0].startswith("sale")
    assert "pool_status_not_selling" in book[fid, "hhad", "h"].value.reasons
    assert "sale_status_unknown" in book[fid, "ttg", "2"].value.reasons
    assert "decision_past_salestop" in book[fid, "crs", "2:1"].value.reasons


@pytest.mark.parametrize("reverse", [False, True])
def test_same_tick_menu_conflict_and_next_microsecond(db, tmp_path, reverse):
    from goalx_backend.data.decision_supply import menu_receipt

    t = T0 + timedelta(hours=2, microseconds=123)
    a = _switched_payload("101")
    b = _switched_payload("101", had=("2.11", "3.20", "3.40"))
    if reverse:
        a, b = b, a
    _capture(db, tmp_path, a, t)
    _capture(db, tmp_path, a, t)
    assert menu_receipt(db, t)
    _capture(db, tmp_path, b, t)
    assert menu_receipt(db, t) is None
    later = t + timedelta(microseconds=1)
    page = _capture(db, tmp_path, a, later)
    assert menu_receipt(db, t) is None
    actual = menu_receipt(db, later)
    assert actual is not None
    assert actual.oid == page
    assert actual.seen == later


def test_fixed_anchor_uses_published_menu_and_honors_removal(db, tmp_path):
    import json

    from goalx_backend.data import ops_sentinel
    from goalx_backend.evaluation import baseline_freeze as bf

    now = T0 + timedelta(hours=2)
    oid = _capture(
        db, tmp_path, _switched_payload("101", formulas={"had": ["2x1"]}), now
    )
    later = now + timedelta(seconds=2)
    _capture(db, tmp_path, _payload(), later)
    stats = bf.freeze_anchor_baselines(
        db, anchor_label="16:30", business_date="2026-10-17", cutoff_at=now.isoformat()
    )
    assert stats.jc_frozen == 1
    record = db.execute(
        "SELECT evidence FROM market_baseline_snapshots WHERE source='jc_official'"
    ).fetchone()
    assert json.loads(record[0])["observation_id"] == oid
    stats = bf.freeze_anchor_baselines(
        db,
        anchor_label="21:00",
        business_date="2026-10-17",
        cutoff_at=later.isoformat(),
    )
    assert stats.jc_absent == 1
    for at, expected in ((now, 100.0), (later, 0.0)):
        matrix = ops_sentinel.anchor_coverage_matrix(db, weekly_axes=[], now=at)
        assert matrix["competitions"][0]["jc_pct"] == expected


def test_match_stop_supersedes_a_still_fresh_play(db, tmp_path):
    from goalx_backend.data import decision_supply, decision_window

    now = T0 + timedelta(hours=2)
    _capture(db, tmp_path, _switched_payload("101", formulas={"had": ["2x1"]}), now)
    fid = _fixture_id(db, "101")
    later = now + timedelta(seconds=15)
    db.execute(
        """INSERT INTO sale_statuses(fixture_id,market_code,sale_state,
        observed_at,created_at) VALUES (?,NULL,'stopped',?,?)""",
        (fid, later.isoformat(), later.isoformat()),
    )
    db.commit()
    page = decision_supply.menu_receipt(db, later)
    assert page
    before = decision_window.official_face(db, page, fid, now)
    after = decision_window.official_face(db, page, fid, later)
    assert before is not None
    assert after is not None
    assert before.menu.markets["had"].sale_state == "on_sale"
    assert after.menu.markets["had"].sale_state == "stopped"
