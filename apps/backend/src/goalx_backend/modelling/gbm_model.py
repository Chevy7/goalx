"""
GBM 模型线（model-v2 票 02，spec S2）。

spec-v1.0 v2 计划的兑现（xG+GBM stacking）：lightgbm 多分类（h/d/a）
按联赛周重估 walk-forward（同 DC 协议），替换/并行于 DC 作为 1X2
模型侧源头。

- **特征**：G1 滞后特征（elo/xG/技统/积分差量）+ era 正典公平概率
  （市场是最强单一特征——GBM 学"残差修正"形态）
  + 错价桶特征 7 维（measure-05 剔除 inplay）；
  缺值留 NaN（lightgbm 原生处理，不插补）；
- **确定性**：deterministic=true + 固定 seed + 特征名定序（重放确定性
  与 DC 同纪律）；
- **had-only 诚实范围**：GBM 不产比分矩阵（无 λ）——hhad/ttg 模型侧
  仍走 DC/市场侧，GBM run 的 hhad/ttg 候选跳过计数不冒充；
- 训练样本=联赛训练池（cutoff 前）场次，特征经 G1 旁路面（lag_face）；
- **票 08 调参通道（可选，缺省关）**：walk-forward 窗内验证尾 early
  stopping + prereg 冻结 9 格小网格（lr×num_leaves；mdl 轴坍缩在轴心
  值），选择只用窗内数据（Kapoor L3）；缺省不调参路径逐字节同旧——
  G3 原判读不可扰动。prereg=docs/plans/method-audit-20261114/research/
  08-gbm-tuning/prereg.md（冻结先于 run）。
"""

from __future__ import annotations

# lightgbm 存根不全
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
import hashlib
import importlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import numpy as np

from goalx_backend.data.jc_hhad_features import JC_HHAD_FEATURE_KEYS
from goalx_backend.markets import SELECTIONS


def _load_lightgbm() -> Any:  # noqa: ANN401 - optional research module
    """Load optional research dependency ``lightgbm`` lazily."""
    try:
        return importlib.import_module("lightgbm")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "lightgbm is optional; run `uv sync --group research`"
        ) from exc


GBM_SEED = 20261015
_GBM_EPS = 1e-7
MIN_GBM_SAMPLES = 2  # 训练最少样本
# 历史固定超参（G3 原判读形态=轴心值；fit 缺省路径逐字节同旧）
DEFAULT_LEARNING_RATE = 0.05
DEFAULT_NUM_LEAVES = 15
DEFAULT_MIN_DATA_IN_LEAF = 20
DEFAULT_NUM_BOOST_ROUND = 100
# --- 票 08 调参通道（prereg 冻结值，docs/plans/method-audit-20261114/
# research/08-gbm-tuning/prereg.md §1——冻结先于 run，改=违约） ---
GBM_TUNING_ROUNDS = 500  # num_boost_round 上限（early stopping 头寸）
GBM_TUNING_ES_ROUNDS = 50  # early_stopping_rounds
GBM_TUNING_VAL_FRACTION = 0.2  # 窗内验证尾=训练池尾部 20% 样本（样本计数窗）
GBM_TUNING_MIN_POOL = 500  # 池低于此不调参，回退历史固定形态
GBM_TUNING_LEARNING_RATES = (0.01, 0.05, 0.2)  # 搜索轴（对数对称围轴心 0.05）
GBM_TUNING_NUM_LEAVES = (7, 15, 31)  # 搜索轴（对数对称围轴心 15）
# min_data_in_leaf 轴坍缩至轴心值 20（预算裁格对称粗化，prereg §1.3）
GBM_FEATURES = (
    # G1 滞后差量
    "elo_diff",
    "xg_for_diff",
    "xg_against_diff",
    "shots_for_diff",
    "shots_against_diff",
    "sot_for_diff",
    "sot_against_diff",
    "goal_diff_diff",
    "points_diff",
    # 市场公平概率（era 正典）——最强单一特征
    "fair_h",
    "fair_d",
    "fair_a",
    # 错价桶特征（K3 同源；ah_phase_inplay 已剔除——measure-05 PIT 契约：
    # 赛中相位计数定义上开球后才可得，不进赛前特征集）
    "ah_line_drift",
    "ou_line_drift",
    "ah_phase_pre",
    "late_move_h",
    "late_move24_h",
    "ah_home_water",
    "ou_over_water",
)
# JC hhad 收盘定价特征（票 36，E-67：prereg-33 三特征五列）——仅
# ``BacktestParams.jc_features='on'`` 时进特征面（off=特征集逐字节同旧，
# 票 08 惯例）；名源=data.jc_hhad_features 单一真相源
JC_GBM_FEATURES: tuple[str, ...] = JC_HHAD_FEATURE_KEYS


