"""
回测与训练的隔离复算（quant-data-repair 票 06）：同入口、同配置重跑，取两侧成员。

规格：「期末固定与生产报告相同的输入成员和指纹，在隔离库全量重建，再跑
策略查询及训练/回测与结算报告……输入漂移或降级导致无法复算时保持未结案。」

- **回测**：生产研究库先由调用方做一致性备份；已发布结果读自备份本身（与
  重跑同一水位——重跑要跑几分钟，事后再读生产会把比备份新的事实当差异）。
  再在备份副本上走 ``backtest.run_backtest`` 同一入口、run params 里同一组
  参数整跑一次（副本经 ``connect_research`` 自动迁移到现行 schema；成员清单
  sidecar 落临时根，不写生产语料树）。生产库零写入。
- **训练**：按生产工件的训练截止与配置（半衰期/bootstrap 数/seed）重训到
  临时目录，与生产工件逐值比。

本模块只取事实——两侧成员键 → 值、各键记录的输入版本、此刻的输入版本、
重跑耗时——不判对平：判定在 ``data.cutover_recompute``，编排在
``tasks.cutover_recompute_audit``。duck 连接与语料树句柄由调用方开合后传入
（``data.corpus_duckdb`` 传递依赖 ``data.ingest``，分层下本层不可达）。
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, cast

import duckdb

from goalx_backend.data import gold_reader
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import connect_research, current_version
from goalx_backend.evaluation import backtest as bt
from goalx_backend.modelling import dc_model

#: 回测 run params 里记下、并与此刻盘上版本比对的三个输入
INPUT_GOLD = "backtest:gold"
INPUT_GOLD_DIGESTS = "backtest:gold_input_digests"
INPUT_IMPLEMENTATION = "backtest:implementation"

#: run 级溯源的键（两次运行各自实际读到的 gold 与实现版本）
_PROVENANCE_KEYS = (
    "gold_version",
    "gold_built_at",
    "gold_maturity_today",
    "gold_rows",
    "gold_input_digests",
    "versions",
)
#: 折账里不比的列：键里已有的身份（赛事/周）、落账身份与落盘路径——不是折的事实
_FOLD_PLUMBING = frozenset(
    {"run_id", "competition", "week_key", "members_ref", "created_at"}
)

LAYER_RUN = "backtest_run"
LAYER_FOLDS = "backtest_folds"
LAYER_PREDICTIONS = "backtest_predictions"
LAYER_BETS = "backtest_bets"

#: 回测四层的层名（run 溯源/折账/预测/下注），编排层按此逐层取两侧
MODEL_LAYERS: tuple[str, ...] = (LAYER_RUN, LAYER_FOLDS, LAYER_PREDICTIONS, LAYER_BETS)

#: 生产 run 没有折账行可对（早于研究库 v13 的 run，或该 run 零折）
NO_FOLD_LEDGER = "production_run_has_no_fold_ledger"


@dataclass(frozen=True)
class DoneRun:
    """一次已完成的生产回测（研究库 ``backtest_runs`` 一行）。"""

    run_id: int
    label: str
    params: dict[str, Any]
    created_at: str
    finished_at: str | None


@dataclass
class BacktestRecompute:
    """隔离重跑一次回测取到的事实（层名 → 成员键 → 两侧值）。"""

    run: DoneRun
    production_schema: int
    seconds: float = 0.0
    rerun_run_id: int | None = None
    #: 重跑失败的原因（None=跑完）；失败时重算侧全空
    error: str | None = None
    #: 生产 run 没有折账可对的原因（None=有折账，逐键比）
    fold_ledger: str | None = None
    recorded: dict[str, dict[str, Any]] = field(default_factory=dict)
    recomputed: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 点名即无法复算的键 → 原因（折账两侧字段集不同之类）
    reasons: dict[str, str] = field(default_factory=dict)
    #: 成员键 → 记录的输入版本（与 :data:`INPUT_GOLD` 等三个输入比漂移）
    key_inputs: dict[str, dict[str, str | None]] = field(default_factory=dict)
    #: 此刻的输入版本（漂移比对的「此刻」一侧）：``(输入名, 版本键)``，
    #: 版本键 None=读不到。输入版本的小类型留在编排层——``data.cutover_recompute``
    #: 经 ``data.publications`` 传递依赖 ``data.ingest``，分层下本层不可达
    inputs: list[tuple[str, str | None]] = field(default_factory=list)


@dataclass
class TrainingRecompute:
    """按生产工件隔离重训取到的事实（联赛 → 两侧工件）。"""

    seconds: float
    recorded: dict[str, dict[str, Any]] = field(default_factory=dict)
    recomputed: dict[str, dict[str, Any]] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    key_inputs: dict[str, dict[str, str | None]] = field(default_factory=dict)
    #: 重训读到的此刻版本（``(输入名, 版本键)``；重训失败=None）
    inputs: list[tuple[str, str | None]] = field(default_factory=list)
    retrained: list[str] = field(default_factory=list)
    #: 联赛 → 生产工件的拟合时刻（归观测窗用）
    fitted_at: dict[str, str] = field(default_factory=dict)


def latest_done_run(conn: sqlite3.Connection) -> DoneRun | None:
    """最近一次已完成的生产回测（``status='done'``，id 最大）；没有=None。"""
    row = conn.execute(
        """
        SELECT id, label, params, created_at, finished_at
        FROM backtest_runs WHERE status = 'done' ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return DoneRun(
        run_id=int(row["id"]),
        label=str(row["label"]),
        params=_object(_json(row["params"])),
        created_at=str(row["created_at"]),
        finished_at=str(row["finished_at"]) if row["finished_at"] else None,
    )


