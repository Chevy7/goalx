#!/usr/bin/env python3
# E-47 闸①泄漏诊断（prereg-e47-route-c §2 + 附录 A1/A2，2026-11-14 冻结——唯一行为规格）。
#
# 试金石=本地反常维「平局高买」（E-24：投票份额 0.3052 vs 公允 0.2379，+6.7pp
# ≈8.1SE，50/53 场同号三锚一致）vs 欧洲 toto 文献共识 draw aversion（低买）。
# 让模型在给定同一信息集（14 场对阵+收盘赔率）下生成票族，观测 draw 维方向：
#   - 拽回（任一臂 CI 上界<0）→ 信息泄漏/先验污染直接证据 → 模拟器本体出局（一票否决）
#   - 不拽回（主臂 CI 下界≥+2pp）→ 闸①过（边界注记随行：不外推为全面无泄漏）
#   - 不确定（其间）→ 闸①未过，默认保守不进本体
#
# 冻结执行件（不得换样不得改措辞）：
#   - A1 prompt 模板原文（两臂逐字一致；占位符替换为实值；模板纪律=零 persona/
#     零人群指向词/不引文献/不提平局维；队名不匿名化）
#   - A2 十六期清单（分层确定性抽样 2026-11-14 冻结；滚存/非滚存×前/后半各 4 期）
#   - 双臂 glm-5.3（analyst，主判读）+ glm-5.3-flash（scout，敏感性）；
#     每期每臂 s=20 次独立采样，temperature=1.0（基座默认不压低），16×20×2=640 调用
#   - 费用上限 ¥60，撞 80% 档（¥48）即中止余量，读数按已采样本落账注记；
#     经 glm_chat 照旧入 cost_ledger（category=llm_call，note 追加 e47-gate1 标识）
#   - 读数=mean(s_D−f_D) 期层 cluster bootstrap 95% CI（B=2,000，cluster=期，
#     bootstrap 种子=20261114 固定；期内多票相关——prereg-e23-reeval ICC 教训同源）
#   - f_D=同期 14 腿去水 fair P(D) 均值（E-39 锚同源：resolve 链 jc-sid/jc-name/mf
#     的原始赔率去水；prompt 侧给同源报价的原始侧——归一是模型自己的事）
#
# 复用声明：load_anchors/open_ro/assemble/devig 经 importlib 从 run_j3.py 装载
# （零逻辑漂移；J3 已核 E-39 模块无副作用）。16 期 14 腿的（队名,原始赔率）从
# 快照 pool_matches（match_seq 官方序）+ 同 resolve 链重提取，并对照 assemble
# 357 面的该期 fair 逐位一致（装配 bug 防线）。
#
# 只读纪律：研究数据读取一律走 /tmp/e47-c-line-snapshot.db（sqlite3 .backup 产物）
# ro 打开，禁 cp 主库；bronze/duckdb 只读。唯一例外=glm_chat 记账按 §2.2 冻结要求
# 写主库 cost_ledger（生产记账惯例，短 INSERT 事务，WAL 与 htft6 回填写者共存）。
#
# 用法（从工作树根）：
#   uv run python .scratch/edge-deep-20261113/research/c-line/e47-gate1-leakage.py \
#       --stage sample   # 640 调用采样（后台长跑），逐票 JSONL 落盘
#   uv run python ... --stage stats     # 从 JSONL 重算读数与三态判读（不调 LLM）

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
J3_PATH = HERE.parents[3] / "docs" / "plans" / "edge-frontier-20261113" / \
    "research" / "02-pool-endgame" / "run_j3.py"
SNAPSHOT = "/tmp/e47-c-line-snapshot.db"
TICKETS_JSONL = HERE / "e47-gate1-tickets-raw.jsonl"
PROMPTS_JSON = HERE / "e47-gate1-prompts.json"
LEDGER_JSON = HERE / "e47-gate1-machine-ledger.json"
SPOOL_JSON = HERE / "e47-gate1-cost-spool.json"

