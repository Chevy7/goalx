"""只读：源T odds_change_event 元数据的 1x2 覆盖（按赛事）。"""

import json
from pathlib import Path

m = json.loads(Path("/Users/chevy/goalx-data/silver/srct/odds_change_event/_meta.json").read_text())
cov = m["coverage_by_competition"]
print("competitions:", len(cov))
for k, v in sorted(cov.items(), key=lambda kv: -kv[1]["events"]):
    print(f"{k:14s} trajectories={v['trajectories']:>8} events={v['events']:>10} books={v['books']:>4} pre_kickoff_coverage={v['pre_kickoff_coverage']:.3f}")
print({k: v for k, v in m.items() if k not in ("coverage_by_competition", "seasons")})