@dataclass(frozen=True)
class GBMArtifact:
    """一次 GBM 周拟合的冻结产物（predict 只读）。"""

    booster: Any  # lightgbm.Booster（存根不全走 Any）
    feature_names: tuple[str, ...]
    train_window_end: str
    data_fingerprint: str

    def predict(self, features: dict[str, float | None]) -> dict[str, float]:
        """单场预测 → h/d/a 概率（缺特征 NaN 入 lightgbm）。"""
        row = np.array(
            [
                [np.nan if (value := features.get(name)) is None else float(value)]
                for name in self.feature_names
            ]
        ).T
        raw = np.asarray(self.booster.predict(row, num_iteration=-1)[0], dtype=float)
        if (
            not np.all(np.isfinite(raw))
            or np.any(raw < 0.0)
            or not np.isclose(raw.sum(), 1.0)
        ):
            raise ValueError("invalid GBM probability vector")
        # Classification-only guard for absent classes. Do not touch score tails.
        probs = (
            (1.0 - len(SELECTIONS) * _GBM_EPS) * raw + _GBM_EPS
            if raw.min() < _GBM_EPS
            else raw
        )
        return dict(zip(SELECTIONS, (float(p) for p in probs), strict=True))


def feature_row(
    lag: dict[str, float | None],
    fair_probs: dict[str, float],
    bucket: dict[str, float | None],
    jc: Mapping[str, float | None] | None = None,
) -> dict[str, float | None]:
    """
    滞后面+公平概率+错价桶（+JC hhad 收盘三特征，票 36）→ GBM 特征行。

    jc=None（缺省/off 臂）=行为不变；on 臂传入五列（缺场由 predict 按
    名转 NaN——lightgbm 原生缺值处理）。额外键不被 GBM_FEATURES 读取，
    off 臂透传无扰动（指纹/矩阵只按 feature_names 取数）。
    """
    row: dict[str, float | None] = dict(lag)
    row["fair_h"] = fair_probs.get("h")
    row["fair_d"] = fair_probs.get("d")
    row["fair_a"] = fair_probs.get("a")
    row.update(bucket)
    if jc is not None:
        row.update(jc)
    return row


def _samples_fingerprint(
    samples: list[tuple[dict[str, float | None], str]],
    feature_names: Sequence[str] = GBM_FEATURES,
) -> str:
    """
    数据指纹：排序后的规范行序列化 sha256（dc_model._rows_fingerprint 同构）。

    票 11——旧 ``lgbm-{n}`` 公式同样本数必碰撞，升级为行内容哈希。
    规范行 = 特征集定序的特征单元 + 赛果字母。缺/None 单元 =
    ``nan``（与训练矩阵的 NaN 语义一致）；浮点 repr 原样入串（最短往返
    表示——精确内容寻址，不做量级舍入）；赛果小写归一（与 fit 标签
    归一同语义）。行按串排序后连接（顺序无关，与 DC 侧排序规范一致）。
    特征集入指纹（票 36：on/off 臂不同特征面 ⇒ 不同身份，L-19）。
    """
    canonical_rows: list[str] = []
    for features, outcome in samples:
        cells = [
            "nan" if (value := features.get(name)) is None else repr(float(value))
            for name in feature_names
        ]
        canonical_rows.append("|".join([*cells, outcome.lower()]))
    canonical = "\n".join(sorted(canonical_rows))
    return f"lgbm-{hashlib.sha256(canonical.encode()).hexdigest()}"


def _to_matrix(
    samples: list[tuple[dict[str, float | None], str]],
    feature_names: Sequence[str] = GBM_FEATURES,
) -> tuple[np.ndarray, np.ndarray]:
    """样本 → (特征矩阵, 标签向量)——fit/调参共用（缺=NaN 原生入 lightgbm）。"""
    matrix = np.array(
        [
            [
                np.nan if (value := sample[0].get(name)) is None else float(value)
                for name in feature_names
            ]
            for sample in samples
        ]
    )
    labels = np.array([SELECTIONS.index(sample[1].lower()) for sample in samples])
    return matrix, labels


