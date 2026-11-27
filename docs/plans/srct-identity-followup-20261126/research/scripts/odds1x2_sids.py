"""只读：流式扫源T odds_1x2d bronze，只取每行前缀里的 sid（不解析载荷），落去重集合。

目的：确认已知样本的 sid 在 bronze 里是否出现过（silver 只物化 14 个赛事）。
"""

import gzip
import json
import re
import time
from pathlib import Path

SRC = Path("/Users/chevy/goalx-data/bronze/srct/odds_1x2d.ndjson.gz")
DST = Path("/tmp/goalx-ticket01/out/odds1x2_bronze_sids.txt")
SID_RE = re.compile(r'"sid":\s*"(\d+)"')

t0 = time.time()
sids: set[str] = set()
n = 0
with gzip.open(SRC, mode="rt", encoding="utf-8", errors="replace") as fh:
    for line in fh:
        n += 1
        m = SID_RE.search(line, 0, 200)
        if m:
            sids.add(m.group(1))
print(json.dumps({"lines": n, "distinct_sids": len(sids), "seconds": round(time.time() - t0, 1)}))
DST.write_text("\n".join(sorted(sids)) + "\n")
print("wrote", DST)
