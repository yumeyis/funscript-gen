"""R2 (PLAN 2026-11-16): what does each AI step add on clips the rules were not tuned on?

Paired comparison of the configs of a validation run against a baseline config (and each other), on the clips they
share, with a 95% bootstrap interval over source series (clips of one series are not independent; as `compare-runs`).

usage: uv run python scripts/experiments/ai_ablation.py RUN_A[:config] RUN_B[:config] ... [--base RUN:config]
       e.g. ai_ablation.py out/runs/dev3-ai out/runs/dev3-noai:noai --base out/runs/dev3-noai:noai
Without `:config` every config of the run is used. Held-out clips are refused.
"""

import json
import re
import sys
from pathlib import Path

import numpy as np

METRICS = ("f1", "f1_upright", "r100", "f1_dec")


def load(spec: str) -> dict[str, dict]:
    path, _, only = spec.partition(":")
    data = json.loads((Path(path) / "results.json").read_text(encoding="utf-8"))["configs"]
    return {(only if only else name): cfg["clips"] for name, cfg in data.items() if not only or name == only}


def paired(a: dict, b: dict, metric: str, rng: np.random.Generator) -> tuple[float, float, float, int, int, int]:
    names = [n for n in a if n in b and a[n].get(metric) is not None and b[n].get(metric) is not None]
    d = np.array([a[n][metric] - b[n][metric] for n in names], float)
    series = np.array([re.match(r"[A-Za-z]+", n).group() for n in names])
    uniq = sorted(set(series))
    means = []
    for _ in range(2000):
        pick = rng.choice(len(uniq), len(uniq))
        means.append(np.mean(np.concatenate([d[series == uniq[i]] for i in pick])))
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(d.mean()), float(lo), float(hi), int((d > 0.01).sum()), int((d < -0.01).sum()), len(d)


def main() -> None:
    args = sys.argv[1:]
    base_spec = args[args.index("--base") + 1] if "--base" in args else None
    if "--base" in args:
        i = args.index("--base")
        args = args[:i] + args[i + 2:]
    configs: dict[str, dict] = {}
    for spec in args:
        configs |= load(spec)
    base_name, base = next(iter(load(base_spec).items())) if base_spec else next(iter(configs.items()))
    shared = set.intersection(*[set(c) for c in configs.values()]) & set(base)
    assert not any(n.startswith("HO") for n in shared)
    rng = np.random.default_rng(0)
    print(f"{len(shared)} clips in every config; baseline {base_name}")
    for metric in METRICS:
        print(f"-- {metric}: mean {base_name} {np.mean([base[n][metric] for n in shared if base[n].get(metric) is not None]):.3f}")
        for name, clips in configs.items():
            if name == base_name:
                continue
            m, lo, hi, up, down, n = paired({k: clips[k] for k in shared}, {k: base[k] for k in shared}, metric, rng)
            print(f"   {name:16s} mean {np.mean([clips[k][metric] for k in shared if clips[k].get(metric) is not None]):.3f}  "
                  f"vs {base_name}: {m:+.3f} [{lo:+.3f}, {hi:+.3f}]  better {up} worse {down} of {n}")


if __name__ == "__main__":
    main()