def _base_params(
    learning_rate: float, num_leaves: int, min_data_in_leaf: int
) -> dict[str, float | int | bool | str]:
    """LightGBM 参数面（票 08：feature_fraction/bagging/seed 三键不动）。"""
    return {
        "objective": "multiclass",
        "num_class": 3,
        "verbosity": -1,
        "seed": GBM_SEED,
        "deterministic": True,
        "force_row_wise": True,
        "num_threads": 1,
        "learning_rate": learning_rate,
        "num_leaves": num_leaves,
        "min_data_in_leaf": min_data_in_leaf,
        "feature_fraction": 0.8,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
    }


def fit_gbm_model(
    samples: list[tuple[dict[str, float | None], str]],
    *,
    train_window_end: str,
    learning_rate: float = DEFAULT_LEARNING_RATE,
    num_leaves: int = DEFAULT_NUM_LEAVES,
    min_data_in_leaf: int = DEFAULT_MIN_DATA_IN_LEAF,
    num_boost_round: int = DEFAULT_NUM_BOOST_ROUND,
    feature_names: Sequence[str] = GBM_FEATURES,
) -> GBMArtifact:
    """
    联赛训练池样本 → lightgbm 多分类。

    samples 每项 =（特征行, 赛果字母）；确定性：seed 固定 +
    deterministic 参数 + 特征定序。样本 <MIN_TRAIN 时抛 ValueError
    （引擎层按 thin week 计数跳过）。超参 kwargs 缺省=历史固定形态
    （票 08：不调参路径逐字节同旧，G3 原判读不可扰动）；调参轮由
    tune_gbm_model 选出配置后显式传入。feature_names 缺省=GBM_FEATURES
    （票 36：on 臂=GBM_FEATURES+JC_GBM_FEATURES，off 臂缺省逐字节同旧）。
    """
    if len(samples) < MIN_GBM_SAMPLES:
        raise ValueError(f"GBM 训练样本不足（{len(samples)}<{MIN_GBM_SAMPLES}）")
    lgb = _load_lightgbm()
    names = tuple(feature_names)
    matrix, labels = _to_matrix(samples, names)
    dataset = lgb.Dataset(matrix, label=labels, feature_name=list(names))
    params = _base_params(learning_rate, num_leaves, min_data_in_leaf)
    booster = lgb.train(
        params,
        dataset,
        num_boost_round=num_boost_round,
        callbacks=[lgb.log_evaluation(0)],
    )
    return GBMArtifact(
        booster=booster,
        feature_names=names,
        train_window_end=train_window_end,
        data_fingerprint=_samples_fingerprint(samples, names),
    )


@dataclass(frozen=True)
class GBMTuningChoice:
    """一周调参胜出配置（prereg §1.2 选择规则的产物）。"""

    learning_rate: float
    num_leaves: int
    min_data_in_leaf: int
    best_iteration: int
    val_logloss: float


def _tuning_grid() -> tuple[tuple[float, int, int], ...]:
    """冻结 9 格枚举（nl 升→lr 升固定序；选择排序与枚举序无关）。"""
    return tuple(
        (lr, nl, DEFAULT_MIN_DATA_IN_LEAF)
        for nl in GBM_TUNING_NUM_LEAVES
        for lr in GBM_TUNING_LEARNING_RATES
    )


def _select_best(candidates: list[GBMTuningChoice]) -> GBMTuningChoice:
    """
    选择规则（prereg §1.2）：验证 logloss 最小胜出。

    严格并列（圆 1e-12 后相等）按 (num_leaves, min_data_in_leaf,
    learning_rate) 字典序升取首个。
    """

    def sort_key(choice: GBMTuningChoice) -> tuple[float, int, int, float]:
        return (
            round(choice.val_logloss, 12),
            choice.num_leaves,
            choice.min_data_in_leaf,
            choice.learning_rate,
        )

    return min(candidates, key=sort_key)


