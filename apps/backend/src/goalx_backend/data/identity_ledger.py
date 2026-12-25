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

日账 ``runs`` 段逐拍证明执行及产物（v4）：每个计划拍是一个实例（08:15 与
13:15 是两拍），各列计划时刻、实际时刻、结果类别与读/新增计数——成功零新增
须有读有证，读数未知的建成只记 ``built`` 并标 ``reads_unknown``。

结案三条前提（quant-data-repair 票 06）：连续有效日账、完整真实样例、期末同输入
复算——缺一不可。期末复算有两份报告，各管一面：身份面的隔离全量重建
（``recompute-{日}.json``，``consistent`` 才算）与全成员的同输入复算
（``cutover-{日}.json``，:mod:`goalx_backend.data.cutover_recompute`，窗口**末日**
那一份 ``status=matched`` 才算）。后者没有报告=待复算（``pending_recompute``：
不算关门失败也不算结案），未结案=不结案并列阻断项。

证据件路径沿用 ``identity_repair.batch5_observe_path``（读写同一出处）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypedDict, cast

from goalx_backend.data import cutover_recompute
from goalx_backend.data.identity_repair import batch5_observe_path
from goalx_backend.data.publications import STATUS_BUILT, STATUS_FAILED

#: 日账结构版本（口径变更时递增；旧版文件按不绿处理，不冒充可比）
#: v3（quant-data-repair 票 06）：关键定拍按**结果**判——窗内只有让位/失败的那一拍
#: 不算跑过（v2 只看有没有证据），生命周期四步各验时间窗
#: v4（quant-data-repair 票 06）：``runs`` 逐拍列出计划时刻、实际时刻、结果类别与
#: 读/新增计数（成功零新增须有读有证）。v3 及更早的日账读口照常读回（不炸：
#: 新增字段只有 v4 账才有，读旧账的读口不取它们），但按既有口径版本不对即不计绿
LEDGER_VERSION = 4

#: 关键定拍当天的结果（``runs_of_day`` 的 ``outcome``）
RUN_SUCCESS = "success"  # 各计划拍都跑成（含零新增）
RUN_RECOVERED = "recovered"  # 早拍让位/失败，末拍建成——可核恢复
RUN_DEFERRED = "deferred"  # 末拍只有让位的尝试（少一拍）
RUN_FAILED = "failed"  # 有失败的尝试、末拍没有建成（少一拍）
RUN_MISSED = "missed"  # 末拍没有任何尝试，或不读结果的定拍无证据

#: 结果类别（``category``：在 ``outcome`` 之上细分「成功零新增」有没有读数证据）
RUN_SUCCESS_ZERO_NEW = "success_zero_new"  # 建成 ∧ 零新增 ∧ 有读
RUN_BUILT_WITH_NEW = "built_with_new"  # 建成且新增 > 0
RUN_BUILT = "built"  # 建成，但读数或新增未知（零新增/有读未证实）

#: 一次发布尝试：``(ran_at, status)``，或带读/新增计数的
#: ``(ran_at, status, reads, new)``（发布账 ``inputs`` 的 ``reads``/``new``）
Attempt = tuple[str, str] | tuple[str, str, int | None, int | None]
#: 尝试的规范形（计数未知=None）
AttemptRow = tuple[str, str, int | None, int | None]
#: 带计数形态的尝试元组长度
_COUNTED_ATTEMPT = 4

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
#: 期末同输入复算这一条结案前提的状态（``closure.cutover_recompute.status``）：
#: 报告对平沿用 ``cutover_recompute.STATUS_MATCHED``、未结案沿用
#: ``STATUS_UNRESOLVED``；没有报告=待复算——不算关门失败也不算结案
RECOMPUTE_PENDING = "pending_recompute"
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


def cutover_report_path(store_root: Path, through_day: str) -> Path:
    """期末同输入复算报告路径（``reports/batch5-observe/cutover-{截至日}.json``；结案门按窗口末日读这一份）。"""
    return batch5_observe_path(store_root, f"cutover-{through_day}")


