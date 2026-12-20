"""Paired customer bootstrap for fixed lists and overlapping segment diagnostics."""

import numpy as np
import pandas as pd

from .budget import metrics


def audit(tests, labels, masks, frames, names, repeats=2000):
    ids = pd.Index(sorted(set().union(*(labels[d].index for d in tests))))
    rng = np.random.default_rng(17)
    w = rng.multinomial(len(ids), np.full(len(ids), 1 / len(ids)), size=repeats).astype(
        float
    )
    draws = {"recall": [], "share": []}
    results = {name: {"windows": {}, "ci95": {}} for name in names}
    for d in tests:
        y = labels[d]
        x = frames[d]["extended"].loc[y.index]
        orders = x.orders_180
        groups = {
            "one": orders == 1,
            "two_four": orders.between(2, 4),
            "five_plus": orders >= 5,
            "cancel": x.cancel_share > 0,
            "top_spend": x.index.isin(
                x.amount.sort_index().nlargest(len(x) // 5).index
            ),
        }
        base = masks[d]["X"][0].loc[y.index]
        delta = np.stack(
            [
                masks[d][name][0].loc[y.index].to_numpy(dtype=float)
                - base.to_numpy(dtype=float)
                for name in names
            ],
            axis=1,
        )
        weights = w[:, ids.get_indexer(y.index)]
        for metric, col in [("recall", "repeat"), ("share", "gross_scaled")]:
            val = y[col].to_numpy(dtype=float)
            denom = (weights @ val)[:, None]
            draws[metric].append(
                np.divide(
                    100 * (weights @ (val[:, None] * delta)),
                    denom,
                    out=np.full((repeats, len(names)), np.nan),
                    where=denom > 0,
                )
            )
        amounts = y.gross_scaled.copy()
        amounts.loc[amounts.sort_index().idxmax()] = 0
        for j, name in enumerate(names):
            seg = {}
            for key, g in groups.items():
                old = metrics(base[g], y[g])
                new = metrics(masks[d][name][0].loc[y.index][g], y[g])
                seg[key] = dict(
                    n=int(g.sum()),
                    **{
                        k: [old[k], new[k], new[k] - old[k]]
                        for k in ["k", "hits", "amount"]
                    },
                )
            results[name]["windows"][str(d)] = {
                "groups": seg,
                "without_largest_pp": float(
                    100 * (amounts @ delta[:, j]) / amounts.sum()
                )
                if amounts.sum()
                else None,
            }
    for metric, arr in draws.items():
        for j, name in enumerate(names):
            values = np.mean(arr, axis=0)[:, j]
            results[name]["ci95"][metric] = (
                np.percentile(values, [2.5, 97.5]).tolist()
                if np.isfinite(values).all()
                else None
            )
    return results