def tune_gbm_model(
    samples: list[tuple[dict[str, float | None], str]],
    feature_names: Sequence[str] = GBM_FEATURES,
) -> GBMTuningChoice | None:
    """
    逐周小网格调参（票 08 prereg 冻结协议）。

    验证尾=池尾 ``GBM_TUNING_VAL_FRACTION`` 样本（位置式切分，池天然
    时序）；逐配置 ES(``GBM_TUNING_ES_ROUNDS``) 上限 ``GBM_TUNING_ROUNDS``
    轮，验证尾 multi_logloss 最小者胜（并列 tie-break 见 _select_best）。
    池 <``GBM_TUNING_MIN_POOL`` 返回 None（调用方回退历史固定形态）。
    只用传入样本（cutoff 前训练池）——无前视由构造保证：调参与 early
    stopping 均不见 cutoff 后任何数据。feature_names 缺省=GBM_FEATURES
    （票 36 on 臂=扩展特征面，调参与拟合同面）。
    """
    n = len(samples)
    if n < GBM_TUNING_MIN_POOL:
        return None
    lgb = _load_lightgbm()
    matrix, labels = _to_matrix(samples, tuple(feature_names))
    cut = n - max(MIN_GBM_SAMPLES, int(n * GBM_TUNING_VAL_FRACTION))
    train = lgb.Dataset(matrix[:cut], label=labels[:cut])
    val = lgb.Dataset(matrix[cut:], label=labels[cut:], reference=train)
    candidates: list[GBMTuningChoice] = []
    for learning_rate, num_leaves, min_data_in_leaf in _tuning_grid():
        booster = lgb.train(
            _base_params(learning_rate, num_leaves, min_data_in_leaf),
            train,
            num_boost_round=GBM_TUNING_ROUNDS,
            valid_sets=[val],
            callbacks=[
                lgb.early_stopping(GBM_TUNING_ES_ROUNDS, verbose=False),
                lgb.log_evaluation(0),
            ],
        )
        val_logloss = float(booster.best_score["valid_0"]["multi_logloss"])
        best_iteration = int(booster.best_iteration or GBM_TUNING_ROUNDS)
        candidates.append(
            GBMTuningChoice(
                learning_rate=learning_rate,
                num_leaves=num_leaves,
                min_data_in_leaf=min_data_in_leaf,
                best_iteration=best_iteration,
                val_logloss=val_logloss,
            )
        )
    return _select_best(candidates)


def _mean_best_iteration(tuned: list[dict[str, object]]) -> float | None:
    """调参周 ES best_iteration 均值（无调参周=None 不假装）。"""
    if not tuned:
        return None
    iterations: list[int] = []
    for entry in tuned:
        # 日志行由 _fit_week_model 写入（best_iteration=int），object 面
        # 收窄与 alpha_survival 的 float(entry[...]) 同先例
        iterations.append(int(cast("int | str", entry["best_iteration"])))
    return round(sum(iterations) / len(iterations), 1)


def gbm_tuning_summary(log: list[dict[str, object]]) -> dict[str, object]:
    """
    逐周调参日志 → run summary 块（票 08：逐 era 选中配置表的数据面）。

    形状对齐 alpha_survival：per_era/per_year 桶 + 配置计数分布；回退周
    （池不足）单列不冒充调参周。配置键 = ``lr/num_leaves/min_data_in_leaf``；
    每桶 top 配置并列取字典序小（确定性，无随机源）。
    """
    if not log:
        return {"n_weeks": 0}
    tuned = [entry for entry in log if not entry.get("fallback")]
    fallback_weeks = len(log) - len(tuned)
    config_counts: dict[str, int] = {}
    buckets: dict[str, dict[str, dict[str, int]]] = {"era": {}, "year": {}}
    for entry in tuned:
        key = (
            f"{entry['learning_rate']}/{entry['num_leaves']}"
            f"/{entry['min_data_in_leaf']}"
        )
        config_counts[key] = config_counts.get(key, 0) + 1
        week = str(entry.get("week") or "")
        year = week[:4] if week[:4].isdigit() else "unknown"
        for face, tag in (("era", str(entry.get("era", "unknown"))), ("year", year)):
            stats = buckets[face].setdefault(tag, {})
            stats[key] = stats.get(key, 0) + 1
    top_faces = {
        face: {
            tag: {
                "n": sum(counts.values()),
                "top_config": sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][
                    0
                ],
            }
            for tag, counts in sorted(tags.items())
        }
        for face, tags in buckets.items()
    }
    return {
        "n_weeks": len(log),
        "tuned_weeks": len(tuned),
        "fallback_weeks": fallback_weeks,
        "config_counts": dict(sorted(config_counts.items())),
        "mean_best_iteration": _mean_best_iteration(tuned),
        "per_era": top_faces["era"],
        "per_year": top_faces["year"],
    }
