"""同锚菜单重建（data/jc_menu）：前向原文回放与历史 Silver 两口径的行为断言。"""

from __future__ import annotations

import gzip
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
from goalx_backend.models import ObservationInput, ObservationPurpose, SaleStatusInput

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
    sell_status: int | None = None,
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
    assert had.parlay_eligible is None  # 过关许可无数据源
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
        argparse.Namespace(window_minutes=15, fixture_id=None, out=str(out)),
        settings=settings,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["by_market"]["had"]["grid_complete"] == 1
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
    import json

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
