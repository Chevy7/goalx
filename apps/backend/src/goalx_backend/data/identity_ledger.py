"""
身份日账的纯逻辑（srct-identity-followup 批 3）：自然日封账、绿判、结案窗。

批 5 观测面原按滚动 24h 窗、以「Bronze 总数 − 面表总数」判处置差额，
并把成功写入的 Odds API 观测数当外呼数——同数不同 ID、只有失败请求、
缺字段日报、漏跑都会被 `all(...) == 0` 判绿（复审）。本模块把封账口径
钉死：

- **封账日**=北京时间已结束的自然日（晨检当日 08:50 出昨天的账）；
- **绿**=`schema_version` 对版 ∧ `complete` ∧ 必需日门齐全 ∧ 全为 0
  ——缺字段、证据缺失、关键任务漏跑一律不计通过；
- **七日结案窗**=连续 7 个完整绿日、覆盖一个完整周末（周六与周日都在
  窗内）、且窗内至少一场走完「发现→锚前确认→同锚合格数据→正式完场」
  的真实新售生命周期；任一日不绿即从该日重新起算。

证据件路径沿用 ``identity_repair.batch5_observe_path``（读写同一出处）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypedDict, cast

from goalx_backend.data.identity_repair import batch5_observe_path
from goalx_backend.data.publications import STATUS_BUILT, STATUS_FAILED

#: 日账结构版本（口径变更时递增；旧版文件按不绿处理，不冒充可比）
#: v3（quant-data-repair 票 06）：关键定拍按**结果**判——窗内只有让位/失败的那一拍
#: 不算跑过（v2 只看有没有证据），生命周期四步各验时间窗
LEDGER_VERSION = 3

#: 关键定拍当天的结果（``runs_of_day`` 的 ``outcome``）
RUN_SUCCESS = "success"  # 各计划拍都跑成（含零新增）
RUN_RECOVERED = "recovered"  # 早拍让位/失败，末拍建成——可核恢复
RUN_DEFERRED = "deferred"  # 末拍只有让位的尝试（少一拍）
RUN_FAILED = "failed"  # 有失败的尝试、末拍没有建成（少一拍）
RUN_MISSED = "missed"  # 末拍没有任何尝试，或不读结果的定拍无证据

#: 必需日门（缺任一键=日报不完整，不计通过）
REQUIRED_GATES = (
    "new_id_disposal_gap",
    "untrusted_into_strict_consumers",
    "odds_api_http_attempts",
    "unaccounted_miss_rows",
    "missed_required_runs",
)

#: 结案窗：连续完整自然日数（须覆盖一个完整周末）
CLOSURE_DAYS = 7
#: ``datetime.weekday()`` 口径的周六/周日（周一=0）
SATURDAY, SUNDAY = 5, 6
_CRON_FIELDS = 5
_DAYS_PER_WEEK = 7
_MINUTES_PER_DAY = 24 * 60

BEIJING = timezone(timedelta(hours=8))


def day_bounds_utc(day: str) -> tuple[str, str]:
    """北京时间自然日 → [起, 止) 的 UTC ISO 界（左闭右开）。"""
    start = datetime.fromisoformat(day).replace(tzinfo=BEIJING).astimezone(UTC)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def previous_day(now: datetime) -> str:
    """北京时间已结束的自然日（``now`` 的北京前一日）。"""
    return (now.astimezone(BEIJING) - timedelta(days=1)).date().isoformat()


def next_cron_after(cron: str, now: datetime) -> str | None:
    """
    5 段 cron（Asia/Shanghai）在 ``now`` 之后的下一个触发时刻（UTC ISO）。

    只支持本模块用到的形态：``分 时 * * 星期``（小时可为逗号列表；星期
    0-7，cron 口径 0=周日；星期支持 ``*``）。其余形态返回 None（不猜）。
    逐分钟步进上限 8 天。
    """
    parts = cron.split()
    if len(parts) != _CRON_FIELDS:
        return None
    minute, hours, _dom, _mon, dow = parts
    hour_values = hours.split(",")
    if not (minute.isdigit() and all(value.isdigit() for value in hour_values)):
        return None
    allowed_days: tuple[int, ...]
    if dow == "*":
        allowed_days = tuple(range(_DAYS_PER_WEEK))
    elif dow.isdigit():
        allowed_days = (int(dow) % _DAYS_PER_WEEK,)
    else:
        return None
    moment = now.astimezone(BEIJING).replace(second=0, microsecond=0) + timedelta(
        minutes=1
    )
    for _ in range(8 * _MINUTES_PER_DAY):
        cron_weekday = (moment.weekday() + 1) % _DAYS_PER_WEEK  # 周一=0 → cron 周一=1
        if (
            cron_weekday in allowed_days
            and moment.minute == int(minute)
            and (moment.hour in {int(value) for value in hour_values})
        ):
            return moment.astimezone(UTC).isoformat()
        moment += timedelta(minutes=1)
    return None


def read_ledger(store_root: Path, day: str) -> dict[str, Any] | None:
    """读某日证据件；缺席/坏 JSON/非对象体=None（不抛、不当绿）。"""
    path = batch5_observe_path(store_root, day)
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


def recompute_report_path(store_root: Path, through_day: str) -> Path:
    """期末隔离复算报告路径（``reports/batch5-observe/recompute-{截至日}.json``）。"""
    return batch5_observe_path(store_root, f"recompute-{through_day}")


def latest_recompute(store_root: Path) -> dict[str, Any] | None:
    """最近一份期末复算报告（无=None；坏读=按「复算未对平」的保守口径返回标记）。"""
    reports = sorted(
        batch5_observe_path(store_root, "x").parent.glob("recompute-*.json")
    )
    if not reports:
        return None
    try:
        loaded: object = json.loads(reports[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "through_day": reports[-1].stem.removeprefix("recompute-"),
            "consistent": False,
        }
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


def ledger_problems(evidence: dict[str, Any] | None) -> list[str]:
    """日账不绿的原因（空=绿）：结构版本、完整性、必需日门、越门值逐项具名。"""
    if evidence is None:
        return ["证据件缺席或坏读"]
    problems: list[str] = []
    if evidence.get("schema_version") != LEDGER_VERSION:
        problems.append(
            f"schema_version={evidence.get('schema_version')}!={LEDGER_VERSION}"
        )
    if evidence.get("complete") is not True:
        problems.append("日报不完整（缺字段/证据缺失）")
        problems.extend(
            f"缺证据: {e}" for e in cast("list[str]", evidence.get("errors") or [])
        )
    gates = cast("dict[str, Any]", evidence.get("gates") or {})
    missing = [key for key in REQUIRED_GATES if key not in gates]
    if missing:
        problems.append(f"缺日门: {missing}")
    problems.extend(
        f"{key}={gates[key]}"
        for key in REQUIRED_GATES
        if key in gates and int(gates[key]) != 0
    )
    return problems


def green_streak_before(store_root: Path, day: str) -> list[str]:
    """``day`` 之前连续绿的自然日（新→旧）；首个非绿/缺口日止。上限两月。"""
    streak: list[str] = []
    cursor = datetime.fromisoformat(day)
    for _ in range(60):
        cursor -= timedelta(days=1)
        previous = cursor.date().isoformat()
        if ledger_problems(read_ledger(store_root, previous)):
            break
        streak.append(previous)
    return streak


def closure_window(store_root: Path, day: str) -> dict[str, Any]:
    """
    截至 ``day``（含当日证据件）的结案窗读数。

    ``green_days``=以 ``day`` 为末端往前数的连续绿日；``restarts``=连续证据
    史内打断连续的非绿日及其原因（隔离/漏跑等负例触发即在此显形并重起）；
    回扫止于第一份缺席的证据件——此前没有观测史，不算重起。
    ``closure_ready``=连续 ≥7 ∧ 覆盖完整周末 ∧ 窗内 ≥1 场完整真实生命周期
    ∧ 期末隔离复算对平且截至日不早于 ``day``。
    """
    green: list[str] = []
    restarts: list[dict[str, Any]] = []
    # 一场新售会从首见日起连续多日续记，走完后在某一日的账上标记 complete——
    # 按 jc_match_id 去重，取最先标记 complete 的那一天
    lifecycles: dict[str, dict[str, Any]] = {}
    scanning = True
    cursor = datetime.fromisoformat(day) + timedelta(days=1)
    for _ in range(60):
        cursor -= timedelta(days=1)
        current = cursor.date().isoformat()
        evidence = read_ledger(store_root, current)
        if evidence is None:
            break  # 无观测史：连续证据到此为止
        problems = ledger_problems(evidence)
        if problems:
            scanning = False
            restarts.append({"day": current, "reasons": problems[:4]})
            continue
        if scanning:
            green.append(current)
            for row in _complete_lifecycles(evidence):
                lifecycles.setdefault(
                    str(row.get("jc_match_id")), {"day": current, **row}
                )
    weekdays = {datetime.fromisoformat(d).weekday() for d in green}  # 周一=0
    weekend = SATURDAY in weekdays and SUNDAY in weekdays
    # 期末隔离复算是结案的前提（规格：期末同输入隔离全量复算对平）：没有报告、
    # 报告截至日早于窗口末日（没覆盖这个窗）、或未对平（会传播的错误尚未
    # 隔离/修正）、或复算本身有面降级（没真算）都不开结案门
    recompute = latest_recompute(store_root)
    recompute_ok = (
        recompute is not None
        and bool(recompute.get("consistent"))
        and not recompute.get("degraded")  # 降级的复算=有一面没真算
        and str(recompute.get("through_day") or "") >= day
    )
    return {
        "through_day": day,
        "green_days": green,
        "consecutive_green": len(green),
        "weekend_covered": weekend,
        "lifecycles": list(lifecycles.values()),
        "restarts": restarts,
        "recompute": (
            {
                "through_day": recompute.get("through_day"),
                "consistent": bool(recompute.get("consistent")),
            }
            if recompute is not None
            else None
        ),
        "closure_ready": (
            len(green) >= CLOSURE_DAYS and weekend and bool(lifecycles) and recompute_ok
        ),
    }


def _complete_lifecycles(evidence: dict[str, Any] | None) -> list[dict[str, Any]]:
    """日账里走完四步的生命周期行（形状不对=空，不猜）。"""
    lifecycle = cast("dict[str, object] | None", (evidence or {}).get("lifecycle"))
    rows: object = lifecycle.get("complete") if isinstance(lifecycle, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        dict(cast("dict[str, Any]", row))
        for row in cast("list[object]", rows)
        if isinstance(row, dict)
    ]


def cron_matches_weekday(cron: str, day: str) -> bool:
    """Cron 的星期位是否覆盖 ``day``（``*`` 恒真；cron 口径 0=周日）。"""
    dow = cron.split()[4]
    if dow == "*":
        return True
    cron_weekday = (datetime.fromisoformat(day).weekday() + 1) % _DAYS_PER_WEEK
    return dow.isdigit() and int(dow) % _DAYS_PER_WEEK == cron_weekday


# ---------------------------------------------------------------------------
# 关键定拍与日账装配（纯函数；取数由编排层经各属主读口完成）


#: 日账必核的关键定拍：``(任务名, cron)``。cron 须与 serve 实际装配逐项相等
#: （注册表 + 手写组合面——测试钉住，防两处漂移）。周定拍只在其 cron 的
#: 星期几对应的封账日要求当日有证据。
REQUIRED_RUNS: tuple[tuple[str, str], ...] = (
    ("srct-night", "0 1 * * *"),
    ("srct-remat", "10 8 * * *"),
    ("identity-reconcile", "15 8,13 * * *"),
    ("gold-rebuild", "40 8 * * *"),
    ("draw-results-sync", "*/30 0-5,18-23 * * *"),
    ("jc-silver-rebuild", "40 3 * * 2"),
)


class BronzeIdSets(TypedDict):
    """JC SP bronze 的身份对账集合（``jc_srct_identity.bronze_id_sets`` 形状）。"""

    ids: set[str]
    skipped: set[str]
    first_seen: dict[str, str]
    last_change: dict[str, str]
    by_play: dict[str, set[str]]


class LedgerFacts(TypedDict, total=False):
    """日账各步读出的事实；缺键=该步未读出（门计 1，不计通过）。"""

    bronze: BronzeIdSets
    face_ids: set[str]
    silver: dict[str, set[str]]
    lifecycle: list[dict[str, Any]]
    runs: dict[str, Any]
    unaccounted: int
    queue: dict[str, list[Any]]
    untrusted: list[tuple[int, str]]
    odds_api: dict[str, int]
    links: dict[str, int]
    understat: dict[str, object]
    supply_chain: dict[str, Any]


def _instant(value: str) -> datetime | None:
    """ISO 时刻 → aware datetime（naive 按 UTC；解析不了=None）。"""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (
        moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    )


def before_window(moment: str | None, end: str) -> bool:
    """``moment`` 是否早于封账窗结束（两侧归一到 UTC 再比；解析不了=不算）。"""
    at = _instant(moment) if moment else None
    bound = _instant(end)
    return at is not None and bound is not None and at < bound


def clip_to_window(moment: str | None, end: str) -> str | None:
    """封账前发生的时刻原样保留；封账后的=那一天还不可知，记 None。"""
    return moment if before_window(moment, end) else None


def planned_ticks(cron: str, start: str, end: str) -> list[str] | None:
    """
    Cron 在封账窗内的计划拍时刻（UTC ISO 升序）。

    只认 :func:`next_cron_after` 支持的形态（``分 时 * * 星期``，小时可列表）；
    其余（如 ``*/30``）返回 None=逐拍不可判，那一项退回只看窗内有没有证据。
    """
    ticks: list[str] = []
    now = datetime.fromisoformat(start) - timedelta(minutes=1)
    bound = datetime.fromisoformat(end)
    while True:
        moment = next_cron_after(cron, now)
        if moment is None:
            return None
        if datetime.fromisoformat(moment) >= bound:
            return ticks or None
        ticks.append(moment)
        now = datetime.fromisoformat(moment)


def _slot_outcome(history: Sequence[tuple[str, str]]) -> str:
    """一段尝试的结果：建成优先，其次失败，再次让位；没有尝试=漏跑。"""
    statuses = {status for _at, status in history}
    if STATUS_BUILT in statuses:
        return STATUS_BUILT
    if STATUS_FAILED in statuses:
        return RUN_FAILED
    return RUN_DEFERRED if statuses else RUN_MISSED


def _slots(
    history: Sequence[tuple[str, str]], ticks: Sequence[str]
) -> list[list[tuple[str, str]]]:
    """逐计划拍的尝试：第 i 拍=[tick_i, tick_{i+1})，末拍到窗口结束。"""
    return [
        [
            (at, status)
            for at, status in history
            if tick <= at and (i + 1 == len(ticks) or at < ticks[i + 1])
        ]
        for i, tick in enumerate(ticks)
    ]


def _run_outcome(
    history: Sequence[tuple[str, str]], ticks: Sequence[str] | None
) -> str:
    """
    关键定拍当天的结果（词表见 :data:`RUN_SUCCESS` 起）。

    ``history``=逐次尝试（升序），``ticks``=窗内计划拍时刻。逐拍可判时（两个
    计划拍是两个实例）：**末拍须自己跑成**或当天更晚有建成的尝试补上——早拍
    漏了由末拍整轮重建兜住；末拍只有让位/失败、或早拍跑成而末拍没跑=少一拍，
    不算跑过。早拍让位/失败而末拍建成=可核恢复。逐拍不可判时只看有没有建成
    的尝试。
    """
    if not history:
        return RUN_MISSED
    if not ticks:
        first_built = next(
            (i for i, (_at, status) in enumerate(history) if status == STATUS_BUILT),
            None,
        )
        if first_built is None:
            return (
                RUN_FAILED
                if any(status == STATUS_FAILED for _a, status in history)
                else RUN_DEFERRED
            )
        return RUN_RECOVERED if first_built > 0 else RUN_SUCCESS
    slots = _slots(history, ticks)
    outcomes = [_slot_outcome(slot) for slot in slots]
    if outcomes[-1] != STATUS_BUILT:
        return outcomes[-1]
    trouble = any(outcome != STATUS_BUILT for outcome in outcomes[:-1]) or any(
        status != STATUS_BUILT for _at, status in slots[-1]
    )
    return RUN_RECOVERED if trouble else RUN_SUCCESS


def runs_of_day(
    *,
    evidence: Mapping[str, str | None],
    day: str,
    start: str,
    end: str,
    attempts: Mapping[str, Sequence[tuple[str, str]]] | None = None,
) -> dict[str, Any]:
    """
    关键定拍的计划与实际证据：逐项列窗口内最近证据时刻；漏跑具名。

    ``evidence``=各定拍的 append-only 证据时刻（发布账行/夜班摘要等；
    ``None``=没有任何记录）。**不读会被下一拍覆盖的最新状态戳**——08:50
    封账时它已是当天早上的那一拍，会把每天都误报成漏跑。

    ``attempts``=各定拍窗内的逐次发布尝试 ``(时刻, status)``（发布账行）。
    给了就按**结果**判（quant-data-repair 票 06，复审 Spec P1）：``ran`` 只表示
    窗内有证据；``succeeded``=跑成了（判据见 :func:`_run_outcome`——只有让位/
    失败的尝试不算跑过；两个计划拍是两个实例，末拍没跑成且当天没有更晚的
    建成补上=少一拍；``ticks`` 逐拍列出各自的结果）。没给（不读结果的定拍，
    如夜班摘要）沿用 ``ran``。
    """
    rows: list[dict[str, Any]] = []
    for name, cron in REQUIRED_RUNS:
        last = evidence.get(name)
        ran = last is not None and start <= last < end
        # 没列进 attempts 的定拍（夜班摘要、赛果同步没有发布账）仍只看证据
        history = (
            sorted(attempts[name])
            if attempts is not None and name in attempts
            else None
        )
        ticks = (
            planned_ticks(cron, start, end)
            if history is not None and cron_matches_weekday(cron, day)
            else None
        )
        if history is None:
            outcome: str = "ran" if ran else RUN_MISSED
        else:
            outcome = _run_outcome(history, ticks)
        rows.append(
            {
                "task": name,
                "planned_cron": cron,
                "required": cron_matches_weekday(cron, day),
                "last_evidence_at": last if ran else None,
                "ran": ran,
                "attempts": [
                    {"ran_at": at, "status": status} for at, status in history or ()
                ],
                "ticks": _tick_rows(history or (), ticks),
                "outcome": outcome,
                "succeeded": outcome not in (RUN_MISSED, RUN_DEFERRED, RUN_FAILED),
            }
        )
    return {
        "runs": rows,
        "missed": [
            str(row["task"]) for row in rows if row["required"] and not row["succeeded"]
        ],
    }


def _tick_rows(
    history: Sequence[tuple[str, str]], ticks: Sequence[str] | None
) -> list[dict[str, str]]:
    """逐计划拍的结果（``{at, outcome}``，升序；逐拍不可判=空表）。"""
    if not ticks:
        return []
    return [
        {"at": tick, "outcome": _slot_outcome(slot)}
        for tick, slot in zip(ticks, _slots(history, ticks), strict=True)
    ]


def ledger_ids(
    bronze: BronzeIdSets,
    face_ids: set[str],
    day: str,
    start: str,
    end: str,
) -> dict[str, Any]:
    """
    官方 ID 按集合核对：漏掉/多出的成员逐个具名；当日新 ID 与晚到各自留痕。

    「已到水位」=封账窗结束**前**已入库的 ID：窗结束后才首见的属于次日的账，
    不算当日处置差额（日账在次晨出，读到的 Bronze 已含次晨的新行）。
    """
    new_ids = sorted(
        (mid, seen) for mid, seen in bronze["first_seen"].items() if start <= seen < end
    )
    due = {mid for mid, seen in bronze["first_seen"].items() if seen < end}
    return {
        "bronze": len(bronze["ids"]),
        "face": len(face_ids),
        "skipped": len(bronze["skipped"]),
        "missing_in_face": sorted(due - face_ids - bronze["skipped"]),
        "extra_in_face": sorted(face_ids - bronze["ids"]),
        "new_in_day": [
            {"jc_match_id": mid, "first_seen_at": seen, "in_face": mid in face_ids}
            for mid, seen in new_ids
        ],
        # 跨午夜迟到：按事件一侧的当地日（末次变价北京日）与归档事实（首见）复核
        "late_arrivals": [
            {"jc_match_id": mid, "first_seen_at": seen, "event_day": event}
            for mid, seen in new_ids
            if (event := bronze["last_change"].get(mid)) and event < day
        ],
    }


def ledger_pending_sync(
    bronze: BronzeIdSets,
    silver: Mapping[str, set[str]],
    *,
    cron: str,
    now: datetime,
) -> dict[str, Any]:
    """正常待同步 ID（最新 Bronze 有玩法清单、Silver 零事件）：首见/原因/下一重试。"""
    retry = next_cron_after(cron, now)
    out: dict[str, Any] = {}
    for play, bronze_play in bronze["by_play"].items():
        waiting = sorted(bronze_play - silver.get(play, set()))
        out[play] = {
            "count": len(waiting),
            "ids": waiting[:200],
            "first_seen": {mid: bronze["first_seen"].get(mid) for mid in waiting[:200]},
            "reason": "bronze 有该玩法清单但 silver 零事件（待五玩法 Silver 周重建）",
            "next_retry_at": retry,
        }
    return out


def ledger_gates(facts: LedgerFacts, ids: Mapping[str, Any] | None) -> dict[str, int]:
    """五道日门：缺证据的步骤断为 1（不默认 0）。"""
    untrusted = facts.get("untrusted")
    odds_api = facts.get("odds_api")
    runs = facts.get("runs")
    return {
        "new_id_disposal_gap": (
            len(ids["missing_in_face"]) + len(ids["extra_in_face"])
            if ids is not None and ids.get("bronze") is not None
            else 1
        ),
        "untrusted_into_strict_consumers": len(untrusted)
        if untrusted is not None
        else 1,
        # 零请求日须 HTTP 尝试与 raw 工件两口径同为 0（有工件无预留=未声明外呼）
        "odds_api_http_attempts": (
            odds_api.get("outbound", odds_api["http_attempts"])
            if odds_api is not None
            else 1
        ),
        "unaccounted_miss_rows": facts.get("unaccounted", 1),
        "missed_required_runs": len(runs["missed"]) if runs is not None else 1,
    }


def ledger_evidence(
    facts: LedgerFacts,
    errors: list[str],
    *,
    day: str,
    now: datetime,
    store_root: Path,
    pending_cron: str,
) -> dict[str, Any]:
    """把各步读出的事实装订成日账（各键即晨检/结案窗读取的契约）。"""
    start, end = day_bounds_utc(day)
    bronze = facts.get("bronze")
    face_ids = facts.get("face_ids")
    ids: dict[str, Any] | None = None
    if bronze is not None and face_ids is not None:
        ids = ledger_ids(bronze, face_ids, day, start, end)
    else:
        errors.append("ids: bronze/face 未读出，无法按集合核对")
    pending_sync: dict[str, Any] = {}
    silver = facts.get("silver")
    if bronze is not None and silver is not None:
        pending_sync = ledger_pending_sync(bronze, silver, cron=pending_cron, now=now)
    lifecycle = facts.get("lifecycle") or []
    queue = facts.get("queue") or {}
    supply = facts.get("supply_chain") or {}
    return {
        "schema_version": LEDGER_VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "business_date": day,
        "window": {
            "start_utc": start,
            "end_utc": end,
            "consecutive_green_days_before": green_streak_before(store_root, day),
        },
        "complete": not errors,
        "errors": errors,
        "releases": supply.get("publications"),
        "runs": facts.get("runs"),
        "ids": ids,
        "pending_sync": pending_sync,
        "odds_api": facts.get("odds_api"),
        "links": facts.get("links"),
        "untrusted_consumer_links": [
            {"fixture_id": fid, "state": state}
            for fid, state in facts.get("untrusted") or []
        ],
        "queue": {key: len(value) for key, value in queue.items()},
        "lifecycle": {
            "rows": lifecycle,
            "complete": [row for row in lifecycle if row["complete"]],
        },
        "understat": facts.get("understat"),
        "supply_chain": supply,
        "gates": ledger_gates(facts, ids),
    }


def recompute_degraded(
    face_mode: object, face_degraded: object, sync_degraded: object
) -> list[str]:
    """
    期末复算哪些面没有真正重建（降级=那一面是零动作，逐 ID 对账等于自己跟自己比）。

    返回降级原因清单；**空清单才允许判「对平」**——拿降级的复算去开门，
    等于用一份没算过的报告证明没问题。
    """
    out: list[str] = []
    if face_mode != "build":
        out.append(f"catalog: {face_degraded or face_mode or 'not built'}")
    if sync_degraded:
        out.append(f"run_face: {sync_degraded}")
    return out


def diff_ids(
    produced: Mapping[Any, tuple[Any, ...]],
    recomputed: Mapping[Any, tuple[Any, ...]],
) -> dict[str, Any]:
    """期末逐 ID 对账：两侧并集；缺一侧或结果不同都算差异，样本两侧并列。"""
    keys = sorted(set(produced) | set(recomputed), key=str)
    different = [key for key in keys if produced.get(key) != recomputed.get(key)]
    return {
        "ids": len(keys),
        "equal": len(keys) - len(different),
        "different": len(different),
        "different_keys": [str(key) for key in different],  # 全量（隔离动作的输入）
        "samples": [
            {
                "key": str(key),
                "published": [
                    None if value is None else str(value)
                    for value in produced.get(key, ())
                ],
                "recomputed": [
                    None if value is None else str(value)
                    for value in recomputed.get(key, ())
                ],
            }
            for key in different[:50]
        ],
    }
