"""Bounded semantic feature proposals. No target values are read here."""
import re

import numpy as np
import pandas as pd

from ..datasets.tables import dates


def histories(ids, timestamps, amount=None):
    """Rolling origin, strictly earlier records, including tied timestamps only later."""
    t = dates(timestamps)
    valid = ids.notna() & ids.astype("string").str.strip().ne("") & t.notna()
    frame = pd.DataFrame({"id": ids, "t": t}).loc[valid].sort_values(["id", "t"])
    if frame.empty:
        return {}
    sizes = frame.groupby("id", sort=False, observed=True).size().to_numpy()
    start = np.repeat(sizes.cumsum() - sizes, sizes)
    ticks = frame.t.to_numpy(dtype="datetime64[ns]").astype("int64")
    days = ticks / 86400e9
    # Search a sorted composite index so windows never cross an entity boundary.
    keys = np.rec.fromarrays([start, ticks])
    def bound(n):
        return keys.searchsorted(np.rec.fromarrays([start, np.maximum(ticks, np.iinfo(np.int64).min + n * 86400_000_000_000) - n * 86400_000_000_000]))
    end, week, month = map(bound, (0, 7, 30))
    counts = end - start
    previous = np.maximum(end - 1, 0)
    out = {
        "距上次记录天数": np.where(counts > 0, days - days[previous], np.nan),
        "历史平均间隔天": np.where(counts > 1, (days[previous] - days[start]) /
                                 np.maximum(counts - 1, 1), np.nan),
        "近7天记录数": end - week,
        "近30天记录数": end - month,
        "日频变化": (end - week) / 7 - (week - month) / 23,
    }
    if amount is not None:
        a = amount.loc[frame.index]
        sums = np.r_[0., a.fillna(0).to_numpy(dtype=float).cumsum()]
        missing = np.r_[0, a.isna().to_numpy().cumsum()]
        for n, left in [(7, week), (30, month)]:
            out[f"近{n}天金额"] = np.where(missing[end] == missing[left],
                                           sums[end] - sums[left], np.nan)
    return {k: pd.Series(v, index=frame.index).reindex(ids.index) for k, v in out.items()}


def proposals(df, opt, x, kinds, derived):
    nums = [c for c in x if kinds[c] == "num" and c not in derived]
    def find(pattern):
        hits = [c for c in nums if re.search(pattern, c, re.I)]
        return hits[0] if len(hits) == 1 else None

    amount = find(r"金额|销售额|实付|^(?:amount|sales|revenue|total_price|order_value)$")
    qty = find(r"数量|件数|^(?:quantity|qty|units)$")
    price = find(r"单价|^(?:unit_?price|price)$")
    unit = {}
    if amount and qty:
        unit[f"{amount} ÷ {qty}"] = x[amount] / x[qty].where(x[qty] > 0)
    if price and qty:
        unit[f"{price} × {qty}"] = x[price] * x[qty]
    if unit:
        yield "交易规模与单位价值", "数量和价格共同决定交易规模", unit

    if opt.history >= 0:
        key, time = df.columns[opt.history], df.columns[opt.time]
        values = histories(df[key], df[time], x[amount] if amount else None)
        yield "历史节奏", f"按 {key} 回看严格早于 {time} 的记录，比较近7天与此前23天日频", {
            (amount if "金额" in k else key) + "·" + k: v for k, v in values.items()
        }
