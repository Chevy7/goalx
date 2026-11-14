"""票 13 前向确认机具（docs/plans 研究件）的单元测试。

覆盖任务书要求的四面：McNemar 精确 p 黄金例（手算）、排除集幂等
（含冻结文件 sha 守恒）、空态「未到期」（不出统计量不判读）、
dry-run 不写账（历史尾周伪前向面，零前向读数）；另钉功效目标 28
的精确枚举复算、前向面资格判据（排除集/回溯/单臂/窗外）、检查点
两触发与未到期路径「只计数不分组」的机械 peeking 禁令。
correctness 批修（F1–F5）：月读面方向盲向三量（修订 2：(b,c) 不可解
测试钉住）、月读日栅栏（--force-off-schedule 记 DEVIATION）、run 身份
披露与最新行僵尸甄别、binom_sf Fraction 精确（n≤300 域）、--as-of
非法输入干净退出。
"""

import hashlib
import importlib.util
import json
import math
import sqlite3
import sys
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_RESEARCH = _REPO / "docs/plans/method-audit-20261114/research/13-forward-confirm"
_SCRIPT = _RESEARCH / "evaluate_forward.py"
_EXCLUSION_FILE = _RESEARCH / "exclusion-set.json"


def _load_tool():
    spec = importlib.util.spec_from_file_location("ma13_evaluate_forward", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 装饰器需要模块已注册
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tool():
    return _load_tool()


# --- 合成 run 库 -------------------------------------------------------------


def _make_db(
    path: Path,
    arms: dict[str, list[tuple[str, str, float]]],
    *,
    statuses: dict[str, str] | None = None,
) -> Path:
    """合成研究库：label → [（联赛, 周, α）] 行落 summary.fusion_alpha.weekly_log。"""

    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE backtest_runs (
            id INTEGER PRIMARY KEY, label TEXT NOT NULL, params TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'failed')),
            created_at TEXT NOT NULL, finished_at TEXT, summary TEXT
        )
        """
    )
    for run_id, (label, cells) in enumerate(arms.items(), start=1):
        weekly_log = [
            {"competition": comp, "week": week, "era": "trajectory", "alpha": alpha}
            for comp, week, alpha in cells
        ]
        status = (statuses or {}).get(label, "done")
        conn.execute(
            "INSERT INTO backtest_runs VALUES (?,?,?,?,?,?,?)",
            (
                run_id,
                label,
                "{}",
                status,
                "2026-11-20T00:00:00",
                "2026-11-20T01:00:00" if status == "done" else None,
                json.dumps({"fusion_alpha": {"weekly_log": weekly_log}}),
            ),
        )
    conn.commit()
    conn.close()
    return path


def _frozen_keys(tool) -> frozenset[tuple[str, str]]:
    return tool.load_exclusion(_EXCLUSION_FILE).keys


def _league_keys(tool, league: str) -> list[tuple[str, str]]:
    """冻结排除集内指定联赛的全部键（升序；合成库原料，成员资格有保）。"""

    return sorted(k for k in _frozen_keys(tool) if k[0] == league)


def _real_tail_keys(tool, league: str, n: int) -> list[str]:
    """冻结排除集内指定联赛的最后 n 个真实周键。"""

    return [week for _, week in _league_keys(tool, league)[-n:]]


# --- McNemar 精确 p 黄金例（手算） -------------------------------------------


def test_mcnemar_golden_hand_computed(tool) -> None:
    # b=8, c=1：p = (C(9,8)+C(9,9))/2^9 = 10/512
    assert tool.exact_mcnemar_p(8, 1) == 10 / 512
    # b=c=1：p = P(Bin(2,.5)≥1) = 3/4
    assert tool.exact_mcnemar_p(1, 1) == 0.75
    # b=0：p = 1（方向 GBM>DC 无任何支持）
    assert tool.exact_mcnemar_p(0, 5) == 1.0
    # 全胜：p = 0.5^n（精确二项无 0 值——表述层禁 0.0000 的根）
    assert tool.exact_mcnemar_p(12, 0) == 0.5**12


def test_mcnemar_prereg_table_boundary(tool) -> None:
    # prereg §4 表行：n=28, k*=19 ⇒ P(Bin(28,.5)≥19)=0.043579…（恰过 0.05 门临界构成）
    assert tool.exact_mcnemar_p(19, 9) == pytest.approx(0.04357927665114403, abs=1e-15)
    assert tool.critical_value(28) == 19
    assert tool.critical_value(27) == 19


def test_fmt_p_never_prints_zero_zero_zero_zero(tool) -> None:
    assert tool.fmt_p(0.01953125).startswith("p=0.0195")
    tiny = tool.fmt_p(0.5**40)
    assert tiny.startswith("p<0.0001")
    assert "0.0000" not in tiny
    assert "0.0000" not in tool.fmt_p(0.0499)
    assert "0.0000" not in tool.fmt_p(1.0)


def test_mcnemar_rejects_zero_discordance(tool) -> None:
    with pytest.raises(ValueError, match="不一致格数为零"):
        tool.exact_mcnemar_p(0, 0)


def test_binom_sf_exact_rational_to_n300(tool) -> None:
    # F4：Fraction 精确有理求和（零中间舍入，末了一次 float 舍入）——
    # p=0.5 下与整数尾和/2^n 的正确舍入商逐位一致（n=300 设计域）
    assert tool.binom_sf(300, 300, 0.5) == 2.0**-300
    assert tool.binom_sf(299, 300, 0.5) == 301 * 2.0**-300
    tail = sum(math.comb(300, i) for i in range(150, 301))
    assert tool.binom_sf(150, 300, 0.5) == tail / 2**300
    # 中间零舍入契约：任意 p（非 1/2 同理）= 逐项 Fraction 镜像的正确舍入
    # （q=1−Fraction(p) 而非 Fraction(1−p)——保证 p+q 恰为 1，全尾恒 1.0）
    mirror = float(
        sum(
            Fraction(math.comb(40, i))
            * Fraction(0.7) ** i
            * (1 - Fraction(0.7)) ** (40 - i)
            for i in range(25, 41)
        )
    )
    assert tool.binom_sf(25, 40, 0.7) == mirror
    assert tool.binom_sf(0, 40, 0.7) == 1.0  # 全尾=1
    assert tool.binom_sf(20, 80, 0.7) > tool.binom_sf(40, 80, 0.7) > 0.0  # 单调


# --- 功效目标 28：精确枚举复算（教训 #34 数字入档） --------------------------


def test_power_target_frozen_at_28(tool) -> None:
    pi = 786 / 1068
    assert tool.minimal_n_for_power(pi) == 28
    assert tool.power_at(28, pi) >= 0.80
    assert tool.power_at(27, pi) < 0.80
    tool.check_frozen_constants()  # 冻结常量与复算一致（篡改守卫不触发）


def test_closed_form_approx_band(tool) -> None:
    # 闭式正态近似 n₀ ≈ 25.58（prereg §4 展示值；非冻结值）
    assert abs(tool.closed_form_n(786 / 1068) - 25.58) < 0.05


def test_frozen_constant_tamper_guard(tool) -> None:
    tool.N_TARGET_DISCORDANT = 26  # 模拟篡改冻结门槛
    with pytest.raises(ValueError, match="冻结功效目标 26 ≠ 精确复算 28"):
        tool.check_frozen_constants()


# --- 排除集：生成幂等 + 冻结文件 sha 守恒 -----------------------------------


def test_exclusion_set_generation_idempotent(tool, tmp_path) -> None:
    db = _make_db(
        tmp_path / "arch.db",
        {
            "ma12-dc-era-control": [
                ("E0", "2026-W30", 0.0),
                ("E0", "2026-W46", 0.1),
                ("D1", "2026-W44", 0.0),  # DC 独有键
            ],
            "ma12-gbm-tuned": [
                ("E0", "2026-W30", 0.06),
                ("E0", "2026-W46", 0.0),
                ("T1", "2026-W45", 0.1),  # GBM 独有键
            ],
        },
    )
    first = tool.make_exclusion_payload(db)
    second = tool.make_exclusion_payload(db)
    assert tool.serialize_payload(first) == tool.serialize_payload(second)
    assert first["n_union"] == 4  # 3 ∪ 3，共同 2
    assert first["n_common"] == 2
    assert first["only_dc"] == ["D1|2026-W44"]
    assert first["only_gbm"] == ["T1|2026-W45"]
    assert first["keys"] == [
        "D1|2026-W44",
        "E0|2026-W30",
        "E0|2026-W46",
        "T1|2026-W45",
    ]


def test_exclusion_set_skips_zombie_rows(tool, tmp_path) -> None:
    # label 有 running 僵尸行且无 done ⇒ fail-loud（票 12 甄别法）
    db = _make_db(
        tmp_path / "zombie.db",
        {
            "ma12-dc-era-control": [("E0", "2026-W30", 0.0)],
            "ma12-gbm-tuned": [("E0", "2026-W30", 0.1)],
        },
        statuses={"ma12-dc-era-control": "running"},
    )
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        with pytest.raises(ValueError, match="无 done run"):
            tool.find_run_by_label(conn, "ma12-dc-era-control")
    finally:
        conn.close()


def test_frozen_exclusion_file_sha_intact(tool) -> None:
    # 冻结清单 sha256 守恒（排除集不得随结果调整的机械守卫）
    digest = hashlib.sha256(_EXCLUSION_FILE.read_bytes()).hexdigest()
    assert digest == tool.EXCLUSION_SHA256
    exclusion = tool.load_exclusion(_EXCLUSION_FILE)
    assert len(exclusion.keys) == 3908
    assert ("T1", "2026-W46") in exclusion.keys  # 末键=冻结周（W46 整周排除）
    assert ("E0", "2026-W47") not in exclusion.keys  # 前向周不在排除集


def test_load_exclusion_fail_loud_on_tamper(tool, tmp_path) -> None:
    tampered = tmp_path / "tampered.json"
    tampered.write_text(
        '{"n_union": 1, "n_common": 1, "keys": ["E0|2026-W47"]}', "utf-8"
    )
    with pytest.raises(ValueError, match="sha256 不符"):
        tool.load_exclusion(tampered)
    with pytest.raises(ValueError, match="缺失"):
        tool.load_exclusion(tmp_path / "missing.json")


# --- 前向面资格判据 ------------------------------------------------------------


def _face_of(tool, pairs: dict[tuple[str, str], tuple[float, float]]):
    face_dc = {key: value[0] for key, value in pairs.items()}
    face_gbm = {key: value[1] for key, value in pairs.items()}
    exclusion = tool.load_exclusion(_EXCLUSION_FILE)
    return tool.build_forward_face(face_dc, face_gbm, exclusion)


def test_forward_face_eligibility_rules(tool) -> None:
    hist = _league_keys(tool, "T1")[-1]
    face = _face_of(
        tool,
        {
            hist: (0.0, 0.0),  # 排除集内真实历史键（重走，剔除）
            ("XX", "2026-W40"): (0.0, 0.0),  # 不在排除集但周<W47 ⇒ 回溯（gold 回填）
            ("E0", "2026-W47"): (0.0, 0.06),  # 前向配对格（W47 起算恰界入面）
            ("E0", "2026-W48"): (0.0, 0.0),  # 前向配对格
            ("E0", "2027-W25"): (0.0, 0.0),  # 前向格但窗外（>W19，披露不进门）
        },
    )
    assert ("E0", "2026-W47") in face.pairs
    assert ("E0", "2026-W48") in face.pairs
    assert face.retro == [("XX", "2026-W40")]
    assert face.beyond_window == [("E0", "2027-W25")]
    assert face.single_arm == []
    assert face.n_rewalked == 1
    assert set(tool.read_window(face)) == {("E0", "2026-W47"), ("E0", "2026-W48")}


def test_forward_face_single_arm_keys_disclosed(tool) -> None:
    face_dc = {("E0", "2026-W47"): 0.0, ("E0", "2026-W48"): 0.1}
    face_gbm = {("E0", "2026-W47"): 0.06}  # GBM 臂缺 W48（fit_failed 类）
    exclusion = tool.load_exclusion(_EXCLUSION_FILE)
    face = tool.build_forward_face(face_dc, face_gbm, exclusion)
    assert face.single_arm == [("E0", "2026-W48")]
    assert set(face.pairs) == {("E0", "2026-W47")}


def test_survivor_boundary_is_geq_alpha_step(tool) -> None:
    assert tool.is_survivor(0.05)  # 恰在门线=存活（α≥0.05，G3 同门）
    assert not tool.is_survivor(0.049999)
    assert tool.is_survivor(1.0)
    assert not tool.is_survivor(0.0)


def test_due_status_triggers(tool) -> None:
    due, reason_a = tool.due_status(28, date(2026, 12, 15))
    assert due
    assert "触发 A" in reason_a
    not_due, reason = tool.due_status(27, date(2027, 5, 16))
    assert not not_due  # cap 当日（第 26 周末日）仍未触发 B
    assert "27" in reason
    due_b, reason_b = tool.due_status(4, date(2027, 5, 17))
    assert due_b
    assert "触发 B" in reason_b


def test_due_status_monthly_fence(tool) -> None:
    # F2：n≥28 但 as-of 非月读日 ⇒ 栅栏拒发；--force-off-schedule 记 DEVIATION；
    # 越 cap（触发 B 兜底）不受栅栏限制
    fenced, reason = tool.due_status(28, date(2027, 2, 10))
    assert not fenced
    assert "月读日栅栏拒发终读" in reason
    assert "2027-02-15" in reason  # 月读日清单可见（次一月读日）
    forced, dev_reason = tool.due_status(28, date(2027, 2, 10), force_off_schedule=True)
    assert forced
    assert "DEVIATION" in dev_reason
    due_cap, _ = tool.due_status(28, date(2027, 5, 18))
    assert due_cap


# --- 空态/不足 n：「未到期」诚实输出，不判读 ---------------------------------


def _run_cli(tool, argv: list[str], capsys) -> tuple[int, str]:
    code = tool.main(argv)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def test_empty_forward_face_reports_not_due(tool, tmp_path, capsys) -> None:
    # 前向 run 只重走历史（全部键 ∈ 排除集）⇒ 前向配对格 0 ⇒ 未到期
    hist = _league_keys(tool, "T1")[-2:]
    db = _make_db(
        tmp_path / "fwd.db",
        {
            "ma13-forward-dc-control": [(c, w, 0.0) for c, w in hist],
            "ma13-forward-gbm-tuned": [(c, w, 0.06) for c, w in hist],
        },
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2026-12-15"], capsys)
    assert code == 3
    assert "未到期" in out
    assert "前向配对格 0" in out
    assert "verdict" not in out
    assert "p=" not in out


def test_insufficient_n_hides_composition_and_p(tool, tmp_path, capsys) -> None:
    # 10 前向格、3 不一致（b=2/c=1，<28），未越 cap ⇒ 未到期：
    # 方向盲向三量（修订 2）可见——累计新周数 10、n 不一致格 3、两臂存活
    # 合计 3；分臂边际（可逆推 b/c）、b/c 构成与 p 不可见
    dc = [("E0", "2026-W47", 0.0), ("E0", "2026-W48", 0.06), ("D1", "2026-W49", 0.0)]
    dc += [(f"L{i}", f"2027-W{i:02d}", 0.0) for i in range(1, 8)]  # 一致不活 7 格
    gbm = [("E0", "2026-W47", 0.06), ("E0", "2026-W48", 0.0), ("D1", "2026-W49", 0.06)]
    gbm += [(f"L{i}", f"2027-W{i:02d}", 0.0) for i in range(1, 8)]
    db = _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": dc, "ma13-forward-gbm-tuned": gbm},
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2026-12-15"], capsys)
    assert code == 3
    assert "未到期" in out
    assert "禁判读" in out
    assert "n 不一致格 3" in out
    assert "累计新周数（配对格）10" in out
    assert "存活合计 3" in out
    assert "DC 存活" not in out  # 分臂边际泄方向（修订 2 删）
    assert "GBM 存活" not in out
    assert "b（GBM" not in out
    assert "[verdict]" not in out
    assert "p=" not in out


def test_monthly_face_direction_blind_bc_unsolvable(tool, tmp_path, capsys) -> None:
    """修订 2：三量输出下 (b,c) 不可解——两组不同 (b,c) 产出相同输出。

    面 A（b=2,c=1）与面 B（b=1,c=2）方向相反，但累计新周数 10、n 不一致
    格 3、存活合计 3 全同——[accrual] 行逐字节一致，效应方向对月读不可见。
    （分臂边际可经恒等式 b=(n+alive_gbm−alive_dc)/2 逆推配对构成，故不披露。）
    """
    base = [(f"L{i}", f"2027-W{i:02d}", 0.0, 0.0) for i in range(1, 8)]  # 7 一致不活
    face_a = [
        *base,
        ("E0", "2026-W47", 0.0, 0.06),  # b：GBM 活 DC 不活
        ("E0", "2026-W48", 0.0, 0.06),  # b
        ("D1", "2026-W49", 0.06, 0.0),  # c：DC 活 GBM 不活
    ]
    face_b = [
        *base,
        ("E0", "2026-W47", 0.0, 0.06),  # b
        ("E0", "2026-W48", 0.06, 0.0),  # c
        ("D1", "2026-W49", 0.06, 0.0),  # c
    ]
    accrual_lines = []
    for name, cells in (("fwd-a.db", face_a), ("fwd-b.db", face_b)):
        db = _make_db(
            tmp_path / name,
            {
                "ma13-forward-dc-control": [(c, w, dc_a) for c, w, dc_a, _ in cells],
                "ma13-forward-gbm-tuned": [(c, w, gbm_a) for c, w, _, gbm_a in cells],
            },
        )
        code, out = _run_cli(tool, [str(db), "--as-of", "2027-01-15"], capsys)
        assert code == 3
        assert "[verdict]" not in out
        assert "p=" not in out
        assert "DC 存活" not in out
        assert "GBM 存活" not in out
        (accrual,) = (ln for ln in out.splitlines() if ln.startswith("[accrual]"))
        accrual_lines.append(accrual)
    assert accrual_lines[0] == accrual_lines[1]  # 不同 (b,c) 同输出=不可解
    assert "存活合计 3" in accrual_lines[0]


def test_forward_db_without_runs_fails_loud(tool, tmp_path, capsys) -> None:
    db = _make_db(tmp_path / "empty.db", {"other-label": [("E0", "2026-W30", 0.0)]})
    code, out = _run_cli(tool, [str(db), "--as-of", "2026-12-15"], capsys)
    assert code == 2
    assert "无 done run" in out


def test_weekly_log_missing_fails_loud(tool, tmp_path, capsys) -> None:
    conn = sqlite3.connect(tmp_path / "nowl.db")
    conn.execute(
        "CREATE TABLE backtest_runs (id INTEGER PRIMARY KEY, label TEXT, params TEXT,"
        " status TEXT, created_at TEXT, finished_at TEXT, summary TEXT)"
    )
    conn.execute(
        "INSERT INTO backtest_runs VALUES (1,'ma13-forward-dc-control','{}','done',"
        "'t',NULL,'{\"fusion_alpha\": {}}')"
    )
    conn.commit()
    conn.close()
    code, out = _run_cli(
        tool, [str(tmp_path / "nowl.db"), "--as-of", "2026-12-15"], capsys
    )
    assert code == 2
    assert "weekly_log" in out


def _hist_db(tool, tmp_path: Path, name: str = "fwd.db") -> Path:
    """两臂只重走历史（空前向面）的合成库：run 1=DC done、run 2=GBM done。"""

    hist = _league_keys(tool, "T1")[-2:]
    return _make_db(
        tmp_path / name,
        {
            "ma13-forward-dc-control": [(c, w, 0.0) for c, w in hist],
            "ma13-forward-gbm-tuned": [(c, w, 0.06) for c, w in hist],
        },
    )


def test_latest_run_not_done_fails_loud(tool, tmp_path, capsys) -> None:
    # F3：run1 done + run3 running（同 label 最新行非 done）⇒ exit 2 拒读，
    # 不静默落回旧 done run（与排除集生成侧僵尸甄别对称）
    db = _hist_db(tool, tmp_path, "zombie-latest.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO backtest_runs VALUES (3,'ma13-forward-dc-control','{}',"
        "'running','2026-12-01T00:00:00',NULL,NULL)"
    )
    conn.commit()
    conn.close()
    code, out = _run_cli(tool, [str(db), "--as-of", "2026-12-15"], capsys)
    assert code == 2
    assert "run 3" in out
    assert "非 done" in out
    assert "[verdict]" not in out


def test_run_identity_disclosed(tool, tmp_path, capsys) -> None:
    # F3：正常路径披露所读 run_id+created_at（读数可追溯到具体 run 行）
    db = _hist_db(tool, tmp_path)
    code, out = _run_cli(tool, [str(db), "--as-of", "2026-12-15"], capsys)
    assert code == 3
    assert "ma13-forward-dc-control ← run 1（created 2026-11-20T00:00:00）" in out
    assert "ma13-forward-gbm-tuned ← run 2（created 2026-11-20T00:00:00）" in out


def test_bad_as_of_clean_usage_error(tool, tmp_path, capsys) -> None:
    # F5：--as-of 非法日期 ⇒ [ERROR] 干净退出 1，不裸 traceback
    db = _hist_db(tool, tmp_path)
    for bad in ("2027-2-10", "not-a-date"):
        code, out = _run_cli(tool, [str(db), "--as-of", bad], capsys)
        assert code == 1
        assert "[ERROR]" in out
        assert "--as-of" in out


# --- 终读路径（合成面：触发 A/B + 判决词逐字） --------------------------------


CONFIRM = (
    "确认 ⇒ 「E-51 升级为三窗确认」：家族 C 的重开问题转 L-30 人裁（仍不自动重开）"
)
NOT_CONFIRM = (
    "未确认 ⇒ 「E-51 维持 candidate，本线 parked」：留门重开条件="
    "新纪元数据/协议升级/独立面信号再现（不直接关闭原则）"
)


def test_terminal_read_trigger_a_confirm(tool, tmp_path, capsys) -> None:
    # 40 前向格全 GBM 活 DC 不活 ⇒ b=40 ≥ 28 触发 A；p=0.5^40 < 0.05 ⇒ 确认
    cells = [(f"L{i % 3}", f"2027-W{i // 3 + 1:02d}", 0.0) for i in range(40)]
    gbm_cells = [(comp, week, 0.06) for comp, week, _ in cells]
    db = _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": cells, "ma13-forward-gbm-tuned": gbm_cells},
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2027-01-15"], capsys)
    assert code == 0
    assert "触发 A" in out
    assert "b（GBM 活 DC 不活）=40" in out
    assert "p<0.0001" in out
    assert "PASS" in out
    assert CONFIRM in out
    assert NOT_CONFIRM not in out


def _mature_db(tmp_path: Path) -> Path:
    """触发 A 量已到（40 前向格全 b 侧）的合成库。"""

    cells = [(f"L{i % 3}", f"2027-W{i // 3 + 1:02d}", 0.0) for i in range(40)]
    gbm_cells = [(comp, week, 0.06) for comp, week, _ in cells]
    return _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": cells, "ma13-forward-gbm-tuned": gbm_cells},
    )


def test_monthly_fence_blocks_offschedule_terminal_read(tool, tmp_path, capsys) -> None:
    # F2：n=40 ≥28 但 as-of 2027-02-10（非月读日）⇒ 栅栏拒发终读：
    # exit 3、提示 --force-off-schedule 与月读日清单，无终读无判决
    db = _mature_db(tmp_path)
    code, out = _run_cli(tool, [str(db), "--as-of", "2027-02-10"], capsys)
    assert code == 3
    assert "月读日栅栏拒发终读" in out
    assert "--force-off-schedule" in out
    assert "2027-02-15" in out
    assert "b（GBM" not in out  # 方向盲向面，无终读构成
    assert "[verdict]" not in out


def test_force_off_schedule_reads_with_deviation_marker(tool, tmp_path, capsys) -> None:
    # F2：--force-off-schedule 越栅栏终读，输出记 DEVIATION（偏差如实标注）
    db = _mature_db(tmp_path)
    code, out = _run_cli(
        tool, [str(db), "--as-of", "2027-02-10", "--force-off-schedule"], capsys
    )
    assert code == 0
    assert "DEVIATION" in out
    assert "b（GBM 活 DC 不活）=40" in out
    assert CONFIRM in out


def test_terminal_read_trigger_b_underpowered(tool, tmp_path, capsys) -> None:
    # 仅 6 前向格、全 DC 活 GBM 不活：n<28 但越 cap ⇒ 触发 B 终读（p=1 ⇒ 未确认）
    weeks = ["2026-W47", "2026-W48", "2026-W49", "2027-W01", "2027-W02", "2027-W03"]
    cells = [(f"L{i}", week, 0.1) for i, week in enumerate(weeks)]
    gbm_cells = [(comp, week, 0.0) for comp, week, _ in cells]
    db = _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": cells, "ma13-forward-gbm-tuned": gbm_cells},
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2027-05-17"], capsys)
    assert code == 0
    assert "触发 B" in out
    assert "c（DC 活 GBM 不活）=6" in out
    assert "FAIL" in out
    assert NOT_CONFIRM in out
    assert CONFIRM not in out


def test_terminal_read_window_cap_excludes_w20_plus(tool, tmp_path, capsys) -> None:
    # W25 格（b 侧）被终读窗剔除：窗内 30 格 b=30 触发 A，窗外 3 键披露不进门
    cells = [(f"L{i % 3}", f"2027-W{i // 3 + 1:02d}", 0.0) for i in range(30)]
    cells += [("E0", "2027-W25", 0.0), ("E1", "2027-W25", 0.0), ("D1", "2027-W25", 0.0)]
    gbm_cells = [(comp, week, 0.06) for comp, week, _ in cells]
    db = _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": cells, "ma13-forward-gbm-tuned": gbm_cells},
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2027-01-15"], capsys)
    assert code == 0
    assert "b（GBM 活 DC 不活）=30" in out  # 窗外 3 键不计入
    assert "窗外格 3" in out


def test_terminal_read_retro_keys_excluded_and_disclosed(
    tool, tmp_path, capsys
) -> None:
    cells = [(f"L{i % 3}", f"2027-W{i // 3 + 1:02d}", 0.0) for i in range(30)]
    cells += [("XX", "2026-W40", 0.0)]  # 回溯键（gold 回填，开球先于冻结）
    gbm_cells = [(comp, week, 0.06) for comp, week, _ in cells]
    db = _make_db(
        tmp_path / "fwd.db",
        {"ma13-forward-dc-control": cells, "ma13-forward-gbm-tuned": gbm_cells},
    )
    code, out = _run_cli(tool, [str(db), "--as-of", "2027-01-15"], capsys)
    assert code == 0
    assert "回溯键 1" in out
    assert "XX|2026-W40" in out
    assert "b（GBM 活 DC 不活）=30" in out  # 回溯格不进读面


# --- dry-run：管线通 + 不写账 + 伪面泄漏守卫 ----------------------------------


def test_dry_run_smokes_pipeline_without_writing(
    tool, tmp_path, capsys, monkeypatch
) -> None:
    weeks = _real_tail_keys(tool, "E0", 10)  # 冻结排除集内真实历史尾周
    dc = [("E0", week, 0.0) for week in weeks]
    gbm = [("E0", week, 0.1 if i % 3 else 0.0) for i, week in enumerate(weeks)]
    db = _make_db(
        tmp_path / "arch.db", {"ma12-dc-era-control": dc, "ma12-gbm-tuned": gbm}
    )
    monkeypatch.chdir(tmp_path)
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    code, out = _run_cli(tool, ["--dry-run", str(db)], capsys)
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert code == 0
    assert before == after  # 不写账：目录树零变化（工具只打印）
    assert "[DRY-RUN]" in out
    assert "非前向读数，不落账" in out
    assert "（10/10 校验 PASS）" in out  # 伪面 10 格全部 ∈ 冻结排除集
    assert "mcnemar" in out
    assert CONFIRM in out or NOT_CONFIRM in out  # 终读机具全链路走通
    assert "2026-W47" not in out  # 真前向周不可能出现在历史尾周伪面


def test_dry_run_leak_guard_fails_loud(tool, tmp_path, capsys) -> None:
    # 合成面尾周掺入非排除集键（伪前向泄漏）⇒ fail-loud
    weeks = _real_tail_keys(tool, "E0", 10)
    dc = [("E0", week, 0.0) for week in weeks] + [("XX", "2026-W46", 0.0)]
    gbm = [("E0", week, 0.1) for week in weeks] + [("XX", "2026-W46", 0.0)]
    db = _make_db(
        tmp_path / "arch.db", {"ma12-dc-era-control": dc, "ma12-gbm-tuned": gbm}
    )
    code, out = _run_cli(tool, ["--dry-run", str(db)], capsys)
    assert code == 2
    assert "泄漏" in out