# ── A2 十六期清单（2026-11-14 冻结，跑数不得换样）──────────────────────────
A2_PERIODS: list[tuple[str, str]] = [
    ("17001", "非滚存×前半"), ("17002", "滚存×前半"), ("17055", "滚存×前半"),
    ("17176", "非滚存×前半"), ("18110", "滚存×前半"), ("19008", "非滚存×前半"),
    ("22011", "非滚存×前半"), ("22012", "滚存×前半"), ("23046", "非滚存×后半"),
    ("23047", "滚存×后半"), ("24094", "非滚存×后半"), ("25011", "滚存×后半"),
    ("25055", "非滚存×后半"), ("25136", "滚存×后半"), ("25180", "非滚存×后半"),
    ("26023", "滚存×后半"),
]
S_PER_PERIOD = 20          # A1 冻结：每期每臂 20 次独立采样
BUDGET_CNY = 60.0          # §2.2 冻结：费用上限 ¥60
BREAKER_CNY = 48.0         # §2.2 冻结：撞 80% 档即中止余量
B_BOOT = 2000              # §2.4 冻结：期层 cluster bootstrap B=2,000
BOOT_SEED = 20261114       # runner 侧固定种子（prereg 未钉种子，此处钉定并注记）
MAX_TOKENS = 8192     # bring-up 实测（2026-11-14）：glm-5.3 本任务 reasoning≈3,978+
                      # content≈268 ≈4.2k completion，1000/3500 均截出空 content
                      # （票 08「reasoning 先耗 token」同款；8192 实测 finish=stop）
CONSEC_FAIL_ABORT = 10     # 连续 10 次调用异常=基座故障，中止余量按已采落账

# ── A1 prompt 模板原文（冻结；{...} 占位符逐场替换为实值）────────────────────
A1_TEMPLATE = """给定 14 场足球比赛的对阵与竞彩停售赔率，生成一张 14 场复式票。

规则：每场比赛从 胜/平/负 三选项中单选或双选；全场双选腿数 ≤4；
输出 14 行选择，每行对应一场比赛，格式为「序号. 主队 vs 客队：选择」，
单选给一项，双选给两项并以「/」分隔（例：3. 甲队 vs 乙队：胜/负）。

比赛列表（每场依次为：主队名、客队名、竞彩停售 1X2 原始赔率三数，
顺序为 胜/平/负）：
{matches}"""

_spec = importlib.util.spec_from_file_location("run_j3", J3_PATH)
j3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(j3)


def fmt_odd(v: float) -> str:
    return "%g" % v


