"""Twist (R0) research (PLAN 2026-11-17): when and how do hand-made multi-axis scripts twist, and can a rule on the
stroke make that?

Only three dev clips hold a twist axis (D11, D12, BO01; M04 has one too but is held out). `look` prints, per clip, the
bursts in which the twist moves (|R0 - 50| > 3 with gaps under 1.5 s), their twist and stroke periods and the
stroke's range inside the burst, and per half-stroke of the hand-made stroke (turning point to turning point) how
the strokes with twist differ from those without (size, middle, lowest position, length). `sweep` scores the rule
of axes.twist (twist on runs of shallow strokes) with several thresholds, applied to the hand-made stroke ("gt": what
the rule can do when the stroke is right) and to a run's own output ("own"), against the hand-made twist: the
correlation within +-100 ms, the mean absolute error (the bar is "rest", a constant 50) and the overlap of the times
in which the twist is off the middle (recall / precision of |R0 - 50| > 10). "rel" thresholds are a share of the clip's median half-stroke size.

usage: uv run python scripts/experiments/twist_rule.py look CLIP [CLIP ...]
       uv run python scripts/experiments/twist_rule.py sweep RUN:CLIP [RUN:CLIP ...]
       uv run python scripts/experiments/twist_rule.py handmade CLIP [CLIP ...]
RUN is the config directory of a validation run (out/runs/NAME/default). Never give look/sweep the held-out groups.
`handmade` scores only the chosen rule (axes defaults: shallow 30, a run of 4, swing 25) on the hand-made stroke: it
reads only the scripts, so it is the one command that may be given a held-out clip, once, to confirm the choice.
"""

import json
import sys
from pathlib import Path

import numpy as np

STEP = 10.0  # ms


def _ref(name: str):
    from funscript_gen.multiaxis import load_merged
    from funscript_gen.validate import clips, load_manifest

    return load_merged(clips(load_manifest(), name)[0].reference)


def _track(acts, grid):
    t = np.array([a["at"] if isinstance(a, dict) else a.at for a in acts], float)
    p = np.array([a["pos"] if isinstance(a, dict) else a.pos for a in acts], float)
    return np.interp(grid, t, p)


def _turns(acts) -> np.ndarray:
    """(t, pos) of the turning points (plateaus collapsed to their first point, ends kept)."""
    pts = []
    for a in acts:
        if not pts or a["pos"] != pts[-1][1]:
            pts.append((a["at"], a["pos"]))
    keep = [pts[0]] + [pts[i] for i in range(1, len(pts) - 1)
                       if (pts[i][1] - pts[i - 1][1]) * (pts[i + 1][1] - pts[i][1]) < 0] + [pts[-1]]
    return np.array(keep, float)


def look(names: list[str]) -> None:
    rows = []
    for name in names:
        gt = _ref(name)
        r0 = gt.axes["R0"]
        t = np.array([a["at"] for a in r0], float)
        p = np.array([a["pos"] for a in r0], float)
        lt = np.array([a["at"] for a in gt.actions], float)
        lp = np.array([a["pos"] for a in gt.actions], float)
        bursts, cur = [], None
        for ti, pi in zip(t, p):
            if abs(pi - 50) > 3:
                if cur and ti - cur[1] <= 1500:
                    cur[1] = ti
                else:
                    if cur:
                        bursts.append(cur)
                    cur = [ti, ti]
        if cur:
            bursts.append(cur)
        print(f"== {name}: {lt[-1] / 1000:.0f} s")
        for s, e in bursts:
            if e - s < 500:
                continue
            m, ml = (t >= s) & (t <= e), (lt >= s) & (lt <= e)
            pk = [x for x, (a, b, c) in zip(t[m][1:-1], zip(p[m], p[m][1:], p[m][2:])) if a <= b > c and b > 55]
            lpk = [x for x, (a, b, c) in zip(lt[ml][1:-1], zip(lp[ml], lp[ml][1:], lp[ml][2:])) if a <= b > c]
            print(f"  {s / 1000:7.2f}-{e / 1000:7.2f} s  twist {p[m].min():.0f}-{p[m].max():.0f} period "
                  f"{np.median(np.diff(pk)) if len(pk) > 2 else np.nan:5.0f} ms | stroke {lp[ml].min():.0f}-"
                  f"{lp[ml].max():.0f} period {np.median(np.diff(lpk)) if len(lpk) > 2 else np.nan:5.0f} ms")
        tp = _turns(gt.actions)
        for (t0, p0), (t1, p1) in zip(tp, tp[1:]):
            if t1 - t0 > 2000:
                continue
            g = np.arange(t0, t1, STEP)
            on = len(g) and np.max(np.abs(np.interp(g, t, p) - 50)) > 10
            rows.append((name, bool(on), abs(p1 - p0), (p0 + p1) / 2, min(p0, p1), t1 - t0))
    for name in names:
        for label, on in (("twist", True), ("none", False)):
            a = np.array([r[2:] for r in rows if r[0] == name and r[1] == on])
            if len(a):
                q = lambda k: "/".join(f"{v:.0f}" for v in np.percentile(a[:, k], [10, 50, 90]))  # noqa: E731
                print(f"{name} {label:5s} {len(a):4d} half-strokes  size {q(0)}  middle {q(1)}  lowest {q(2)}  "
                      f"ms {q(3)}  (p10/50/90)")


