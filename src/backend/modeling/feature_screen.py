"""Fold-local nonlinear screening for supervised feature ablations."""

import numpy as np
from ..modeling import error_analysis as ea


def bins(values, train):
    finite = np.isfinite(values)
    observed = values[train][finite[train]]
    if not observed.size:
        return np.zeros(len(values), dtype=int)
    edges = np.unique(np.quantile(observed, np.arange(1, 8) / 8))
    return np.where(finite, np.searchsorted(edges, values), 8)


def estimate(groups, target, train, valid, prior):
    n = np.bincount(groups[train], minlength=81)
    pos = np.bincount(groups[train], weights=target[train], minlength=81)
    return (pos[groups[valid]] + 10 * prior) / (n[groups[valid]] + 10)


def discover(frame, target, folds, signals, remaining, cap=None):
    """Estimate conditional Brier reduction against the stronger parent per fold."""
    splits = [
        (frame.index.get_indexer(a), frame.index.get_indexer(b)) for a, b in folds
    ]
    if len(splits) != 3 or any(min(a.min(), b.min()) < 0 for a, b in splits):
        return []
    y = target.loc[frame.index].to_numpy(dtype=float)
    fields = list(frame)
    # Bound wide tables by error evidence first, then original field order.
    active = list(
        dict.fromkeys(s["field"] for g in signals.values() for s in g["signals"])
    )
    ids = list(dict.fromkeys(active + list(range(len(fields)))))[:16]
    values = {i: frame.iloc[:, i].to_numpy(dtype=float, na_value=np.nan) for i in ids}
    parents = []
    for train, valid in splits:
        stats = {}
        for i, col in values.items():
            group = bins(col, train)
            p = estimate(group, y, train, valid, y[train].mean())
            stats[i] = (np.mean((p - y[valid]) ** 2), group, p)
        parents.append(stats)
    results = []
    seen = set()
    attempts = 0
    for a in active[:16]:
        for b in ids:
            if a == b:
                continue
            for op, i, j in (
                ("ratio", a, b),
                ("ratio", b, a),
                ("product", min(a, b), max(a, b)),
                ("difference", min(a, b), max(a, b)),
            ):
                if remaining() <= 0:
                    return []
                if (op, i, j) in seen:
                    continue
                seen.add((op, i, j))
                try:
                    ea.resolve(
                        [ea.Expression(left=i, right=j, op=op)],
                        fields,
                        signals,
                        frame.columns,
                    )
                except ValueError:
                    continue
                if cap is not None and attempts >= cap:
                    break
                attempts += 1
                u, v = values[i], values[j]
                with np.errstate(all="ignore"):
                    z = u / v if op == "ratio" else u * v if op == "product" else u - v
                z = np.where(np.abs(z) <= 1e36, z, np.nan)
                mask = np.isfinite(z)
                if mask.sum() < 2 or np.ptp(z[mask]) == 0:
                    continue
                correlations = []
                for raw in (u, v):
                    ok = mask & np.isfinite(raw)
                    if ok.sum() > 1 and np.ptp(raw[ok]) and np.ptp(z[ok]):
                        correlations.append(
                            abs(float(np.corrcoef(raw[ok], z[ok])[0, 1]))
                        )
                redundancy = max(correlations, default=0.0)
                if redundancy >= 1 - 1e-12 and mask.all():
                    continue
                gains = []
                for (train, valid), stats in zip(splits, parents):
                    loss, group, p = min((stats[i], stats[j]), key=lambda t: t[0])
                    q = estimate(group * 9 + bins(z, train), y, train, valid, p)
                    gains.append(float(loss - np.mean((q - y[valid]) ** 2)))
                score = float(np.mean(gains) - np.std(gains))
                results.append(
                    dict(
                        left=i,
                        right=j,
                        op=op,
                        coverage=round(float(mask.mean()), 4),
                        redundancy=round(redundancy, 4),
                        fold_gains=[round(g, 7) for g in gains],
                        score=round(score, 7),
                    )
                )
    results.sort(key=lambda r: (r["score"], -r["redundancy"]), reverse=True)
    return [dict(r, candidate=k) for k, r in enumerate(results, 1)]