def backtest_params_of(params: Mapping[str, Any]) -> bt.BacktestParams:
    """落档的 run params（JSON）→ 引擎参数；只取参数字段，清单还原成元组。"""
    values: dict[str, Any] = {}
    for spec in fields(bt.BacktestParams):
        if spec.name in params:
            value = params[spec.name]
            if isinstance(value, list):
                values[spec.name] = tuple(cast("list[object]", value))
            else:
                values[spec.name] = value
    return bt.BacktestParams(**values)


def recorded_inputs(params: Mapping[str, Any]) -> dict[str, str | None]:
    """落档 run params 里记下的输入版本（三项；没记的=None，不作漂移声明）。"""
    return _versions(
        {key: params.get(key) for key in _PROVENANCE_KEYS[:4]},
        params.get("gold_input_digests"),
        params.get("versions"),
        params.get("gold_built_at"),
    )


def current_inputs(meta: Mapping[str, Any]) -> dict[str, str | None]:
    """此刻盘上对应的输入版本（同三键；读不到的=None，归降级）。"""
    return _versions(
        {
            "gold_version": meta.get("gold_version"),
            "gold_built_at": meta.get("built_at"),
            "gold_maturity_today": meta.get("maturity_today"),
            "gold_rows": meta.get("rows"),
        },
        meta.get("input_digests"),
        dc_model.implementation_versions(),
        meta.get("built_at"),
    )


def _versions(
    gold: Mapping[str, Any],
    digests: object,
    versions: object,
    built_at: object,
) -> dict[str, str | None]:
    """三个输入的版本键；没记/读不到的那一项=None（不拿半截当版本）。"""
    return {
        INPUT_GOLD: _canon(gold) if built_at is not None else None,
        INPUT_GOLD_DIGESTS: _canon(cast("dict[object, object]", digests))
        if isinstance(digests, dict)
        else None,
        INPUT_IMPLEMENTATION: _canon(cast("dict[object, object]", versions))
        if isinstance(versions, dict)
        else None,
    }