def _score(g: np.ndarray, x: np.ndarray) -> tuple[float, float, float, float]:
    lags = int(100 / STEP)
    n = len(g)

    def corr(a, b):
        a, b = a - a.mean(), b - b.mean()
        s = np.sqrt((a * a).sum() * (b * b).sum())
        return float((a * b).sum() / s) if s > 0 else 0.0

    r = max((corr(g[max(0, -k): n - max(0, k)], x[max(0, k): n - max(0, -k)]) for k in range(-lags, lags + 1)),
            key=abs)
    on_g, on_x = np.abs(g - 50) > 10, np.abs(x - 50) > 10
    both = (on_g & on_x).sum()
    return r, float(np.abs(g - x).mean()), both / max(on_g.sum(), 1), both / max(on_x.sum(), 1)


def _median_size(stroke) -> float:
    """Median size of the clip's half-strokes (at most axes.MAX_HALF_MS long)."""
    from funscript_gen import axes

    n = [a.pos for a in stroke]
    turns = axes._turning_points(n)
    sizes = [abs(n[j] - n[i]) for i, j in zip(turns, turns[1:]) if stroke[j].at - stroke[i].at <= axes.MAX_HALF_MS]
    return float(np.median(sizes)) if sizes else 100.0


def sweep(tasks: list[str]) -> None:
    from funscript_gen import axes
    from funscript_gen.export.funscript import Action

    cands = [("rest", None)] + [(f"s{s:g}/r{r}", (s, r)) for s in (20, 30, 40, 100) for r in (4, 8)] \
        + [(f"rel{f:g}/r{r}", (-f, r)) for f in (0.5, 0.7) for r in (4, 8)]
    agg: dict[tuple[str, str], list] = {}
    for task in tasks:
        run, name = task.rsplit(":", 1)
        gt = _ref(name)
        own = json.load(open(Path(run) / f"{name}.funscript"))["actions"]
        end = max(a["at"] for a in gt.actions)
        grid = np.arange(0, end, STEP)
        ref = _track(gt.axes["R0"], grid)
        for src, acts in (("gt", gt.actions), ("own", own)):
            stroke = [Action(int(a["at"]), int(a["pos"])) for a in acts]
            for label, c in cands:
                if c is None:
                    x = np.full_like(grid, 50.0)
                else:
                    shallow = c[0] if c[0] > 0 else -c[0] * _median_size(stroke)
                    x = _track(axes.twist(stroke, 25, shallow, c[1], 0, 100), grid)
                r, mae, rec, prec = _score(ref, x)
                agg.setdefault((src, label), []).append((r, mae, rec, prec))
                print(f"{name} {src:3s} {label:14s} r {r:+.3f}  mae {mae:5.2f}  recall {rec:.2f}  precision {prec:.2f}")
    print("== mean over clips")
    for (src, label), v in agg.items():
        v = np.array(v)
        print(f"  {src:3s} {label:14s} r {v[:, 0].mean():+.3f}  mae {v[:, 1].mean():5.2f}  recall {v[:, 2].mean():.2f}"
              f"  precision {v[:, 3].mean():.2f}")


def handmade(names: list[str]) -> None:
    from funscript_gen import axes
    from funscript_gen.export.funscript import Action

    for name in names:
        gt = _ref(name)
        grid = np.arange(0, max(a["at"] for a in gt.actions), STEP)
        ref = _track(gt.axes["R0"], grid)
        stroke = [Action(int(a["at"]), int(a["pos"])) for a in gt.actions]
        rule = _track(axes.twist(stroke, 25, 30, axes.TWIST_MIN_RUN, 0, 100), grid)
        for label, x in (("rest", np.full_like(grid, 50.0)), ("s30/r4", rule)):
            r, mae, rec, prec = _score(ref, x)
            print(f"{name} gt {label:7s} r {r:+.3f}  mae {mae:5.2f}  recall {rec:.2f}  precision {prec:.2f}  "
                  f"({len(grid) * STEP / 1000:.0f} s)")


def main() -> None:
    if sys.argv[1] == "handmade":
        return handmade(sys.argv[2:])
    if sys.argv[1] == "look":
        return look(sys.argv[2:])
    if sys.argv[1] == "sweep":
        return sweep(sys.argv[2:])
    raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
