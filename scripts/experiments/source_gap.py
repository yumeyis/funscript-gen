"""Where does the dev2 F1 gap come from: per source series F1, and each series' share of the stroke points the output
misses in scenes whose direction is right (6 s or longer, flow mode, scene r >= 0.3).

  uv run python scripts/experiments/source_gap.py out/runs/RUN [GROUP]
"""

import collections
import json
import re
import sys
import tomllib

import numpy as np

run = sys.argv[1]
group = sys.argv[2] if len(sys.argv) > 2 else "dev2"
res = json.load(open(f"{run}/results.json"))["configs"]["default"]["clips"]
names = tomllib.load(open("validation.toml", "rb"))["groups"][group]
source = lambda c: re.sub(r"\d+$", "", c)  # noqa: E731
f1s: dict[str, list[float]] = collections.defaultdict(list)
miss: collections.Counter = collections.Counter()
for c in names:
    f1s[source(c)].append(res[c]["f1"])
    for s in res[c]["scenes"]:
        d = (s["end_ms"] - s["start_ms"]) / 1000
        if s["mode"] != "flow" or s["r"] is None or s["r"] < 0.3 or not s["ref_tps"] or d < 6:
            continue
        miss[source(c)] += max(0.0, s["ref_tps"] - s["out_tps"]) * d
total = sum(miss.values()) or 1
print(f"{group} mean F1 {np.mean([res[c]['f1'] for c in names]):.3f} ({len(names)} clips)")
for k, v in sorted(f1s.items(), key=lambda kv: np.mean(kv[1])):
    print(f"{k:5s} clips {len(v)}  F1 {np.mean(v):.3f}  share of missed stroke points {miss[k] / total:.2f}")