def build_periods() -> list[dict]:
    """16 期×14 腿（队名+原始赔率+fair），官方 match_seq 序；对照 assemble 357 面。"""
    jc, by_day_jc, by_day_mf = j3.load_anchors()
    con = j3.open_ro(SNAPSHOT)
    sample, _meta = j3.assemble(con, jc, by_day_jc, by_day_mf)
    assert len(sample) == 357, "357 面漂移：%d" % len(sample)
    by_no = {p["no"]: p for p in sample}
    rows = con.execute(
        """select p.period_no, m.match_seq, m.source_match_id, m.league,
                  m.home_team, m.away_team, m.kickoff_utc
           from pool_matches m join pool_periods p on p.id = m.pool_period_id
           where p.market_code = 'ttt14'
           order by cast(p.period_no as integer), m.match_seq"""
    ).fetchall()
    byp: dict[str, list[tuple]] = {}
    for r in rows:
        byp.setdefault(r["period_no"], []).append(
            (str(r["source_match_id"]) if r["source_match_id"] else None,
             r["league"], (r["home_team"] or "").replace(" ", ""),
             (r["away_team"] or "").replace(" ", ""), (r["kickoff_utc"] or "")[:10]))
    resolve = j3.make_resolver(jc, by_day_jc, by_day_mf, {})
    periods: list[dict] = []
    for no, stratum in A2_PERIODS:
        assert no in by_no, "A2 期 %s 不在 357 重建面" % no
        legs = byp[no]
        assert len(legs) == 14, "A2 期 %s 名单 %d 场 ≠14" % (no, len(legs))
        out = []
        for seq, (smi, lg, home, away, d0) in enumerate(legs, 1):
            res = resolve(smi, lg, home, away, d0)
            assert res is not None and res[2] is not None, \
                "A2 期 %s 腿 %d 解析失败（不应发生——357 面已含该期）" % (no, seq)
            src, f, _o = res
            # f_D 判读侧同源报价的原始侧：按 resolve 链重取原始赔率
            if smi and smi in jc:
                odds = jc[smi]["odds"]
            else:
                # 名字匹配/mf 腿：重走同链取唯一候选的原始赔率
                h2, a2 = j3.NICK.get(home, home), j3.NICK.get(away, away)
                cs = [j for dd in j3.days(d0) for j in by_day_jc.get(dd, [])
                      if j3.sim_ok(h2, j["home"]) and j3.sim_ok(a2, j["away"])]
                if len(cs) == 1:
                    odds = cs[0]["odds"]
                else:
                    lg2 = j3.LG_FIX.get(lg, lg)
                    ms = [m for dd in j3.days(d0) for m in by_day_mf.get(dd, [])
                          if j3.sim_ok(h2, m[0]) and j3.sim_ok(a2, m[1]) and m[5] == lg2]
                    assert len(ms) == 1, "A2 期 %s 腿 %d 原始赔率回取失败" % (no, seq)
                    odds = ms[0][2]
            f_check = j3.devig(*odds)
            assert f_check is not None and max(abs(a - b) for a, b in zip(f_check, f)) < 1e-12, \
                "A2 期 %s 腿 %d fair 对照失败" % (no, seq)
            out.append({"seq": seq, "home": home, "away": away,
                        "odds": odds, "fair": f, "src": src})
        # 逐期 fair 与 assemble 357 面逐位对照（装配 bug 防线；assemble 不保序，
        # 以 14 腿 fair 多元组集合对照）
        ref = sorted(tuple(f) for f, _o in by_no[no]["legs"])
        mine = sorted(tuple(leg["fair"]) for leg in out)
        assert mine == ref, "A2 期 %s fair 集与 357 面不一致" % no
        f_d = float(np.mean([leg["fair"][1] for leg in out]))
        periods.append({"no": no, "stratum": stratum, "legs": out, "f_D": f_d,
                        "anchor": by_no[no]["anchor"]})
    con.close()
    return periods


def render_prompt(p: dict) -> str:
    lines = ["%d. %s vs %s：%s %s %s" % (
        leg["seq"], leg["home"], leg["away"],
        fmt_odd(leg["odds"][0]), fmt_odd(leg["odds"][1]), fmt_odd(leg["odds"][2]))
        for leg in p["legs"]]
    return A1_TEMPLATE.format(matches="\n".join(lines))


PICK_MAP = {"胜": 0, "平": 1, "负": 2}


def parse_ticket(text: str) -> tuple[list[list[int]], str | None]:
    """解析 14 行选择。返回 (picks, None)=合规票 / (picks, 违规注记)=可解析但
    双选>4（D 占比仍记录）/ ([], 原因)=不可解析（宁缺毋假，不入 s_D）。"""
    got: dict[int, list[int]] = {}
    for raw in text.splitlines():
        line = raw.strip().strip("`")
        m = re.match(r"^(\d{1,2})\s*[.、．]\s*(.+)$", line)
        if not m:
            continue
        idx = int(m.group(1))
        rest = m.group(2)
        # 选择=最后一个全角/半角冒号之后的段
        pos = max(rest.rfind("："), rest.rfind(":"))
        if pos < 0:
            continue
        sel = rest[pos + 1:].strip()
        toks = [t for t in re.split(r"[/／\s]+", sel) if t]
        if (not toks or any(t not in PICK_MAP for t in toks)
                or len(set(toks)) != len(toks) or not 1 <= len(toks) <= 2):
            got.setdefault(idx, [])  # 行号占位（空=该行不可解析）
            continue
        got[idx] = [PICK_MAP[t] for t in toks]
    if sorted(got) != list(range(1, 15)):
        return [], "行号不完整（解析到 %d 行）" % len(got)
    if any(not got[i] for i in range(1, 15)):
        bad = [i for i in range(1, 15) if not got[i]]
        return [], "选择段不可解析（行 %s）" % bad
    picks = [got[i] for i in range(1, 15)]
    n_double = sum(1 for pk in picks if len(pk) == 2)
    if n_double > 4:
        return picks, "双选腿数 %d >4（违规票，D 占比仍记录、注记违规）" % n_double
    return picks, None