def run_member_counts(conn: sqlite3.Connection, run_id: int) -> dict[str, int | None]:
    """一次 run 的成员条数（预测/下注/折账；没有折账表=None）。窗外的 run 只列条数。"""
    predictions = conn.execute(
        "SELECT COUNT(*) FROM backtest_predictions WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    bets = conn.execute(
        "SELECT COUNT(*) FROM backtest_bets WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    try:
        folds = conn.execute(
            "SELECT COUNT(*) FROM backtest_folds WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
    except sqlite3.OperationalError:  # 生产库早于 v13：没有折账表
        return {"predictions": int(predictions), "bets": int(bets), "folds": None}
    return {"predictions": int(predictions), "bets": int(bets), "folds": int(folds)}


def prediction_faces(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    """一次 run 的预测成员：``match_key`` → 概率/来源/模型身份/训练窗尾/标签。"""
    return {
        str(row["match_key"]): {
            "had_probs": _json(row["had_probs"]),
            "fair_probs": _json(row["fair_probs"]),
            "fair_source": row["fair_source"],
            "ftr": row["ftr"],
            "model_fingerprint": row["model_fingerprint"],
            "train_window_end": row["train_window_end"],
        }
        for row in conn.execute(
            """
            SELECT match_key, had_probs, fair_probs, fair_source, ftr,
                   model_fingerprint, train_window_end
            FROM backtest_predictions WHERE run_id = ?
            """,
            (run_id,),
        )
    }


def bet_faces(
    conn: sqlite3.Connection, run_id: int
) -> dict[str, list[tuple[Any, ...]]]:
    """
    一次 run 的下注成员：``种类|赛事|下注周|腿`` → 各注的账面值清单。

    注没有天然唯一键。值=该键下各注的 (注额, EV, Kelly, 终态, 派彩, 盈亏)
    升序清单——同键多注逐注都在，不因键重复而丢。
    """
    faces: dict[str, list[tuple[Any, ...]]] = {}
    for row in conn.execute(
        """
        SELECT kind, competition, placed_week, legs, stake, ev, kelly,
               status, payout, profit
        FROM backtest_bets WHERE run_id = ?
        """,
        (run_id,),
    ):
        key = "|".join(
            (str(row["kind"]), str(row["competition"]), str(row["placed_week"]))
        )
        faces.setdefault(f"{key}|{_canon(_json(row['legs']))}", []).append(
            (
                row["stake"],
                row["ev"],
                row["kelly"],
                row["status"],
                row["payout"],
                row["profit"],
            )
        )
    return {key: sorted(values) for key, values in faces.items()}


def fold_faces(
    recorded: Sequence[Mapping[str, Any]],
    recomputed: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """
    折账两侧 ``(生产, 重跑, 点名的原因)``：键=赛事|周，值=两侧都有的字段。

    折账里有的键就逐键比（:data:`_FOLD_PLUMBING` 除外）。两侧字段集不同
    （写入结构升级后一侧多出字段）=那一折无法复算并具名缺的字段——不拿新
    字段判旧行不符，也不装作旧行记过。
    """
    left = {f"{fold['competition']}|{fold['week_key']}": fold for fold in recorded}
    right = {f"{fold['competition']}|{fold['week_key']}": fold for fold in recomputed}
    reasons: dict[str, str] = {}
    sides: list[dict[str, Any]] = [{}, {}]
    for key in sorted(left.keys() | right.keys()):
        kept = [
            {
                name: value
                for name, value in rows.get(key, {}).items()
                if name not in _FOLD_PLUMBING
            }
            for rows in (left, right)
        ]
        # 只在一侧的键交给判定层（只在一侧=不符/无法复算），不在这里谈字段集
        only = (
            sorted(kept[0].keys() ^ kept[1].keys())
            if key in left and key in right
            else []
        )
        if only:
            reasons[key] = (
                f"production_fold_row_lacks_fields: 折账两侧字段集不同 {only}"
                + "（写入结构升级后才有/已不产的字段），无从逐键比"
            )
        common = kept[0].keys() & kept[1].keys()
        for index, rows in enumerate((left, right)):
            if key in rows:
                sides[index][key] = {name: kept[index][name] for name in common}
    return sides[0], sides[1], reasons


def artifact_face(run: dc_model.TrainingRun) -> dict[str, Any]:
    """训练工件的比对面：落盘形去掉拟合时刻（每次拟合都变，不是模型事实）。"""
    payload = run.to_payload()
    return {
        "artifact_id": payload["artifact_id"],
        "seed": payload["seed"],
        "versions": payload["versions"],
        "base": _drop(payload["base"], "fitted_at"),
        "bootstrap": [
            _drop(boot, "fitted_at") for boot in _dicts(payload["bootstrap"])
        ],
    }


def training_as_of(run: dc_model.TrainingRun) -> str:
    """生产训练用的 as-of 上界：bootstrap 工件记的就是它；无 bootstrap 取训练窗尾。"""
    return run.bootstrap[0].as_of if run.bootstrap else run.base.train_window_end


def rerun_backtest(
    research_copy: Path,
    *,
    duck_con: duckdb.DuckDBPyConnection,
    store: CorpusStore,
    fingerprint_conn: sqlite3.Connection | None,
    members_root: Path,
) -> BacktestRecompute | None:
    """
    在研究库备份副本上整跑一次最近的生产回测（没有已完成的 run=None）。

    ``research_copy`` 必须是一次性副本：生产侧（run、折账、预测、下注）先从
    它读出——此时它仍是生产 schema（可能是 v13 之前的库，没有折账表）；随后
    它被 ``connect_research`` 迁移并承接重跑，sidecar 落 ``members_root``。
    重跑抛错不吞：记在 ``error``，重算侧留空，由判定层如实记无法复算。
    """
    started = time.perf_counter()
    prod = sqlite3.connect(research_copy)
    prod.row_factory = sqlite3.Row
    try:
        run = latest_done_run(prod)
        if run is None:
            return None
        out = BacktestRecompute(run=run, production_schema=current_version(prod))
        run_key = f"run|{run.run_id}"
        out.recorded[LAYER_RUN] = {
            run_key: {key: run.params.get(key) for key in _PROVENANCE_KEYS}
        }
        out.recorded[LAYER_PREDICTIONS] = prediction_faces(prod, run.run_id)
        out.recorded[LAYER_BETS] = bet_faces(prod, run.run_id)
        try:
            folds = bt.fold_rows(prod, run.run_id)
        except sqlite3.OperationalError as exc:  # 生产库早于 v13：没有折账表
            out.fold_ledger = (
                f"{NO_FOLD_LEDGER}: 生产研究库 schema v{out.production_schema}"
                + f" 没有折账表（{exc}），run {run.run_id} 无折账可对"
            )
        else:
            if not folds:
                out.fold_ledger = (
                    f"{NO_FOLD_LEDGER}: run {run.run_id} 在生产研究库里零折账行"
                    + "（早于研究库 v13 的 run 不落折）"
                )
            out.recorded[LAYER_FOLDS] = {
                f"{fold['competition']}|{fold['week_key']}": fold for fold in folds
            }
    finally:
        prod.close()
    # 整次 run 读的是同一版 gold/实现：每个成员键都记下这同一组输入版本
    recorded = recorded_inputs(run.params)
    out.key_inputs = {
        key: dict(recorded) for layer in out.recorded.values() for key in layer
    }
    out.inputs = list(current_inputs(gold_reader.read_gold_meta(store)).items())
    iso = connect_research(research_copy)
    try:
        result = bt.run_backtest(
            iso,
            duck_con,
            store,
            backtest_params_of(run.params),
            label=f"{run.label}｜cutover-recompute",
            fingerprint_conn=fingerprint_conn,
            members_root=members_root,
        )
        out.rerun_run_id = result.run_id
        rerun_params = _run_params(iso, result.run_id)
        out.recomputed[LAYER_RUN] = {
            run_key: {key: rerun_params.get(key) for key in _PROVENANCE_KEYS}
        }
        out.recomputed[LAYER_PREDICTIONS] = prediction_faces(iso, result.run_id)
        out.recomputed[LAYER_BETS] = bet_faces(iso, result.run_id)
        if out.fold_ledger is None:
            recorded_folds, recomputed_folds, missing = fold_faces(
                list(out.recorded[LAYER_FOLDS].values()),
                bt.fold_rows(iso, result.run_id),
            )
            out.recorded[LAYER_FOLDS] = recorded_folds
            out.recomputed[LAYER_FOLDS] = recomputed_folds
            out.reasons.update(missing)
    except Exception as exc:  # 重跑失败如实记：不伪造重算侧
        out.error = f"{type(exc).__name__}: {exc}"[:500]
    finally:
        iso.close()
    out.seconds = time.perf_counter() - started
    return out


def _run_params(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    """一次 run 落档的 params（重跑那次自己记下的溯源）。"""
    row = conn.execute(
        "SELECT params FROM backtest_runs WHERE id = ?", (run_id,)
    ).fetchone()
    return _object(_json(row["params"])) if row is not None else {}


def retrain_artifacts(
    conn: sqlite3.Connection,
    models_dir: Path,
    work_dir: Path,
) -> TrainingRecompute:
    """
    按各联赛最新生产工件的训练截止与配置重训到 ``work_dir``（``conn`` 只读）。

    ``models_dir`` 下每个有工件的联赛子目录是一个成员。重训抛错（如样本
    不足）记进 ``reasons``，该联赛此刻的版本读不到（降级），不中断其余联赛。
    """
    started = time.perf_counter()
    out = TrainingRecompute(seconds=0.0)
    for directory in sorted(path for path in models_dir.iterdir() if path.is_dir()):
        competition = directory.name
        key = f"training|{competition}"
        stored = dc_model.list_runs(models_dir, competition)
        if not stored:
            out.reasons[key] = f"没有可读的生产工件（{directory}）"
            continue
        prod = stored[-1][0]
        out.fitted_at[competition] = prod.base.fitted_at
        name_data = f"training:{competition}:hist_matches"
        name_impl = f"training:{competition}:implementation"
        out.recorded[key] = artifact_face(prod)
        out.key_inputs[key] = {
            name_data: prod.base.data_fingerprint,
            name_impl: _canon(prod.to_payload()["versions"]),
        }
        try:
            again = dc_model.train_competition(
                conn,
                competition,
                models_dir=work_dir,
                as_of=training_as_of(prod),
                half_life_days=prod.base.half_life_days,
                n_boot=len(prod.bootstrap),
                seed=prod.seed,
            )
        except Exception as exc:  # 重训失败如实记：此刻版本读不到
            out.reasons[key] = f"隔离重训失败：{type(exc).__name__}: {exc}"[:300]
            out.inputs.extend(((name_data, None), (name_impl, None)))
            continue
        out.retrained.append(competition)
        out.recomputed[key] = artifact_face(again)
        out.inputs.extend(
            (
                (name_data, again.base.data_fingerprint),
                (name_impl, _canon(again.to_payload()["versions"])),
            )
        )
    out.seconds = time.perf_counter() - started
    return out


def _json(raw: object) -> object:
    """JSON 文本列 → 值（NULL/坏体=None；不炸只读审计）。"""
    try:
        return json.loads(str(raw)) if raw else None
    except ValueError:
        return None


def _canon(value: object) -> str:
    """规范化 JSON（定键序、紧凑）：同内容必同串，供版本比对。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _object(raw: object) -> dict[str, Any]:
    """JSON 对象体（非对象=空 dict）。"""
    return cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}


def _dicts(raw: object) -> list[dict[str, Any]]:
    """对象清单（非清单/非对象单元剔除，不炸只读审计）。"""
    return (
        [
            dict(cast("dict[str, Any]", item))
            for item in cast("list[object]", raw)
            if isinstance(item, dict)
        ]
        if isinstance(raw, list)
        else []
    )


def _drop(mapping: object, key: str) -> dict[str, Any]:
    """映射去掉一个键（非映射体=空映射）。"""
    if not isinstance(mapping, dict):
        return {}
    return {
        str(name): value
        for name, value in cast("dict[object, Any]", mapping).items()
        if str(name) != key
    }
