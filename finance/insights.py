"""AI/analytics helpers: month-end forecast, narrative insight, unusual-spend detection."""
import calendar
import statistics
from collections import defaultdict
from datetime import date

from .llm import complete_text, have_llm
from .categorize import merchant_key

_NON_SPEND = {"Self Transfer", "Credit Card Payment", "Investments", "Income"}


def month_end_forecast(total_spend, month, total_budget, by_category=None, fixed_expenses=None):
    """Project month-end spend for the in-progress (current) month. Only *variable* day-to-day
    spend is extrapolated by the daily pace; known fixed monthly costs (salaries, rent, the Wife
    allowance, etc.) are added once at their full monthly amount rather than multiplied out.

    by_category: summary['by_category'] (per-category spend so far this month).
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
    # spend already booked this month in fixed-expense categories — don't pace it
    fixed_spend_so_far = sum(c["spent"] for c in (by_category or [])
                             if c.get("category") in fixed_cats)
    variable = max(total_spend - fixed_spend_so_far, 0.0)
    projected = variable / days_elapsed * days_in_month + fixed_total
    return {
        "spend_so_far": round(total_spend),
        "projected": round(projected),
        "fixed_total": round(fixed_total),
        "variable_so_far": round(variable),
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
