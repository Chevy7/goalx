import sys, json, argparse
from pathlib import Path
sys.path.insert(0, '/Users/chevy/Desktop/code/goalx/.scratch/worktrees/ece15/docs/plans/edge-correct-20261118/research/e15-reopen-run')
sys.path.insert(0, '/Users/chevy/Desktop/code/goalx/.scratch/worktrees/ece15/apps/backend/src')
import run_e15_reopen as m

args = argparse.Namespace(
    corpus=str(m.CORPUS_DEFAULT), bronze_srct=str(m.BRONZE_SRCT_DEFAULT),
    bronze_jc=str(m.BRONZE_JC_DEFAULT), silver_md=str(m.SILVER_MD_DEFAULT),
    silver_fu=str(m.SILVER_FU_DEFAULT), research=str(m.RESEARCH_DEFAULT), main=str(m.MAIN_DEFAULT))
m._XI = m.load_xi_face(Path(args.bronze_srct))
digests = m.input_digests(args)
rows, _audit = m.assemble_face(args, digests, lambda s: None)
h = [r for r in rows['H'] if r.guard_ok]

both = [r for r in h if r.d_r is not None and r.sf_h.rot1 is not None and r.sf_a.rot1 is not None]
rot1_reg = m._reg(
    [float(r.d_r) for r in both],
    [float(r.sf_h.rot1 - r.sf_a.rot1) for r in both],
    [r.sid for r in both])

by_lg = {}
for lg in ('英超', '英冠'):
    sub = [r for r in h if r.league == lg and r.d_r is not None]
    by_lg[lg] = {'h1_face_d_r': len(sub), 'met_200': len(sub) >= 200,
                 'note': '§2：单切片 H 窗 <200=不达标如实记录不判读（11b 184/130 预示）'}

import numpy as np
frozen = json.loads((Path('/Users/chevy/Desktop/code/goalx/.scratch/worktrees/ece15/docs/plans/edge-correct-20261118/research/e15-reopen-run')/'e15-dev-frozen.json').read_text())
manifest = frozen['m2_manifest']
h2 = [r for r in h if r.purchasable and r.d_r is not None
      and r.sf_h.rot5 is not None and r.sf_a.rot5 is not None
      and r.jc_dec is not None and r.q_med is not None]
arms_med = {}
for a_idx, (name, spec) in enumerate(sorted(manifest.items())):
    thr_name, direction = name.split('|')
    thr = spec['threshold']
    evs, days = [], []
    for r in h2:
        ad = abs(r.sf_h.rot5 - r.sf_a.rot5)
        if ad < thr:
            continue
        if direction == '方向':
            if r.sf_h.rot5 == r.sf_a.rot5:
                continue
            heavy_home = (r.sf_h.rot5 - r.sf_a.rot5) > 0
            cand = (2, 0) if heavy_home else (0, 2)
            o_star = cand[int(np.argmax([r.q_med[i] * r.jc_dec[i] - 1 for i in cand]))]
        else:
            o_star = int(np.argmax([r.q_med[i] * r.jc_dec[i] - 1 for i in range(3)]))
        evs.append(r.q_med[o_star] * r.jc_dec[o_star] - 1)
        days.append(r.kickoff_ms / 86_400_000)
    if evs:
        arms_med[name] = m.block_bootstrap_ci(np.array(evs), np.array(days), m.SEED_BASE + 1000 * a_idx)
out = {
    'rot1_companion': rot1_reg,
    'slices_e0e1': by_lg,
    'h2_q_med_companion': arms_med,
    'note': '注册伴随件补齐（两窗一读清单内实现遗漏）：对已读 H 窗数据的确定性补算——'
            'D_r/sid/价格面与 e15-readings.json 同批（输入 digest 一致），无新数据消费；全部只报不判',
}
print(json.dumps(out, ensure_ascii=False, indent=1))
