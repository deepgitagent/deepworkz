"""Detect recurring/fixed expenses from transaction history.

Heuristic for a 'recurring' merchant: appears across multiple months, roughly once per
month (not a high-frequency merchant like a food app), with a fairly stable amount.
"""
from collections import defaultdict
from statistics import mean, median, pstdev

from .categorize import merchant_key


def _mode(values):
    counts = defaultdict(int)
    for v in values:
        counts[v] += 1
    return max(counts, key=counts.get)


def _pretty(key):
    return " ".join(w.capitalize() for w in key.split())


def detect_recurring(txns, min_months=2, existing_names=None, max_cv=0.35):
    """Return suggested recurring expenses:
        [{name, key, amount, category, months, count, last_date}], biggest first.
    - min_months: must appear in at least this many distinct months
    - max_cv: max coefficient of variation (std/mean) on amount to count as 'stable'
    """
    existing = {e.lower() for e in (existing_names or [])}
    groups = defaultdict(list)
    for t in txns:
        if t.get("direction") != "debit":
            continue
        key = merchant_key(t.get("description", ""))
        if key:
            groups[key].append(t)

    out = []
    for key, items in groups.items():
        months = {it["txn_date"][:7] for it in items}
        if len(months) < min_months:
            continue
        # roughly once per month — skip high-frequency merchants (e.g. a food-delivery app)
        if len(items) > len(months) * 1.6:
            continue
        amounts = [it["amount"] for it in items]
        mu = mean(amounts)
        cv = (pstdev(amounts) / mu) if (mu and len(amounts) > 1) else 0.0
        if cv > max_cv:
            continue

        name = _pretty(key)
        if name.lower() in existing:
            continue
        out.append({
            "name": name,
            "key": key,
            "amount": round(median(amounts)),
            "category": _mode([it.get("category") or "Miscellaneous" for it in items]),
            "months": len(months),
            "count": len(items),
            "last_date": max(it["txn_date"] for it in items),
        })

    out.sort(key=lambda s: -s["amount"])
    return out