def read_cutover_report(
    store_root: Path, day: str
) -> tuple[dict[str, Any] | None, str | None]:
    """读 ``day`` 的期末同输入复算报告 ``(报告, 读不出的原因)``；读出时原因为 None。"""
    path = cutover_report_path(store_root, day)
    if not path.is_file():
        return None, f"没有 {day} 的期末同输入复算报告（{path.name}）"
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"期末同输入复算报告读不出（{type(exc).__name__}: {exc}）"
    if not isinstance(loaded, dict):
        return None, "期末同输入复算报告不是 JSON 对象"
    return cast("dict[str, Any]", loaded), None


def cutover_gate(
    report: Mapping[str, Any] | None,
    *,
    day: str,
    unreadable: str | None = None,
) -> dict[str, Any]:
    """
    期末同输入复算这一条结案前提的读数（纯函数）。

    - 没有报告/读不出=``pending_recompute``：待复算，不算关门失败也不算结案；
    - 报告 ``status=matched`` 且截至日就是这一天=``matched``：这一条满足；
    - 其余（未结案、状态不识、截至日不对）=``unresolved``：不结案，``blockers``
      列出拦着的层与计数。
    """
    if report is None:
        return {
            "through_day": day,
            "status": RECOMPUTE_PENDING,
            "blockers": [],
            "reason": unreadable or f"没有 {day} 的期末同输入复算报告",
        }
    status = report.get("status")
    through = str(report.get("through_day") or "")
    blockers: list[str] = []
    if through != day:
        blockers.append(f"报告截至 {through or '未知'}，不是 {day}")
    if status == cutover_recompute.STATUS_UNRESOLVED:
        blockers.extend(cutover_recompute.closure_blockers(report))
        if not blockers:
            blockers.append("报告未结案（status=unresolved）而未列阻断项")
    elif status != cutover_recompute.STATUS_MATCHED:
        blockers.append(f"报告状态不识：{status!r}")
    return {
        "through_day": day,
        "status": cutover_recompute.STATUS_UNRESOLVED
        if blockers
        else cutover_recompute.STATUS_MATCHED,
        "report_generated_at": report.get("generated_at"),
        "blockers": blockers,
        "reason": None,
    }


def cutover_ledger_day(store_root: Path) -> str | None:
    """
    切换当日=首个当前版本日账（:data:`LEDGER_VERSION`）的业务日；没有=None。

    只认文件名是北京日的证据件（同目录还有 recompute-*/cutover-* 报告）。
    """
    start: str | None = None
    for path in sorted(batch5_observe_path(store_root, "x").parent.glob("*.json")):
        day = path.stem
        try:
            parsed = datetime.fromisoformat(day).date().isoformat()
        except ValueError:
            continue
        if parsed != day:
            continue
        evidence = read_ledger(store_root, day)
        if (
            evidence is not None
            and evidence.get("schema_version") == LEDGER_VERSION
            and (start is None or day < start)
        ):
            start = day
    return start


