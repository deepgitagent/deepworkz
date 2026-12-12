"""AI/analytics helpers: month-end forecast, narrative insight, unusual-spend detection."""
import calendar
import statistics
from collections import defaultdict
from datetime import date

from .llm import complete_text, have_llm
from .categorize import merchant_key

_NON_SPEND = {"Self Transfer", "Credit Card Payment", "Investments", "Income"}


# A single transaction at or above this amount is treated as a one-off lump: it's added to the
# forecast once (flat) instead of being multiplied across the whole month by the daily pace.
FORECAST_ONEOFF_THRESHOLD = 10000


def month_end_forecast(total_spend, month, total_budget, txns=None, fixed_expenses=None,
                       oneoff_threshold=FORECAST_ONEOFF_THRESHOLD):
    """Project month-end spend for the in-progress (current) month. Only *variable, recurring*
    day-to-day spend is extrapolated by the daily pace. Two kinds of lumps are added once at
    their actual amount rather than multiplied out:
      - known fixed monthly costs (from fixed_expenses: salaries, rent, allowances, …)
      - large one-off transactions (a single debit >= oneoff_threshold, e.g. a big gift).

    txns: this month's transactions (db.get_transactions(month=...)).
    fixed_expenses: db.get_fixed_expenses() — each has 'amount' and 'category'."""
    today = date.today()
    y, m = map(int, month.split("-"))
    if (y, m) != (today.year, today.month):
        return None  # only forecast the current month
    days_in_month = calendar.monthrange(y, m)[1]
    days_elapsed = max(today.day, 1)

    fixed_expenses = fixed_expenses or []
    fixed_total = sum(f.get("amount", 0) for f in fixed_expenses)
    fixed_cats = {f.get("category") for f in fixed_expenses if f.get("category")}

    spend = [t for t in (txns or [])
             if t.get("direction") == "debit" and not t.get("ignored")
             and (t.get("category") or "") not in _NON_SPEND]
    # spend booked in fixed-expense categories — replaced by the flat fixed_total, so don't pace it
    fixed_spend_so_far = sum(t["amount"] for t in spend if t.get("category") in fixed_cats)
    # large one-off debits outside fixed categories — added flat, not paced
    oneoff_lump = sum(t["amount"] for t in spend
                      if t.get("category") not in fixed_cats and t["amount"] >= oneoff_threshold)

    paced = max(total_spend - fixed_spend_so_far - oneoff_lump, 0.0)
    projected = paced / days_elapsed * days_in_month + fixed_total + oneoff_lump
    return {
        "spend_so_far": round(total_spend),
        "projected": round(projected),
        "fixed_total": round(fixed_total),
        "oneoff_lump": round(oneoff_lump),
        "paced_variable": round(paced),
        "days_elapsed": days_elapsed,
        "days_in_month": days_in_month,
        "over_budget": round(projected - total_budget) if total_budget else None,
    }


def narrative_insight(summary, trend):
    """A short, specific 'what stands out this month' narrative (LLM)."""
    if not have_llm():
        return None
    import json
    system = (
        "You are a concise personal-finance coach. In 3-4 short bullet points, highlight what stands "
        "out THIS month vs prior months — notable increases/decreases by category, any over-budget "
        "areas, and one actionable tip. Currency is INR (₹). Be specific with numbers; no fluff."
    )
    user = json.dumps({"this_month": summary, "monthly_trend": trend}, default=str)
    return complete_text(system, user, max_tokens=1000)


def money_coach(summary, prev_summary, top_merchants, month):
    """2-3 specific, actionable money-coach tips grounded in this month's real data (LLM).
    Compares category spend vs the previous month and names merchants. Returns markdown."""
    if not have_llm():
        return None
    import json
    # precompute category deltas vs last month so the model doesn't have to do arithmetic
    this_cats = {r["category"]: r["spent"] for r in summary.get("by_category", [])}
    prev_cats = {r["category"]: r["spent"] for r in (prev_summary or {}).get("by_category", [])}
    deltas = []
    for cat, amt in this_cats.items():
        p = prev_cats.get(cat, 0.0)
        pct = round((amt - p) / p * 100) if p else None
        deltas.append({"category": cat, "this_month": amt, "last_month": p, "pct_change": pct})
    deltas.sort(key=lambda d: -(d["this_month"]))

    system = (
        "You are a sharp, encouraging personal-finance coach. Give EXACTLY 2-3 bullet-point tips, each "
        "ONE sentence, grounded strictly in the data provided — never invent numbers. Each tip must cite "
        "a real figure (₹ INR) and be actionable (e.g. a concrete spending cap or a category to trim). "
        "Call out the single biggest increase vs last month and the heaviest merchant/category. "
        "End with one short encouraging line about savings if net is positive. No preamble, no fluff."
    )
    user = json.dumps({
        "month": month,
        "this_month_summary": summary,
        "category_changes_vs_last_month": deltas[:8],
        "top_merchants": top_merchants[:6],
    }, default=str)
    return complete_text(system, user, max_tokens=700)


def unusual_transactions(all_txns, month, min_history=5):
    """Flag current-month debits that look unusual vs history: category outliers or new big merchants."""
    all_txns = [t for t in all_txns if not t.get("ignored")]   # skip user-ignored rows
    hist = [t for t in all_txns if t["txn_date"][:7] < month and t["direction"] == "debit"]
    cur = [t for t in all_txns if t["txn_date"][:7] == month and t["direction"] == "debit"]

    by_cat = defaultdict(list)
    for t in hist:
        if t.get("category") not in _NON_SPEND:
            by_cat[t.get("category")].append(t["amount"])
    seen = {merchant_key(t.get("description", "")) for t in hist}

    flags = []
    for t in cur:
        cat, amt = t.get("category"), t["amount"]
        if cat in _NON_SPEND:
            continue
        amts = by_cat.get(cat, [])
        if len(amts) >= min_history:
            mu = statistics.mean(amts)
            sd = statistics.pstdev(amts) or 1
            if amt > mu + 2.5 * sd and amt > mu * 1.5:
                flags.append({
                    "date": t["txn_date"], "amount": amt, "category": cat,
                    "description": (t.get("description") or "")[:40],
                    "reason": f"Unusually high for {cat} (avg ₹{mu:,.0f})",
                })
                continue
        mk = merchant_key(t.get("description", ""))
        if mk and mk not in seen and amt >= 1000:
            flags.append({
                "date": t["txn_date"], "amount": amt, "category": cat,
                "description": (t.get("description") or "")[:40],
                "reason": "New merchant (₹1,000+)",
            })
    flags.sort(key=lambda f: -f["amount"])
    return flags
