"""
源T silver 层第一张表：fixture_universe（票 55/56 线切片 14）。

silver 四件套（ADR-0011 决策 4）之骨架：从 bronze 批量重物化、带版本戳
（SILVER_VERSION，投影规则变更时递增）、season/competition 分区（季为
外层——查询主裁剪维度是季，切片 14 裁定并回写 ADR）、文件内按 kickoff+sid
排序、重建幂等（整树重写：目标分区写 tmp 后
原子替换，缺席旧分区删除——联赛更名/赛季滚动天然清理）。

fixture_universe（spec story 12）：sid × 联赛 × 赛季 × 开球 × 主客 ×
赛果——轨迹数据的 join 地基、对账的场次全集。唯一输入 = bronze day_page
行（一行=一日 CorpusScope 完场清单），本地重物化零网络。

开球解析（实测钉死，2026-09 真树六日页）：页日期 D 的标签只有两种形态——
`D日HH:MM`（晚间场）与 `(D+1)日HH:MM`（凌晨场）；其余视为异常跳行计数。
开球为站点墙钟（北京），无时区——研究面统一口径使用（ADR-0010 三时间：
published_at 语义）。赛季按开球日 8 月界切（8/1-次年 7/31，与夜班季窗
一致）；欧战资格赛/正赛同名随行——stage 列按开球月窗口派生（7/8 月=
资格赛，9 月起=正赛）。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# （pyarrow 无官方 stub，同 dc_model/xg_dc 先例）

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct
from goalx_backend.data.leagues import apac_early_label_of
from goalx_backend.db import utc_now_iso

SILVER_VERSION = "silver_fixture_v1"
FIXTURE_DATASET = "fixture_universe"
APAC_SILVER_VERSION = "silver_apac_fixture_v1"
APAC_FIXTURE_DATASET = "apac_fixture_universe"
APAC_SCOPE_TIER = "apac_early5"
# 欧战正赛（联赛阶段）9 月开打，7/8 月同名行 = 资格赛（research/20 §九）
EURO_COMPETITIONS = ("欧冠杯", "欧罗巴杯")
EURO_QUALIFIER_MONTHS = (7, 8)
STAGE_LEAGUE = "league"
STAGE_QUALIFIER = "qualifier"
STAGE_MAIN = "main"
_SCORE_PARTS = 2  # "h-a" 两段

_KICKOFF_RE = re.compile(r"(\d{1,2})日(\d{2}):(\d{2})")

_FIXTURE_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("league", pa.string()),
        pa.field("kickoff", pa.timestamp("ms")),  # 站点墙钟（北京），naive
        pa.field("home", pa.string()),
        pa.field("away", pa.string()),
        pa.field("home_goals", pa.int16()),
        pa.field("away_goals", pa.int16()),
        pa.field("stage", pa.string()),  # league/qualifier/main
        pa.field("day", pa.string()),  # 页日期（审计回溯：开球由页日+标签解出）
    ]
)

_APAC_FIXTURE_SCHEMA = pa.schema(
    [
        *_FIXTURE_SCHEMA,
        pa.field("scope_tier", pa.string()),  # 固定 "apac_early5"，与欧洲 15 赛事隔离
    ]
)


@dataclass
class SilverFixtureReport:
    """一次 fixture_universe 重物化报告（CLI/coverage 摘要口径）。"""

    silver_version: str = SILVER_VERSION
    rows: int = 0
    day_pages: int = 0  # 消费的 bronze 日页行数
    skipped_anomaly: int = 0  # 开球标签两形态之外的行（跳行留痕）
    partitions: int = 0
    stale_partitions_removed: int = 0
    seasons: dict[str, int] = field(default_factory=dict)
    built_at: str = ""


def resolve_kickoff(day: date, label: str) -> datetime | None:
    """页日期 + 开球标签 → 开球时刻（两形态之外 None，异常留痕）。"""
    found = _KICKOFF_RE.fullmatch(label)
    if found is None:
        return None
    label_day, hour, minute = (int(g) for g in found.groups())
    if label_day == day.day:
        anchor = day
    elif label_day == (day + timedelta(days=1)).day:
        anchor = day + timedelta(days=1)  # 凌晨场：标签日 = 页日期+1
    else:
        return None
    return datetime(anchor.year, anchor.month, anchor.day, hour, minute)


def _stage(league: str, kickoff: datetime) -> str:
    """联赛行 league；欧战按开球月窗口分资格赛/正赛。"""
    if league not in EURO_COMPETITIONS:
        return STAGE_LEAGUE
    return STAGE_QUALIFIER if kickoff.month in EURO_QUALIFIER_MONTHS else STAGE_MAIN


def _match_score(score: str) -> tuple[int, int] | None:
    """比分 "h-a" → (主, 客)； malformed 返回 None（异常口径与开球一致）。"""
    parts = score.split("-")
    if len(parts) != _SCORE_PARTS:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def fixture_rows(store: CorpusStore) -> tuple[list[dict[str, object]], int, int]:
    """
    Bronze day_page（当前解析器版本）→ 规范 fixture 行。

    两级去重：日页行按页日期取 fetched_at 最新（append-only 重跑回补）；
    场次 sid 全站唯一——同 sid 跨日页重复出现时同样取最新页（站点极少
    重挂场次，防御性去重）。开球两形态/比分解析失败均跳行计数留痕。
    返回 (行集, 日页数, 异常跳行数)。
    """
    return fixture_rows_from(
        silver.latest_bronze_rows(
            store,
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            srct.BRONZE_VERSIONS[srct.DAY_DATASET],
        )
    )


_CST = timezone(timedelta(hours=8))  # 北京墙钟（与 fixtures/映射层同口径）


def _live_league(label: str) -> str:
    """
    当期班原标签 → 分区名。

    范围同义原标签（如「瑞典超」）与亚太早场原标签（如「澳洲甲」「韩职」）
    归一到规范赛事名，免得 odds/xg 分区因标签同义词裂开。
    """
    return srct.scope_label(label) or apac_early_label_of(label) or label or "live"


def shift_live_rows(store: CorpusStore) -> list[dict[str, object]]:
    """
    当期班 ``srct_shift_matches`` → odds 元数据形态行（odds-read-switch 票 03）。

    在售场 fixture_universe 锚定前的孤儿兜底：kickoff_utc（ISO UTC）→
    北京 naive（fixture_rows 同口径）；league 用当期班档期面。只喂 odds
    分区/开球列，**不进 fixture_universe**（赛果域真值仍是日页）。
    """
    out: list[dict[str, object]] = []
    for sid, row in store.shift_matches().items():
        kickoff_utc = row.get("kickoff_utc")
        if not isinstance(kickoff_utc, str) or not kickoff_utc:
            continue
        try:
            moment = datetime.fromisoformat(kickoff_utc)
        except ValueError:
            continue
        if moment.tzinfo is None:  # 列名即 UTC；naive 视为畸形跳行
            continue
        naive = moment.astimezone(_CST).replace(tzinfo=None)
        out.append(
            {
                "sid": str(sid),
                "league": _live_league(str(row.get("league") or "")),
                "kickoff": naive,
                "day": naive.date().isoformat(),
            }
        )
    return out


def merged_odds_meta(
    store: CorpusStore,
) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]]]:
    """
    Odds 合并元数据（票 03 单一出处）→ ``(meta, live_only)``。

    ``meta`` = 日页 fixture 行 ∪ 当期班兜底行（日页同名 sid 恒胜）；
    ``live_only`` = 仅由当期班兜底的行（迁出分区推导要——live 锚→日页
    接管时旧分区在 ``live_only`` 里，不在日页 ``old_meta`` 里）。全量/
    增量同出处，分区判定一致（孤儿迁移字节级对齐不变量）。
    """
    meta = {str(row["sid"]): row for row in fixture_rows(store)[0]}
    live_only: dict[str, dict[str, object]] = {}
    for row in shift_live_rows(store):
        sid = str(row["sid"])
        if sid not in meta:
            meta[sid] = row
            live_only[sid] = row
    return meta, live_only


def fixture_rows_with_live(store: CorpusStore) -> list[dict[str, object]]:
    """合并元数据行集（srct_odds 全量默认路径接缝；增量侧走 merged_odds_meta）。"""
    meta, _ = merged_odds_meta(store)
    return list(meta.values())


def fixture_rows_from(
    latest_day: dict[str, dict[str, object]],
) -> tuple[list[dict[str, object]], int, int]:
    """
    日页 bronze 行集（sid=日期 → 最新行）→ 规范 fixture 行（纯函数）。

    去重/跳行语义同 fixture_rows；拆出供增量侧做"排除新日页后的旧元数据"
    复算（票 11：重挂场次的迁移出分区并入触及集）。
    """
    latest_match: dict[str, dict[str, object]] = {}
    fixtures: list[dict[str, object]] = []
    skipped = 0
    # 倒序遍历（最新页先注册先赢）；终序由上游 kickoff+sid 排序统一
    for day_str, row in sorted(latest_day.items(), reverse=True):
        day = date.fromisoformat(day_str)
        payload = row.get("payload")
        matches = payload.get("matches", []) if isinstance(payload, dict) else []
        for match in matches:
            sid = str(match["sid"])
            if sid in latest_match:  # 旧页重挂行：最新页已收编
                continue
            latest_match[sid] = match
            kickoff = resolve_kickoff(day, str(match.get("kickoff_label", "")))
            goals = _match_score(str(match.get("score", "")))
            if kickoff is None or goals is None:
                skipped += 1
                continue
            fixtures.append(
                {
                    "sid": sid,
                    "league": str(match["league"]),
                    "kickoff": kickoff,
                    "home": str(match["home"]),
                    "away": str(match["away"]),
                    "home_goals": goals[0],
                    "away_goals": goals[1],
                    "stage": _stage(str(match["league"]), kickoff),
                    "day": day_str,
                }
            )
    return fixtures, len(latest_day), skipped


def _write_fixture_dataset(
    root: Path,
    fixtures: list[dict[str, object]],
    *,
    schema: pa.Schema,
    silver_version: str,
    bronze_version: str | None,
    report: SilverFixtureReport,
) -> SilverFixtureReport:
    fixtures.sort(key=lambda r: (r["kickoff"], str(r["sid"])))  # 文件内序
    grouped: dict[tuple[str, str], list[dict[str, object]]] = {}
    for row in fixtures:
        season = silver.season_of(cast(datetime, row["kickoff"]))
        grouped.setdefault((season, str(row["league"])), []).append(row)
    target_dirs: set[Path] = set()
    for (season, league), rows in sorted(grouped.items()):
        part = root / f"season={season}" / f"competition={league}"
        silver.write_partition(part, rows, schema)
        target_dirs.add(part)
        report.seasons[season] = report.seasons.get(season, 0) + len(rows)
    report.rows = len(fixtures)
    report.partitions = len(target_dirs)
    report.stale_partitions_removed = silver.remove_stale(root, target_dirs)
    meta: dict[str, object] = {
        "silver_version": silver_version,
        "built_at": report.built_at,
        "rows": report.rows,
        "day_pages": report.day_pages,
        "skipped_anomaly": report.skipped_anomaly,
        "partitions": report.partitions,
        "seasons": report.seasons,
    }
    if bronze_version is not None:
        meta["bronze_version"] = bronze_version
    silver.write_dataset_meta(root, meta)
    return report


def build_fixture_universe(store: CorpusStore) -> SilverFixtureReport:
    """重物化 silver fixture_universe（幂等：同输入字节级重建）。"""
    fixtures, day_pages, skipped = fixture_rows(store)
    report = SilverFixtureReport(
        day_pages=day_pages,
        skipped_anomaly=skipped,
        built_at=utc_now_iso(),
    )
    return _write_fixture_dataset(
        _fixture_root(store),
        fixtures,
        schema=_FIXTURE_SCHEMA,
        silver_version=SILVER_VERSION,
        bronze_version=srct.BRONZE_VERSIONS[srct.DAY_DATASET],
        report=report,
    )


_APAC_STATE_FILENAME = ".apac_state.json"


def _parse_apac_day_page(
    store: CorpusStore, day_str: str
) -> tuple[bool, list[tuple[str, dict[str, object] | None]]]:
    """Read and parse one raw ``day_page`` for ``apac_early5`` matches."""
    body = store.read_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, day_str, ext=".htm")
    html = srct.decode_day_page(body)
    if srct.is_content_404(html):
        return False, []
    day = date.fromisoformat(day_str)
    seen_on_page: set[str] = set()
    parsed: list[tuple[str, dict[str, object] | None]] = []
    for match in srct.parse_over_page(html):
        canonical_league = apac_early_label_of(match.league)
        if canonical_league is None:
            continue
        sid = str(match.sid)
        if sid in seen_on_page:
            continue
        seen_on_page.add(sid)
        kickoff = resolve_kickoff(day, match.kickoff_label)
        goals = _match_score(match.score)
        if kickoff is None or goals is None:
            parsed.append((sid, None))
            continue
        parsed.append(
            (
                sid,
                {
                    "sid": sid,
                    "league": canonical_league,
                    "kickoff": kickoff,
                    "home": match.home,
                    "away": match.away,
                    "home_goals": goals[0],
                    "away_goals": goals[1],
                    "stage": _stage(canonical_league, kickoff),
                    "day": day_str,
                    "scope_tier": APAC_SCOPE_TIER,
                },
            )
        )
    return True, parsed


def apac_fixture_rows(
    store: CorpusStore,
) -> tuple[list[dict[str, object]], int, int]:
    """
    Raw day_page 归档 → 亚太早场五赛事完场行（零网络，隔离于欧洲 15 项）。

    按页日期倒序去重（最新页先注册先赢），仅保留
    ``apac_early_label_of(league) is not None`` 的男足主力早场赛事，
    ``league`` 归一到规范中文名并写入 ``scope_tier="apac_early5"``。
    """
    day_keys = sorted(
        store.raw_keys(srct.SRCT_PROVIDER, srct.DAY_DATASET), reverse=True
    )
    latest_match: set[str] = set()
    fixtures: list[dict[str, object]] = []
    day_pages = 0
    skipped = 0
    for day_str in day_keys:
        is_valid, items = _parse_apac_day_page(store, day_str)
        if not is_valid:
            continue
        day_pages += 1
        for sid, row in items:
            if sid in latest_match:
                continue
            latest_match.add(sid)
            if row is None:
                skipped += 1
            else:
                fixtures.append(row)
    return fixtures, day_pages, skipped


def _write_apac_state(
    root: Path,
    *,
    last_rowid: int,
    known_keys: set[str],
    valid_days: set[str],
    skipped_sid_day: dict[str, str],
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    payload = {
        "silver_version": APAC_SILVER_VERSION,
        "last_rowid": last_rowid,
        "known_keys": sorted(known_keys),
        "valid_days": sorted(valid_days),
        "skipped_sid_day": dict(sorted(skipped_sid_day.items())),
    }
    (root / _APAC_STATE_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _read_apac_state(root: Path) -> dict[str, object] | None:
    path = root / _APAC_STATE_FILENAME
    if not path.is_file():
        return None
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("silver_version") != APAC_SILVER_VERSION:
        return None
    return raw


def _load_existing_apac_partitions(
    root: Path,
) -> dict[tuple[str, str], list[dict[str, object]]] | None:
    if not root.exists():
        return {}
    by_part: dict[tuple[str, str], list[dict[str, object]]] = {}
    for pq_path in sorted(root.glob("season=*/competition=*/data.parquet")):
        season_dir = pq_path.parent.parent.name
        comp_dir = pq_path.parent.name
        if not (
            season_dir.startswith("season=") and comp_dir.startswith("competition=")
        ):
            return None
        key = (
            season_dir.removeprefix("season="),
            comp_dir.removeprefix("competition="),
        )
        try:
            table = pq.read_table(pq_path)
        except (OSError, pa.ArrowInvalid):
            return None
        rows: list[dict[str, object]] = []
        for item in table.to_pylist():
            rows.append(
                {
                    "sid": str(item["sid"]),
                    "league": str(item["league"]),
                    "kickoff": item["kickoff"],
                    "home": str(item["home"]),
                    "away": str(item["away"]),
                    "home_goals": int(item["home_goals"]),
                    "away_goals": int(item["away_goals"]),
                    "stage": str(item["stage"]),
                    "day": str(item["day"]),
                    "scope_tier": str(item["scope_tier"]),
                }
            )
        rows.sort(key=lambda r: (r["kickoff"], str(r["sid"])))
        by_part[key] = rows
    return by_part


def _build_apac_full(
    store: CorpusStore,
    root: Path,
    ledger: list[tuple[int, str, str]],
) -> SilverFixtureReport:
    day_keys = sorted((key for _rid, key, _sha in ledger), reverse=True)
    latest_match: set[str] = set()
    fixtures: list[dict[str, object]] = []
    valid_days: set[str] = set()
    skipped_sid_day: dict[str, str] = {}
    for day_str in day_keys:
        is_valid, items = _parse_apac_day_page(store, day_str)
        if not is_valid:
            continue
        valid_days.add(day_str)
        for sid, row in items:
            if sid in latest_match:
                continue
            latest_match.add(sid)
            if row is None:
                skipped_sid_day[sid] = day_str
            else:
                fixtures.append(row)
    report = SilverFixtureReport(
        silver_version=APAC_SILVER_VERSION,
        day_pages=len(valid_days),
        skipped_anomaly=len(skipped_sid_day),
        built_at=utc_now_iso(),
    )
    out = _write_fixture_dataset(
        root,
        fixtures,
        schema=_APAC_FIXTURE_SCHEMA,
        silver_version=APAC_SILVER_VERSION,
        bronze_version=None,
        report=report,
    )
    max_rowid = max((rid for rid, _k, _s in ledger), default=0)
    _write_apac_state(
        root,
        last_rowid=max_rowid,
        known_keys={k for _r, k, _s in ledger},
        valid_days=valid_days,
        skipped_sid_day=skipped_sid_day,
    )
    return out


def _apply_apac_incremental(  # noqa: C901, PLR0912, PLR0915
    store: CorpusStore,
    root: Path,
    ledger: list[tuple[int, str, str]],
    state: dict[str, object],
    old_by_part: dict[tuple[str, str], list[dict[str, object]]],
) -> SilverFixtureReport | None:
    raw_last = state.get("last_rowid")
    if not isinstance(raw_last, int) or isinstance(raw_last, bool):
        return None
    raw_known = state.get("known_keys")
    raw_valid = state.get("valid_days")
    raw_skipped = state.get("skipped_sid_day")
    if (
        not isinstance(raw_known, list)
        or not isinstance(raw_valid, list)
        or not isinstance(raw_skipped, dict)
    ):
        return None
    prev_keys = {str(k) for k in raw_known}
    current_keys = {k for _rid, k, _sha in ledger}
    if not prev_keys.issubset(current_keys):
        return None
    changed_keys = [k for rid, k, _sha in ledger if rid > raw_last]
    valid_days = {str(k) for k in raw_valid}
    skipped_sid_day = {str(k): str(v) for k, v in raw_skipped.items()}
    max_rowid = max((rid for rid, _k, _s in ledger), default=0)
    if not changed_keys:
        seasons: dict[str, int] = {}
        total_rows = 0
        for (season, _comp), rows in old_by_part.items():
            seasons[season] = seasons.get(season, 0) + len(rows)
            total_rows += len(rows)
        return SilverFixtureReport(
            silver_version=APAC_SILVER_VERSION,
            rows=total_rows,
            day_pages=len(valid_days),
            skipped_anomaly=len(skipped_sid_day),
            partitions=len(old_by_part),
            stale_partitions_removed=0,
            seasons=seasons,
            built_at=str(silver.read_dataset_meta(root).get("built_at") or ""),
        )
    by_sid: dict[str, dict[str, object]] = {
        str(r["sid"]): r for rows in old_by_part.values() for r in rows
    }
    changed_set = set(changed_keys)
    evicted_sids: set[str] = set()
    for sid in [s for s, r in by_sid.items() if str(r["day"]) in changed_set]:
        evicted_sids.add(sid)
        del by_sid[sid]
    for sid in [s for s, d in skipped_sid_day.items() if d in changed_set]:
        evicted_sids.add(sid)
        del skipped_sid_day[sid]

    for day_str in sorted(changed_set, reverse=True):
        is_valid, items = _parse_apac_day_page(store, day_str)
        if not is_valid:
            valid_days.discard(day_str)
            continue
        valid_days.add(day_str)
        for sid, row in items:
            win_day = (
                str(by_sid[sid]["day"]) if sid in by_sid else skipped_sid_day.get(sid)
            )
            if win_day is not None and win_day > day_str:
                continue
            by_sid.pop(sid, None)
            skipped_sid_day.pop(sid, None)
            if row is None:
                skipped_sid_day[sid] = day_str
            else:
                by_sid[sid] = row

    if (changed_set & prev_keys) and (
        evicted_sids - (set(by_sid) | set(skipped_sid_day))
    ):
        return None

    new_by_part: dict[tuple[str, str], list[dict[str, object]]] = {}
    for row in by_sid.values():
        season = silver.season_of(cast(datetime, row["kickoff"]))
        new_by_part.setdefault((season, str(row["league"])), []).append(row)
    for part_rows in new_by_part.values():
        part_rows.sort(key=lambda r: (r["kickoff"], str(r["sid"])))

    for (season, league), part_rows in sorted(new_by_part.items()):
        if old_by_part.get((season, league)) != part_rows:
            part_dir = root / f"season={season}" / f"competition={league}"
            silver.write_partition(part_dir, part_rows, _APAC_FIXTURE_SCHEMA)

    removed = 0
    for season, league in sorted(set(old_by_part) - set(new_by_part)):
        part_dir = root / f"season={season}" / f"competition={league}"
        if silver.delete_partition_dir(part_dir):
            removed += 1

    seasons = {}
    for (season, _league), part_rows in sorted(new_by_part.items()):
        seasons[season] = seasons.get(season, 0) + len(part_rows)
    report = SilverFixtureReport(
        silver_version=APAC_SILVER_VERSION,
        rows=len(by_sid),
        day_pages=len(valid_days),
        skipped_anomaly=len(skipped_sid_day),
        partitions=len(new_by_part),
        stale_partitions_removed=removed,
        seasons=seasons,
        built_at=utc_now_iso(),
    )
    silver.write_dataset_meta(
        root,
        {
            "silver_version": APAC_SILVER_VERSION,
            "built_at": report.built_at,
            "rows": report.rows,
            "day_pages": report.day_pages,
            "skipped_anomaly": report.skipped_anomaly,
            "partitions": report.partitions,
            "seasons": report.seasons,
        },
    )
    _write_apac_state(
        root,
        last_rowid=max_rowid,
        known_keys=current_keys,
        valid_days=valid_days,
        skipped_sid_day=skipped_sid_day,
    )
    return report


def build_apac_fixture_universe(
    store: CorpusStore, *, full: bool = False
) -> SilverFixtureReport:
    """重物化独立 silver apac_fixture_universe（默认增量，full=True 全量重扫）。"""
    root = store.silver_path(srct.SRCT_PROVIDER, APAC_FIXTURE_DATASET)
    ledger = store.raw_dataset_rowids(srct.SRCT_PROVIDER, srct.DAY_DATASET)
    if not full:
        state = _read_apac_state(root)
        meta = silver.read_dataset_meta(root)
        if state is not None and meta.get("silver_version") == APAC_SILVER_VERSION:
            old_by_part = _load_existing_apac_partitions(root)
            if old_by_part is not None:
                inc = _apply_apac_incremental(store, root, ledger, state, old_by_part)
                if inc is not None:
                    return inc
    return _build_apac_full(store, root, ledger)


def sid_team_names(duck_con: duckdb.DuckDBPyConnection) -> dict[str, tuple[str, str]]:
    """
    Corpus duckdb fixture_universe → sid→(home, away)（表属主读口）。

    ADR-0008 SQL 属主纪律（fixture_universe 属主=srct_silver）；E-70 回补
    账 meta 缺位行的 corpus 兜底归属输入（srct.backfill_detail_lineups
    ``sid_teams``，correctness F4）。
    """
    rows = duck_con.execute("SELECT sid, home, away FROM fixture_universe").fetchall()
    return {str(sid): (str(home), str(away)) for sid, home, away in rows}


# ---- day_catalog（批 1，srct-identity-repair）：全赛事轻量比赛目录 ----
# 与 fixture_universe 的本质差 = 输入不经 filter_scope（raw 日页原件直读）：
# 瑞典超 2,623 sid 消失根因是 CorpusScope 字面量「瑞超」≠日页标签「瑞典超」，
# 目录层原样保留全部赛事标签（含女足/次级/杯赛，spec story 3 反例——
# 前缀匹配会把瑞典女超/瑞典甲混进来，精确标签各归各）。身份面不许丢 sid：
# 开球标签异常行保留（kickoff 置空计数留痕），fixture_universe 的整行跳过
# 只属于银层完场面。

CATALOG_DATASET = "day_catalog"
CATALOG_SILVER_VERSION = "silver_day_catalog_v1"

_CATALOG_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("league", pa.string()),  # 日页赛事标签原样（不做映射）
        pa.field("kickoff", pa.timestamp("ms")),  # 站点墙钟（北京）naive；异常行 None
        pa.field("home", pa.string()),
        pa.field("away", pa.string()),
        pa.field("home_goals", pa.int16()),
        pa.field("away_goals", pa.int16()),
        pa.field("stage", pa.string()),
        pa.field("day", pa.string()),  # 最近承载该 sid 的业务日（原件定位）
        pa.field("first_day", pa.string()),  # 首见业务日（改期前时刻留痕）
        pa.field("appearances", pa.int32()),  # 承载页数（>1=重挂/改期线索）
    ]
)


@dataclass
class SilverCatalogReport:
    """一次 day_catalog 重物化报告（批 1 对账口径）。"""

    silver_version: str = CATALOG_SILVER_VERSION
    rows: int = 0
    day_pages: int = 0  # 消费的 raw 日页数（404 伪 200 页除外）
    pages_content_404: int = 0
    kickoff_anomaly: int = 0  # 开球标签两形态之外、身份保留的行
    shape_skips: int = 0  # 完赛标记在而形状解析失败的行（parse_over_page 出参）
    multi_appearance_sids: int = 0
    seasons: dict[str, int] = field(default_factory=dict)
    built_at: str = ""
    degraded: str | None = None


def catalog_rows(
    store: CorpusStore,
) -> tuple[list[dict[str, object]], SilverCatalogReport]:
    """
    Raw 日页全集 → 目录行（无 CorpusScope 过滤；零网络本地重解析）。

    去重语义与 fixture_rows 同族但有身份面差异：sid 全站唯一，跨页再现
    （改期重挂）取**最新页**行，首见日/出现次数列留痕——spec「保留原
    时刻、修订时刻及其来源」。升序扫页、后页覆写=确定性。开球异常行
    保留（kickoff/goals 置空）。404 伪 200 页跳页计数。
    """
    report = SilverCatalogReport(built_at=utc_now_iso())
    latest: dict[str, dict[str, object]] = {}
    first_day: dict[str, str] = {}
    appearances: dict[str, int] = {}
    for key in store.raw_keys(srct.SRCT_PROVIDER, srct.DAY_DATASET):
        body = store.read_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, key, ext=".htm")
        html = srct.decode_day_page(body)
        if srct.is_content_404(html):
            report.pages_content_404 += 1
            continue
        report.day_pages += 1
        shape_skips: list[int] = []
        for match in srct.parse_over_page(html, shape_skips=shape_skips):
            sid = match.sid
            kickoff = resolve_kickoff(date.fromisoformat(key), match.kickoff_label)
            if kickoff is None:
                report.kickoff_anomaly += 1
            goals = _match_score(match.score)
            appearances[sid] = appearances.get(sid, 0) + 1
            first_day.setdefault(sid, key)
            latest[sid] = {
                "sid": sid,
                "league": match.league,
                "kickoff": kickoff,
                "home": match.home,
                "away": match.away,
                "home_goals": None if goals is None else goals[0],
                "away_goals": None if goals is None else goals[1],
                "stage": _stage(match.league, kickoff) if kickoff is not None else None,
                "day": key,
                "first_day": first_day[sid],
                "appearances": appearances[sid],
            }
        report.shape_skips += len(shape_skips)
    rows = sorted(latest.values(), key=lambda r: (str(r["sid"]),))
    for row in rows:
        if int(str(row["appearances"])) > 1:
            report.multi_appearance_sids += 1
    report.rows = len(rows)
    return rows, report


def build_day_catalog(store: CorpusStore) -> SilverCatalogReport:
    """
    重物化 silver day_catalog（幂等字节级重建）。

    单文件数据集（``write_dataset_file``）：1.7M 行身份全集不按联赛分区
    ——3,435 个赛事标签×11 季会让 parquet 碎成万级小文件，而消费方（身份
    桥）总是全量装载，分区裁剪零收益。季账（seasons）仍按开球季统计，
    开球异常行退业务日归属（确定性；只影响季账，不进桥键）。
    """
    rows, report = catalog_rows(store)
    rows.sort(
        key=lambda r: (
            cast("datetime", r["kickoff"])
            if r["kickoff"] is not None
            else datetime.min,
            str(r["sid"]),
        )
    )
    for row in rows:
        season = silver.season_of_kickoff_or_day(
            cast("datetime | None", row["kickoff"]), str(row["day"])
        )
        report.seasons[season] = report.seasons.get(season, 0) + 1
    root = store.silver_path(srct.SRCT_PROVIDER, CATALOG_DATASET)
    if not rows and (root / "data.parquet").is_file():
        existing_meta = silver.read_dataset_meta(root)
        raw_existing_rows = existing_meta.get("rows")
        existing_rows = (
            raw_existing_rows
            if isinstance(raw_existing_rows, int)
            and not isinstance(raw_existing_rows, bool)
            and raw_existing_rows > 0
            else silver.parquet_num_rows(root / "data.parquet")
        )
        if existing_rows > 0:
            report.degraded = (
                f"raw_day_catalog_empty_preserved_existing(rows={existing_rows})"
            )
            return report
    silver.write_dataset_file(root, rows, _CATALOG_SCHEMA)
    silver.write_dataset_meta(
        root,
        {
            "silver_version": CATALOG_SILVER_VERSION,
            "built_at": report.built_at,
            "rows": report.rows,
            "day_pages": report.day_pages,
            "pages_content_404": report.pages_content_404,
            "kickoff_anomaly": report.kickoff_anomaly,
            "shape_skips": report.shape_skips,
            "multi_appearance_sids": report.multi_appearance_sids,
            "seasons": report.seasons,
        },
    )
    return report


def _fixture_root(store: CorpusStore) -> Path:
    return store.silver_path(srct.SRCT_PROVIDER, FIXTURE_DATASET)


# ---- xg_observation（切片 16）：47 键统计按场 silver，源T 单源口径 ----

XG_DATASET = "xg_observation"
XG_SILVER_VERSION = "silver_xg_v1"
# 标题 xG 扁平列取 EXPECTED_GOALS（预期进球，全五味之总）；其余四味留在
# stats 列内按 kind 保留（键集逐年演进，贴源不砍）
_HEADLINE_KIND = "EXPECTED_GOALS"

_STAT_ITEM = pa.struct(
    [
        pa.field("kind", pa.string()),
        pa.field("name", pa.string()),
        pa.field("home_value", pa.string()),  # 贴源原串（int/float 落串）
        pa.field("away_value", pa.string()),
    ]
)
_XG_SCHEMA = pa.schema(
    [
        pa.field("sid", pa.string()),
        pa.field("has_xg", pa.bool_()),
        pa.field("xg_home", pa.float64()),  # EXPECTED_GOALS 数值化（缺/坏 None）
        pa.field("xg_away", pa.float64()),
        pa.field("stats", pa.list_(_STAT_ITEM)),  # 全键保留（无 xG 场不丢 40+ 键）
        pa.field(
            "fetched_at", pa.string()
        ),  # 观测时刻（bronze 行信封，observed_at 语义）
    ]
)


@dataclass
class SilverXgReport:
    """一次 xg_observation 重物化报告（coverage 摘要口径）。"""

    silver_version: str = XG_SILVER_VERSION
    rows: int = 0
    has_xg_rows: int = 0  # coverage：has_xg=True 场数
    bad_xg_values: int = 0  # EXPECTED_GOALS 在场但值非数值（留 None 计数）
    headline_missing: int = 0  # has_xg=True 但标题键缺席（口径背离信号）
    orphan_sids: int = 0  # 无 fixture 元数据的场（落 _unknown 分区不丢）
    partitions: int = 0
    stale_partitions_removed: int = 0
    seasons: dict[str, int] = field(default_factory=dict)
    built_at: str = ""


def _headline_xg(
    stats: list[dict[str, object]],
) -> tuple[float | None, float | None, bool]:
    """标题 xG：(home, away, 值坏)；键不在场返回 (None, None, False)。"""
    headline = next((i for i in stats if i.get("kind") == _HEADLINE_KIND), None)
    if headline is None:
        return None, None, False
    home, away = (
        silver.to_float(headline.get("home_value")),
        silver.to_float(headline.get("away_value")),
    )
    return home, away, home is None or away is None


def _stat_items(stats: list[dict[str, object]]) -> list[dict[str, str | None]]:
    """47 键贴源投影：值转串、None 保留（键集演进零假设）。"""
    return [
        {
            "kind": str(i.get("kind")),
            "name": str(i.get("name")),
            "home_value": None
            if i.get("home_value") is None
            else str(i.get("home_value")),
            "away_value": None
            if i.get("away_value") is None
            else str(i.get("away_value")),
        }
        for i in stats
    ]


def build_xg_observations(store: CorpusStore) -> SilverXgReport:
    """
    重物化 silver xg_observation（幂等；输入=bronze match_stats 当前版本）。

    一行=一场：has_xg 布尔 + 标题 xG 扁平列 + 全部 47 键 stats 贴源保留。
    赛季/联赛分区取自 fixture_universe 的 sid 元数据（join 地基，spec
    story 12）；无元数据的场落 `season=_unknown/competition=_unknown`
    （不丢数据，计数留痕——含"真孤儿"与 fixture 侧开球/比分解析跳行
    两类，审计看 fixture 报告的 skipped_anomaly 可分口径）。观测时刻 =
    bronze 行信封 fetched_at（列名同义）。
    """
    report = SilverXgReport(built_at=utc_now_iso())
    latest = silver.latest_bronze_rows(
        store,
        srct.SRCT_PROVIDER,
        srct.STATS_DATASET,
        srct.BRONZE_VERSIONS[srct.STATS_DATASET],
    )
    meta, _ = merged_odds_meta(store)
    rows: list[dict[str, object]] = []
    unknown: list[dict[str, object]] = []
    for sid, bronze in sorted(latest.items()):
        payload = bronze.get("payload")
        payload_dict = payload if isinstance(payload, dict) else {}
        stats = payload_dict.get("stats", [])
        has_xg = bool(payload_dict.get("has_xg"))
        xg_home, xg_away, bad = _headline_xg(stats)
        if bad:
            report.bad_xg_values += 1
        if has_xg and not any(i.get("kind") == _HEADLINE_KIND for i in stats):
            # has_xg 口径（任一 XG 键在场）与标题键背离——coverage 对账信号
            report.headline_missing += 1
        row: dict[str, object] = {
            "sid": sid,
            "has_xg": has_xg,
            "xg_home": xg_home,
            "xg_away": xg_away,
            "stats": _stat_items(stats),
            "fetched_at": str(bronze.get("fetched_at")),
        }
        if has_xg:
            report.has_xg_rows += 1
        fixture = meta.get(sid)
        if fixture is None:
            report.orphan_sids += 1
            unknown.append(row)
        else:
            rows.append(row)
    root = store.silver_path(srct.SRCT_PROVIDER, XG_DATASET)
    target_dirs: set[Path] = set()
    grouped: dict[tuple[str, str], list[dict[str, object]]] = {}
    for row in rows:
        fixture = meta[str(row["sid"])]
        season = silver.season_of(cast(datetime, fixture["kickoff"]))
        grouped.setdefault((season, str(fixture["league"])), []).append(row)
    if unknown:
        grouped.setdefault(("_unknown", "_unknown"), []).extend(unknown)
    for (season, league), part_rows in sorted(grouped.items()):
        part_rows.sort(key=lambda r: str(r["sid"]))
        part = root / f"season={season}" / f"competition={league}"
        silver.write_partition(part, part_rows, _XG_SCHEMA)
        target_dirs.add(part)
        report.seasons[season] = report.seasons.get(season, 0) + len(part_rows)
    report.rows = len(rows) + len(unknown)
    report.partitions = len(target_dirs)
    report.stale_partitions_removed = silver.remove_stale(root, target_dirs)
    silver.write_dataset_meta(
        root,
        {
            "silver_version": XG_SILVER_VERSION,
            "bronze_version": srct.BRONZE_VERSIONS[srct.STATS_DATASET],
            "built_at": report.built_at,
            "rows": report.rows,
            "has_xg_rows": report.has_xg_rows,
            "orphan_sids": report.orphan_sids,
            "bad_xg_values": report.bad_xg_values,
            "headline_missing": report.headline_missing,
            "partitions": report.partitions,
            "seasons": report.seasons,
        },
    )
    return report
