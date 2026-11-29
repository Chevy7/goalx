"""
期末同输入隔离复算的纯逻辑（quant-data-repair 票 06）：输入指纹、逐层逐键对账、判定。

规格：「期末固定与生产报告相同的输入成员和指纹，在隔离库全量重建，再跑策略查询及
训练/回测与结算报告。逐 ID、sid、锚和决策键对平身份、价格、可用判定、特征/标签
版本、整票与实际增量。输入漂移或降级导致无法复算时保持未结案。」

本模块只做判定、不取数：成员键、两侧值、各键记录的输入版本、此刻的输入指纹表由
编排层（``tasks.cutover_recompute_audit``）经各属主读口取齐后传入——不 import
betting/evaluation（分层），不写 SQL（ADR-0008）。

判定口径：

- **逐键三态**：对平（两侧值相等）/ 不符（两侧都有值但不等，或只在一侧有值）/
  无法复算（重算侧没有值：输入降级、旧行无记录、无可复用的重算入口）；
- **漂移**（``drifted_inputs``）：某键记录的输入版本 ≠ 此刻的版本——盘上的输入
  已不是生产读到的那版，按当下输入的重算不再是「同输入」；
- **降级**（``degraded_inputs``）：此刻读不到版本的输入；
- **具名缺口**（``not_recomputed``）：没有可复用入口、本报告没真算的层；
- **状态**：三层都没有「不符/无法复算」且无漂移无降级=成员与指纹对平
  （``members_matched``）；再加无缺口才是 ``matched``，否则一律 ``unresolved``
  ——任何一项拿不准都保持未结案，不伪造对平。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from goalx_backend.data.publications import NEW_KEY, READS_KEY

#: 报告结构版本（口径变更时递增）
REPORT_VERSION = 1
#: 逐键三态
MATCHED = "matched"  # 对平
MISMATCH = "mismatch"  # 不符
UNRESOLVABLE = "unresolvable"  # 无法复算
#: 报告状态
STATUS_MATCHED = "matched"
STATUS_UNRESOLVED = "unresolved"

#: 重算侧没有值、调用方也没点名原因时的缺省原因
NOT_RECOMPUTED = "not_recomputed"
#: ``drifted_inputs`` 每项输入列出的键上限（``keys`` 恒为全量计数）
DRIFT_SAMPLE = 50

#: 发布账 ``inputs`` 里每次尝试都变的键——不是输入版本，不进指纹
VOLATILE_INPUT_KEYS = frozenset({"next_run_at", "last_run_at", READS_KEY, NEW_KEY})


@dataclass(frozen=True)
class InputVersion:
    """一项输入此刻的版本：``version_key``=None 表示读不到（降级）。"""

    name: str
    version_key: str | None


@dataclass
class KeyResult:
    """一个成员键的对账：两侧值与判定（不符/无法复算带 ``reason``）。"""

    key: str
    verdict: str
    recorded: object = None
    recomputed: object = None
    reason: str | None = None


@dataclass
class LayerResult:
    """
    一层（身份/价格/决策）成员键的逐键对账。

    ``fingerprints``=成员键记录的输入引用汇总（引用名 → {值: 键数}）：规则版本、
    锚参考、策略版本之类，对平的键不逐个列，靠它留痕。
    """

    name: str
    keys: list[KeyResult] = field(default_factory=list)
    fingerprints: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def matched(self) -> int:
        """对平的键数。"""
        return sum(1 for key in self.keys if key.verdict == MATCHED)

    @property
    def mismatched(self) -> int:
        """不符的键数。"""
        return sum(1 for key in self.keys if key.verdict == MISMATCH)

    @property
    def unresolvable(self) -> int:
        """无法复算的键数。"""
        return sum(1 for key in self.keys if key.verdict == UNRESOLVABLE)

    def to_dict(self) -> dict[str, Any]:
        """落盘形：计数 + 每个不符键的两侧值 + 每个无法复算键的原因（对平的只计数）。"""
        unresolvable = [key for key in self.keys if key.verdict == UNRESOLVABLE]
        by_reason: dict[str, int] = {}
        for key in unresolvable:
            reason = str(key.reason)
            by_reason[reason] = by_reason.get(reason, 0) + 1
        return {
            "matched": self.matched,
            "mismatched": self.mismatched,
            "unresolvable": self.unresolvable,
            "fingerprints": self.fingerprints,
            "mismatches": [
                {
                    "key": key.key,
                    "recorded": key.recorded,
                    "recomputed": key.recomputed,
                }
                for key in self.keys
                if key.verdict == MISMATCH
            ],
            "unresolvable_by_reason": dict(sorted(by_reason.items())),
            "unresolvable_keys": [
                {"key": key.key, "reason": key.reason, "recorded": key.recorded}
                for key in unresolvable
            ],
        }


@dataclass
class CutoverReport:
    """期末同输入隔离复算报告（``to_dict`` 落盘）。"""

    through_day: str
    generated_at: str
    inputs: list[InputVersion]
    layers: dict[str, LayerResult]
    #: 输入名 → 记录了不同版本的成员键（升序）
    drifted_inputs: dict[str, list[str]]
    degraded_inputs: list[str]
    not_recomputed: list[str]
    status: str
    members_matched: bool

    def to_dict(self) -> dict[str, Any]:
        """落盘形（JSON 可序列化；``drifted_inputs`` 每项带全量键数与样例）。"""
        return {
            "schema_version": REPORT_VERSION,
            "generated_at": self.generated_at,
            "through_day": self.through_day,
            "status": self.status,
            "members_matched": self.members_matched,
            "inputs": [
                {"name": item.name, "version_key": item.version_key}
                for item in self.inputs
            ],
            "layers": {name: layer.to_dict() for name, layer in self.layers.items()},
            "drifted_inputs": {
                name: {"keys": len(keys), "sample": keys[:DRIFT_SAMPLE]}
                for name, keys in self.drifted_inputs.items()
            },
            "degraded_inputs": list(self.degraded_inputs),
            "not_recomputed": list(self.not_recomputed),
        }


def key_of(*parts: object) -> str:
    """成员键的规范形（各段以 ``|`` 相连）。"""
    return "|".join(str(part) for part in parts)


def judge_layer(
    name: str,
    recorded: Mapping[str, object],
    recomputed: Mapping[str, object],
    *,
    reasons: Mapping[str, str] | None = None,
    fingerprints: Mapping[str, Mapping[str, int]] | None = None,
) -> LayerResult:
    """
    逐键对账：键取两侧并集。

    重算侧没有值的键=无法复算，原因取 ``reasons``（没给=``not_recomputed``）；
    ``reasons`` 里点名的键即使重算侧有值也按无法复算（调用方已知这次重算不作数）；
    两侧都有值才比对。``fingerprints``=成员键记录的输入引用（引用名 → {值: 键数}）。
    """
    why = reasons or {}
    keys: list[KeyResult] = []
    for key in sorted(set(recorded) | set(recomputed)):
        left = recorded.get(key)
        if key in why or key not in recomputed:
            keys.append(
                KeyResult(key, UNRESOLVABLE, left, None, why.get(key, NOT_RECOMPUTED))
            )
            continue
        right = recomputed[key]
        verdict = MATCHED if left == right else MISMATCH
        keys.append(KeyResult(key, verdict, left, right))
    return LayerResult(
        name,
        keys,
        {
            ref: dict(sorted(values.items()))
            for ref, values in (fingerprints or {}).items()
        },
    )


def publication_input_name(dataset: str) -> str:
    """发布账某数据集作为输入时的名字（指纹表与调用方共用同一出处）。"""
    return f"publication:{dataset}"


def publication_versions(
    latest: Mapping[str, Mapping[str, Any]],
) -> list[InputVersion]:
    """
    发布账各数据集此刻的输入版本（``status`` + ``inputs`` 去掉每次尝试都变的键）。

    版本键是规范 JSON 串（键排序）：身份面=面版本与构建戳、五玩法 Silver=Bronze
    锚与构建戳、Gold=构建戳与行数、HHAD=桥面/摘要/各输入构建戳……同一输入的两次
    尝试版本键相同，输入换了才变。
    """
    out: list[InputVersion] = []
    for dataset in sorted(latest):
        row = latest[dataset]
        inputs = {
            str(name): value
            for name, value in dict(row.get("inputs") or {}).items()
            if str(name) not in VOLATILE_INPUT_KEYS
        }
        out.append(
            InputVersion(
                publication_input_name(dataset),
                f"{row.get('status')}|"
                + json.dumps(inputs, ensure_ascii=False, sort_keys=True, default=str),
            )
        )
    return out


def drifted_inputs(
    key_inputs: Mapping[str, Mapping[str, str | None]],
    current: Mapping[str, str | None],
) -> dict[str, list[str]]:
    """
    键记录的输入版本 ≠ 此刻版本 → ``{输入名: [键…（升序）]}``。

    键上没记录版本的输入不作声明（旧行没有记录，无从判漂移）；此刻读不到版本的
    输入归降级（:func:`build_report`），不在这里重复计。
    """
    out: dict[str, list[str]] = {}
    for key, inputs in key_inputs.items():
        for name, recorded in inputs.items():
            now = current.get(name)
            if recorded is None or now is None or recorded == now:
                continue
            out.setdefault(name, []).append(key)
    return {name: sorted(keys) for name, keys in sorted(out.items())}


def build_report(
    *,
    through_day: str,
    generated_at: str,
    inputs: Sequence[InputVersion],
    layers: Sequence[LayerResult],
    key_inputs: Mapping[str, Mapping[str, str | None]] | None = None,
    degraded_inputs: Iterable[str] = (),
    not_recomputed: Iterable[str] = (),
) -> CutoverReport:
    """
    装订报告：补齐漂移与降级，给出成员对平与否、状态。

    降级=调用方点名的（读失败的原文）+ 此刻读不到版本的输入 + 键记录了版本而本次
    没取到此刻版本的输入；同名去重保序。状态见模块文档。
    """
    current = {item.name: item.version_key for item in inputs}
    declared = key_inputs or {}
    degraded: list[str] = []
    for reason in (
        *degraded_inputs,
        *(
            f"{item.name}: 此刻读不到版本"
            for item in inputs
            if item.version_key is None
        ),
        *(
            f"{name}: 键记录了版本而本次没取到此刻版本"
            for name in sorted(
                {
                    name
                    for versions in declared.values()
                    for name, recorded in versions.items()
                    if recorded is not None and name not in current
                }
            )
        ),
    ):
        if reason not in degraded:
            degraded.append(reason)
    drifted = drifted_inputs(declared, current)
    clean = (
        bool(layers)
        and not drifted
        and not degraded
        and all(layer.mismatched == 0 and layer.unresolvable == 0 for layer in layers)
    )
    gaps = list(not_recomputed)
    return CutoverReport(
        through_day=through_day,
        generated_at=generated_at,
        inputs=list(inputs),
        layers={layer.name: layer for layer in layers},
        drifted_inputs=drifted,
        degraded_inputs=degraded,
        not_recomputed=gaps,
        status=STATUS_MATCHED if clean and not gaps else STATUS_UNRESOLVED,
        members_matched=clean,
    )