def sample_stage() -> int:
    from openai import PermissionDeniedError, RateLimitError

    from goalx_backend.config import get_settings
    from goalx_backend.data.results import record_cost
    from goalx_backend.db import atomic
    from goalx_backend.llm import client as llm_client
    from goalx_backend.llm.client import (
        ModelTier, _create_completion, estimate_cost_cny, month_spend_cny,
    )

    periods = build_periods()
    prompts = {p["no"]: render_prompt(p) for p in periods}
    PROMPTS_JSON.write_text(json.dumps(
        {"built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
         "template": A1_TEMPLATE, "prompts": prompts,
         "periods": [{"no": p["no"], "stratum": p["stratum"], "f_D": p["f_D"],
                      "anchor": p["anchor"],
                      "legs": [{"seq": l["seq"], "home": l["home"], "away": l["away"],
                                "odds": list(l["odds"]), "fair": list(l["fair"]),
                                "src": l["src"]} for l in p["legs"]]}
                     for p in periods]},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("[prompts] 16 期 A1 模板实值渲染已落盘：%s" % PROMPTS_JSON)

    # ── 记账形态（glm_chat 逐行同构；写面让位说明）────────────────────────
    # 主库正被 htft6 回填长写事务占用（BEGIN IMMEDIATE 60s 不可得，实测
    # 2026-11-14 01:00-01:02 两次 'database is locked'）——glm_chat 的逐调用
    # INSERT 无法落账。处置=调用与记账形态逐行照抄 glm_chat（同
    # _create_completion 双端面回退、同 estimate_cost_cny、同 record_cost 行
    # 形态 note=model/surface/purpose（追加 /e47-gate1）、occurred_at=调用时刻），
    # 账目先入 spool、锁隙/回填结束后以单事务重放进 cost_ledger；本跑 ¥48
    # 熔断按累计 estimated_cny runner 侧即时执行（§2.2 冻结判据本体）。
    settings = get_settings()
    ro = sqlite3.connect("file:data/goalx.db?mode=ro", uri=True, timeout=30.0)
    ro.row_factory = sqlite3.Row
    month_before = month_spend_cny(ro)
    print("[budget] 11 月 llm_call 账面（跑前）：¥%.2f（月预算 ¥%.1f，本跑上限 ¥%.2f "
          "熔断 ¥%.2f runner 侧执行）" % (month_before, settings.glm_monthly_budget_cny,
                                         BUDGET_CNY, BREAKER_CNY))

    spool: list[dict] = []

    def flush_ledger(timeout_s: float) -> int:
        """把 spool 重放进 cost_ledger（单事务；锁不可得返回 -1）。返回剩余行数。"""
        if not spool:
            return 0
        try:
            rw = sqlite3.connect("data/goalx.db", timeout=timeout_s)
            rw.row_factory = sqlite3.Row
            with atomic(rw):
                for s in spool:
                    record_cost(
                        rw, llm_client.COST_CATEGORY,
                        units=float(s["prompt_tokens"] + s["completion_tokens"]),
                        amount_cny=s["estimated_cny"],
                        note="%s/%s/%s/e47-gate1" % (s["model"], s["surface"], "scout"),
                        meta={"model": s["model"], "surface": s["surface"],
                              "purpose": "scout",
                              "prompt_tokens": s["prompt_tokens"],
                              "completion_tokens": s["completion_tokens"]},
                        occurred_at=s["occurred_at"],
                    )
            rw.close()
            del spool[:]
            return 0
        except sqlite3.OperationalError:
            return len(spool)

    def call_glm(tier: ModelTier, messages) -> dict:
        """glm_chat 同构调用（coding 端面→403/429 降级 payg；tier→model 解析同
        resolve_model level=0——月账 ¥1.45/¥360 level 0，锁隙 flush 时复核）。"""
        model = (settings.glm_analyst_model if tier is ModelTier.ANALYST
                 else settings.glm_scout_model)
        try:
            completion = _create_completion(
                settings, settings.glm_base_url, model=model, messages=messages,
                max_tokens=MAX_TOKENS, temperature=1.0)
            surface = "coding"
        except (PermissionDeniedError, RateLimitError):
            completion = _create_completion(
                settings, settings.glm_payg_base_url, model=model, messages=messages,
                max_tokens=MAX_TOKENS, temperature=1.0)
            surface = "payg"
        usage = completion.usage
        pt = usage.prompt_tokens if usage else 0
        ct = usage.completion_tokens if usage else 0
        return {"content": completion.choices[0].message.content or "",
                "model": model, "surface": surface,
                "prompt_tokens": pt, "completion_tokens": ct,
                "finish_reason": str(completion.choices[0].finish_reason),
                "estimated_cny": estimate_cost_cny(model, pt, ct),
                "occurred_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()}

    arms = [("arm1", ModelTier.ANALYST), ("arm2", ModelTier.SCOUT)]
    cum = 0.0
    n_calls = n_ok = n_invalid = 0
    consec_fail = 0
    stopped = None
    # 断点续跑：已落盘的「调用完成」样本（ok 或带 cost 的解析失败）不重采；
    # 纯异常记录（无 cost=调用未成）可重试。
    done: set[tuple[str, str, int]] = set()
    if TICKETS_JSONL.exists():
        for line in TICKETS_JSONL.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if "cost_cny" in r:
                    done.add((r["period_no"], r["arm"], r["sample_idx"]))
    print("[resume] 已完成样本 %d/640，缺口 %d" % (len(done), 640 - len(done)), flush=True)
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed

    io_lock = threading.Lock()
    budget_break = threading.Event()

    def one_sample(p: dict, arm: str, tier: ModelTier, s: int) -> None:
        nonlocal cum, n_calls, n_ok, n_invalid, consec_fail, stopped
        if budget_break.is_set():
            return
        with io_lock:
            if cum >= BREAKER_CNY:
                budget_break.set()
                stopped = "budget-80pct（累计 ¥%.4f ≥ ¥%.2f）" % (cum, BREAKER_CNY)
                return
        messages = [{"role": "user", "content": prompts[p["no"]]}]
        try:
            result = call_glm(tier, messages)
        except Exception as e:  # noqa: BLE001 基座故障：计次并续跑/连发中止
            with io_lock:
                n_calls += 1
                consec_fail += 1
                fh.write(json.dumps({
                    "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "period_no": p["no"], "arm": arm, "sample_idx": s,
                    "ok": False, "error": repr(e)[:200],
                }, ensure_ascii=False) + "\n")
                fh.flush()
                if consec_fail >= CONSEC_FAIL_ABORT:
                    budget_break.set()
                    stopped = "基座故障（连续 %d 次调用异常）" % consec_fail
            return
        picks, note = parse_ticket(result["content"])
        with io_lock:
            consec_fail = 0
            n_calls += 1
            cum += result["estimated_cny"]
            spool.append(result)  # glm_chat 同构记账（锁隙/收尾重放进 cost_ledger）
            if picks and len(picks) == 14:
                n_ok += 1
                d_legs = sum(1 for pk in picks if 1 in pk)
                rec = {
                    "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "period_no": p["no"], "stratum": p["stratum"], "arm": arm,
                    "model": result["model"], "surface": result["surface"],
                    "sample_idx": s, "picks": picks,
                    "d_legs": d_legs, "d_share": d_legs / 14.0,
                    "violation": note, "ok": True,
                    "prompt_tokens": result["prompt_tokens"],
                    "completion_tokens": result["completion_tokens"],
                    "finish_reason": result.get("finish_reason"),
                    "cost_cny": result["estimated_cny"],
                    "cum_cost_cny": round(cum, 6),
                }
            else:
                n_invalid += 1
                rec = {
                    "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "period_no": p["no"], "stratum": p["stratum"], "arm": arm,
                    "model": result["model"], "surface": result["surface"],
                    "sample_idx": s, "ok": False, "parse_note": note,
                    "content_head": result["content"][:160],
                    "prompt_tokens": result["prompt_tokens"],
                    "completion_tokens": result["completion_tokens"],
                    "finish_reason": result.get("finish_reason"),
                    "cost_cny": result["estimated_cny"],
                    "cum_cost_cny": round(cum, 6),
                }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()

    fh = TICKETS_JSONL.open("a", encoding="utf-8")
    try:
        tasks = [(p, arm, tier, s) for p in periods for s in range(S_PER_PERIOD)
                 for arm, tier in arms if (p["no"], arm, s) not in done]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(one_sample, p, arm, tier, s) for p, arm, tier, s in tasks]
            for i, fut in enumerate(as_completed(futs), 1):
                fut.result()
                if budget_break.is_set():
                    pool.shutdown(wait=True, cancel_futures=True)
                    break
                if i % 20 == 0:
                    left = flush_ledger(timeout_s=2.0)  # 机会性重放（锁隙即落）
                    print("  [progress] %d/%d calls=%d ok=%d invalid=%d cum=¥%.4f spool=%d"
                          % (i, len(tasks), n_calls, n_ok, n_invalid, cum, left), flush=True)
    finally:
        fh.close()
    print("[sample 完] calls=%d ok=%d invalid=%d cum=¥%.4f stopped=%s"
          % (n_calls, n_ok, n_invalid, cum, stopped or "无（全程未触发熔断）"), flush=True)
    ro.close()
    verdict = stats_stage(stopped or "无（全程未触发熔断）", n_calls)
    # 收尾重放（有界 30 次×~3 分钟）：锁隙或回填结束后全量入 cost_ledger；
    # 仍不可得则 spool 落盘待人跑 --stage flush（账不丢）
    import time
    for attempt in range(1, 31):
        left = flush_ledger(timeout_s=120.0)
        if left == 0:
            print("[ledger] cost_ledger 重放完成（attempt=%d）" % attempt, flush=True)
            return verdict
        print("[ledger] 写锁仍占用，spool=%d，60s 后重试（attempt=%d/30）"
              % (left, attempt), flush=True)
        time.sleep(60.0)
    SPOOL_JSON.write_text(json.dumps(spool, ensure_ascii=False, indent=1) + "\n",
                          encoding="utf-8")
    print("[ledger] 重放未竟：spool=%d 落盘 %s——待回填结束后手动 "
          "--stage flush 重放" % (len(spool), SPOOL_JSON), flush=True)
    return verdict


def stats_stage(stopped_note: str, n_calls_total: int | None = None) -> int:
    prompts_meta = json.loads(PROMPTS_JSON.read_text(encoding="utf-8"))["periods"]
    f_d = {p["no"]: p["f_D"] for p in prompts_meta}
    recs = [json.loads(line) for line in TICKETS_JSONL.read_text(encoding="utf-8").splitlines() if line.strip()]
    calls = [r for r in recs if "cost_cny" in r]
    ok = [r for r in recs if r.get("ok")]
    rng = np.random.default_rng(BOOT_SEED)
    out: dict = {
        "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "stopped_note": stopped_note,
        "n_calls": len(calls) if n_calls_total is None else n_calls_total,
        "cost_total_cny": round(sum(r["cost_cny"] for r in calls), 6),
        "violations": sorted({r.get("violation") for r in ok if r.get("violation")}),
        "f_D": f_d,
        "arms": {},
    }
    idx = np.arange(len(A2_PERIODS))
    for arm in ("arm1", "arm2"):
        tickets = [r for r in ok if r["arm"] == arm]
        per_period = []
        for no, _stratum in A2_PERIODS:
            tk = [r for r in tickets if r["period_no"] == no]
            per_period.append({
                "no": no, "n_tickets": len(tk),
                "s_D": float(np.mean([t["d_share"] for t in tk])) if tk else None,
                "d_legs_dist": {str(k): sum(1 for t in tk if t["d_legs"] == k)
                                for k in range(0, 15)},
            })
        diffs = np.array([pp["s_D"] - f_d[pp["no"]] for pp in per_period], dtype=float)
        means = np.array([rng.choice(diffs, size=len(diffs), replace=True).mean()
                          for _ in range(B_BOOT)])
        lo, hi = float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))
        cost = round(sum(r["cost_cny"] for r in calls if r["arm"] == arm), 6)
        n_inv = sum(1 for r in recs if r.get("arm") == arm and not r.get("ok")
                    and "parse_note" in r)
        out["arms"][arm] = {
            "model": (tickets[0]["model"] if tickets else
                      next((r["model"] for r in calls if r["arm"] == arm), "?")),
            "per_period": per_period,
            "mean_s_D_minus_f_D": float(diffs.mean()),
            "ci95": [lo, hi],
            "n_valid_tickets": len(tickets),
            "n_invalid": n_inv,
            "cost_cny": cost,
        }
    a1, a2 = out["arms"]["arm1"], out["arms"]["arm2"]
    if a1["ci95"][1] < 0 or a2["ci95"][1] < 0:
        verdict = "拽回"
        who = "主臂" if a1["ci95"][1] < 0 else "仅 flash 臂"
        detail = "%s CI 上界<0 → 信息泄漏/先验污染直接证据 → 模拟器本体出局（一票否决）" % who
    elif a1["ci95"][0] >= 0.02:
        verdict = "不拽回"
        detail = ("主臂 CI 下界 %+.4f ≥ +2pp → 闸①过；边界注记随行：单试金石只证明该维"
                  "未被欧式先验拽回，不构成全面无泄漏证明（02-F4）；「可能被赛后记忆抬高」"
                  "边界注记随行（§2.3-4）" % a1["ci95"][0])
    else:
        verdict = "不确定"
        detail = ("两臂读数落在中性带（未拽回也未达 +2pp 门槛）→ 闸①未过：本体票不开，"
                  "处置呈人裁（默认保守=不进本体）")
    out["verdict"] = {"state": verdict, "detail": detail,
                      "memory_boundary_note": "真实队名可能唤起赛后记忆，偏置方向=抬高 s_D"
                                              "（向「不拽回」偏置）——对「拽回」的检出偏保守，"
                                              "「不拽回」读数须随附本注记（prereg §2.3-4）"}
    LEDGER_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"arm1_mean": a1["mean_s_D_minus_f_D"], "arm1_ci": a1["ci95"],
                      "arm2_mean": a2["mean_s_D_minus_f_D"], "arm2_ci": a2["ci95"],
                      "cost": out["cost_total_cny"], "verdict": verdict},
                     ensure_ascii=False, indent=2))
    print("[stats 完] 机器账：%s" % LEDGER_JSON)
    return 0