def observation_window_start(store_root: Path) -> str | None:
    """
    观测窗首日=切换当日的**次日**；没有当前版本的日账=None（窗未起算）。

    依据（quant-data-repair 规格 06）：「七日窗口在该轮目标上线面完成切换后的
    首个完整北京时间自然日起算」「切换当日的未满自然日观测单列，进入七日窗口的
    每个自然日须从零点起使用符合验收范围的版本」。首个当前版本日账的业务日就是
    切换当日——那天的流程踩着上一版跑、只有账是新版出的——单列不进窗，窗从
    次日起。期末同输入复算的成员范围（:func:`goalx_backend.tasks.cutover_recompute_audit`）
    与之对齐：早于窗首日的行是切换前的史，不是本轮上线面的生产报告。
    """
    cutover = cutover_ledger_day(store_root)
    if cutover is None:
        return None
    return (date.fromisoformat(cutover) + timedelta(days=1)).isoformat()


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
    ∧ 身份面期末隔离复算对平且截至日不早于 ``day`` ∧ ``day`` 的期末同输入
    复算报告 ``status=matched``（``cutover_recompute``：没有报告=待复算，
    未结案=列阻断项）。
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
    # 期末同输入复算（第三条前提）读窗口末日那一份：晚于/早于这一天的报告都不算
    cutover_report, unreadable = read_cutover_report(store_root, day)
    cutover = cutover_gate(cutover_report, day=day, unreadable=unreadable)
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
        "cutover_recompute": cutover,
        "closure_ready": (
            len(green) >= CLOSURE_DAYS
            and weekend
            and bool(lifecycles)
            and recompute_ok
            and cutover["status"] == cutover_recompute.STATUS_MATCHED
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


def _attempt(item: Attempt) -> AttemptRow:
    """发布尝试的规范形（4 元组；不带计数的旧 2 元组=计数未知）。"""
    if len(item) == _COUNTED_ATTEMPT:
        return item
    return (item[0], item[1], None, None)


def _slot_outcome(history: Sequence[AttemptRow]) -> str:
    """一段尝试的结果：建成优先，其次失败，再次让位；没有尝试=漏跑。"""
    statuses = {status for _at, status, _reads, _new in history}
    if STATUS_BUILT in statuses:
        return STATUS_BUILT
    if STATUS_FAILED in statuses:
        return RUN_FAILED
    return RUN_DEFERRED if statuses else RUN_MISSED


def _slots(
    history: Sequence[AttemptRow], ticks: Sequence[str]
) -> list[list[AttemptRow]]:
    """逐计划拍的尝试：第 i 拍=[tick_i, tick_{i+1})，末拍到窗口结束。"""
    return [
        [
            attempt
            for attempt in history
            if tick <= attempt[0] and (i + 1 == len(ticks) or attempt[0] < ticks[i + 1])
        ]
        for i, tick in enumerate(ticks)
    ]


def _total(values: Sequence[int | None]) -> int | None:
    """非负整数求和；含未知（``None``）即未知。"""
    total = 0
    for value in values:
        if value is None:
            return None
        total += value
    return total


def _slot_counts(history: Sequence[AttemptRow]) -> tuple[int | None, int | None]:
    """
    一段尝试读到/新增的合计 ``(reads, new)``：只算**建成**的尝试（让位/失败没产出）。

    没有建成的尝试=都是 ``None``；各计数独立判未知——任一建成尝试缺某个数，
    该数即未知（不在部分已知上加出个偏小的数）。
    """
    built = [
        (reads, new) for _at, status, reads, new in history if status == STATUS_BUILT
    ]
    if not built:
        return None, None
    return _total([reads for reads, _new in built]), _total(
        [new for _reads, new in built]
    )


def reads_unknown(reads: int | None) -> bool:
    """没有「有读」的证据：读数未知或为 0（建成的那一拍不能据此算成功零新增）。"""
    return reads is None or reads <= 0


def tick_category(outcome: str, reads: int | None, new: int | None) -> str:
    """
    一拍的结果类别（词表见 :data:`RUN_SUCCESS_ZERO_NEW` 起）。

    只有建成才细分：新增 > 0=``built_with_new``；零新增且有读=``success_zero_new``；
    其余建成（新增未知，或零新增而读数未知/为 0）=``built``——证据不足就只说建成，
    不冒充「有读的零新增」。让位/失败/漏跑原样返回。
    """
    if outcome != STATUS_BUILT:
        return outcome
    if new is not None and new > 0:
        return RUN_BUILT_WITH_NEW
    if new == 0 and not reads_unknown(reads):
        return RUN_SUCCESS_ZERO_NEW
    return RUN_BUILT


def _run_outcome(history: Sequence[AttemptRow], ticks: Sequence[str] | None) -> str:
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
            (i for i, attempt in enumerate(history) if attempt[1] == STATUS_BUILT),
            None,
        )
        if first_built is None:
            return (
                RUN_FAILED
                if any(attempt[1] == STATUS_FAILED for attempt in history)
                else RUN_DEFERRED
            )
        return RUN_RECOVERED if first_built > 0 else RUN_SUCCESS
    slots = _slots(history, ticks)
    outcomes = [_slot_outcome(slot) for slot in slots]
    if outcomes[-1] != STATUS_BUILT:
        return outcomes[-1]
    trouble = any(outcome != STATUS_BUILT for outcome in outcomes[:-1]) or any(
        attempt[1] != STATUS_BUILT for attempt in slots[-1]
    )
    return RUN_RECOVERED if trouble else RUN_SUCCESS


def runs_of_day(
    *,
    evidence: Mapping[str, str | None],
    day: str,
    start: str,
    end: str,
    attempts: Mapping[str, Sequence[Attempt]] | None = None,
) -> dict[str, Any]:
    """
    关键定拍的计划与实际证据：逐项列窗口内最近证据时刻；漏跑具名。

    ``evidence``=各定拍的 append-only 证据时刻（发布账行/夜班摘要等；
    ``None``=没有任何记录）。**不读会被下一拍覆盖的最新状态戳**——08:50
    封账时它已是当天早上的那一拍，会把每天都误报成漏跑。

    ``attempts``=各定拍窗内的逐次发布尝试。给了就按**结果**判
    （quant-data-repair 票 06，复审 Spec P1）：``ran`` 只表示窗内有证据；
    ``succeeded``=跑成了（判据见 :func:`_run_outcome`——只有让位/失败的尝试不算
    跑过；两个计划拍是两个实例，末拍没跑成且当天没有更晚的建成补上=少一拍）。
    没给（不读结果的定拍，如夜班摘要）沿用 ``ran``。

    逐拍证明执行及产物（v4）：尝试是 ``(时刻, status)`` 或带计数的
    ``(时刻, status, reads, new)``——``reads``/``new`` 是这一拍读了多少输入、
    产生多少新增（发布账 ``inputs``，未知=``None``）。每个计划拍在 ``ticks`` 里
    列 ``at``（计划时刻）、``ran_at``（实际时刻）、``outcome``、``category``
    （:func:`tick_category`）、``reads``、``new``、``reads_unknown``；定拍行上的
    同名计数是各建成尝试的合计。``reads_unknown`` 只对有发布账的定拍有意义
    （没读、读数未知或为 0 都算），无发布账的定拍=``None``（不适用）。绿/非绿
    判定不因计数改变：读数未知的建成仍算跑成，只是类别停在 ``built``。
    """
    rows: list[dict[str, Any]] = []
    for name, cron in REQUIRED_RUNS:
        last = evidence.get(name)
        ran = last is not None and start <= last < end
        # 没列进 attempts 的定拍（夜班摘要、赛果同步没有发布账）仍只看证据
        history: list[AttemptRow] | None = (
            sorted((_attempt(item) for item in attempts[name]), key=lambda a: a[0])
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
        reads, new = (None, None) if history is None else _slot_counts(history)
        rows.append(
            {
                "task": name,
                "planned_cron": cron,
                "required": cron_matches_weekday(cron, day),
                "last_evidence_at": last if ran else None,
                "ran": ran,
                "attempts": [
                    {"ran_at": at, "status": status, "reads": r, "new": n}
                    for at, status, r, n in history or ()
                ],
                "ticks": _tick_rows(history or (), ticks),
                "outcome": outcome,
                "succeeded": outcome not in (RUN_MISSED, RUN_DEFERRED, RUN_FAILED),
                "category": (
                    outcome if history is None else _run_category(outcome, history)
                ),
                "reads": reads,
                "new": new,
                "reads_unknown": None if history is None else reads_unknown(reads),
            }
        )
    return {
        "runs": rows,
        "missed": [
            str(row["task"]) for row in rows if row["required"] and not row["succeeded"]
        ],
    }


def _run_category(outcome: str, history: Sequence[AttemptRow]) -> str:
    """定拍当天的结果类别：恢复/让位/失败/漏跑沿用结果；跑成的那天按合计计数细分。"""
    if outcome != RUN_SUCCESS:
        return outcome
    reads, new = _slot_counts(history)
    return tick_category(STATUS_BUILT, reads, new)


def _tick_rows(
    history: Sequence[AttemptRow], ticks: Sequence[str] | None
) -> list[dict[str, Any]]:
    """
    逐计划拍的结果（升序；逐拍不可判=空表）。

    ``ran_at``=该拍实际跑的时刻：建成的那次（多次建成取最后一次，盘上是它的产物），
    没建成取最后一次尝试，没有尝试=``None``。
    """
    if not ticks:
        return []
    rows: list[dict[str, Any]] = []
    for tick, slot in zip(ticks, _slots(history, ticks), strict=True):
        outcome = _slot_outcome(slot)
        reads, new = _slot_counts(slot)
        built_at = [at for at, status, _r, _n in slot if status == STATUS_BUILT]
        rows.append(
            {
                "at": tick,
                "ran_at": (built_at[-1] if built_at else slot[-1][0]) if slot else None,
                "outcome": outcome,
                "category": tick_category(outcome, reads, new),
                "reads": reads,
                "new": new,
                "reads_unknown": reads_unknown(reads),
            }
        )
    return rows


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