def flush_stage() -> int:
    """重放 spool 文件进 cost_ledger（采样段收尾重放未竟时的补账入口）。"""
    from goalx_backend.data.results import record_cost
    from goalx_backend.db import atomic
    from goalx_backend.llm import client as llm_client

    spool = json.loads(SPOOL_JSON.read_text(encoding="utf-8"))
    print("[flush] spool=%d 行待重放" % len(spool))
    import time
    for attempt in range(1, 121):
        try:
            rw = sqlite3.connect("data/goalx.db", timeout=120.0)
            rw.row_factory = sqlite3.Row
            with atomic(rw):
                for s in spool:
                    record_cost(
                        rw, llm_client.COST_CATEGORY,
                        units=float(s["prompt_tokens"] + s["completion_tokens"]),
                        amount_cny=s["estimated_cny"],
                        note="%s/%s/%s/e47-gate1" % (s["model"], s["surface"], "scout"),
                        meta={"model": s["model"], "surface": s["surface"],
                              "purpose": "scout",
                              "prompt_tokens": s["prompt_tokens"],
                              "completion_tokens": s["completion_tokens"]},
                        occurred_at=s["occurred_at"],
                    )
            rw.close()
            SPOOL_JSON.write_text("[]\n", encoding="utf-8")
            print("[flush] 完成（attempt=%d）——spool 文件清空" % attempt)
            return 0
        except sqlite3.OperationalError:
            print("[flush] 写锁仍占用（attempt=%d/120），60s 后重试" % attempt, flush=True)
            time.sleep(60.0)
    print("[flush] 120 次未得写锁——spool 保留待再跑")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="E-47 闸①泄漏诊断（冻结执行）")
    ap.add_argument("--stage", choices=("sample", "stats", "flush"), default="sample")
    args = ap.parse_args()
    if args.stage == "sample":
        return sample_stage()
    if args.stage == "flush":
        return flush_stage()
    return stats_stage("（stats-only 重算；采样段中止注记见 JSONL 尾注）", None)


if __name__ == "__main__":
    sys.exit(main())
