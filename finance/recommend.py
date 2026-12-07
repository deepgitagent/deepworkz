"""Monthly summary + LLM-driven recommendations and a proposed next-month budget."""
from collections import defaultdict
from .llm import complete_json, complete_text, have_llm


INVESTMENT_CATEGORIES = {"Investments"}
# ignored entirely (both debit & credit): own-account moves and card bill payments
EXCLUDED_CATEGORIES = {"Self Transfer", "Credit Card Payment"}


def monthly_summary(txns, budgets, fixed_expenses):
    """Returns income, spend (excluding investments), invested, net, and spend-by-category."""
    spend = defaultdict(float)
    invested = 0.0
    self_transfer = 0.0   # self-transfers + card bill payments — ignored both ways
    income = 0.0
    cash_in = 0.0         # ALL money credited to the account (raw inflow)
    txns = [t for t in txns if not t.get("ignored")]   # user-flagged rows excluded from all math
    for t in txns:
        cat = t.get("category") or "Miscellaneous"
        if t["direction"] == "credit":
            cash_in += t["amount"]
        if cat in EXCLUDED_CATEGORIES:
            self_transfer += t["amount"]
            continue
        if t["direction"] == "debit":
            if cat in INVESTMENT_CATEGORIES:
                invested += t["amount"]          # money out, but saved not spent
            else:
                spend[cat] += t["amount"]
        else:
            income += t["amount"]

    # manual income overrides the computed-from-credits figure, if the user set one
    manual_income = budgets.get("__INCOME__")
    if manual_income is not None and manual_income > 0:
        income = manual_income

    total_spend = sum(spend.values())
    fixed_total = sum(f["amount"] for f in fixed_expenses)
    total_budget = budgets.get("__TOTAL__", 0.0)

    cat_rows = []
    for cat, amt in sorted(spend.items(), key=lambda x: -x[1]):
        b = budgets.get(cat)
        cat_rows.append({
            "category": cat, "spent": round(amt, 2),
            "budget": b, "delta": (round(b - amt, 2) if b is not None else None),
        })

    return {
        "income": round(income, 2),
        "cash_in": round(cash_in, 2),            # all money credited to the account
        "total_spend": round(total_spend, 2),    # excludes investments and self-transfers
        "invested": round(invested, 2),
        "self_transfer": round(self_transfer, 2),
        "total_budget": total_budget,
        "fixed_total": round(fixed_total, 2),
        "net": round(cash_in - total_spend, 2),  # Cash Flow in − Spend (investments not deducted)
        "by_category": cat_rows,                  # spend categories only (no investments)
    }


def _is_on_card(t):
    """Heuristic: is this debit a purchase made ON the credit card (vs the bank account)?
    Card charges arrive via the card's alert emails, or are tagged with a credit-card account,
    or mention 'credit card' in the description."""
    if (t.get("source_file") or "") == "email":
        return True
    acct = (t.get("account") or "").lower()
    if "credit card" in acct or "cc" == acct.strip():
        return True
    return "credit card" in (t.get("description") or "").lower()


def credit_card_outstanding(all_txns, month=None):
    """Net credit-card due for `month` (YYYY-MM; None = all data): card charges in that month
    that are still unpaid — i.e. dated AFTER the most recent card payment. A payment is assumed to
    clear the balance up to its date, so only charges after it remain due. Robust to incomplete
    charge history and double-counted payments (only the latest payment DATE matters, not summed
    amounts). Ignored rows excluded.
    Returns {outstanding, last_payment_date, charges_since, charges_month_total, payments_count}."""
    charges = []          # (txn_date, amount) for every card charge
    payment_dates = []
    for t in all_txns:
        if t.get("ignored"):
            continue
        cat = t.get("category") or ""
        d = t.get("txn_date") or ""
        if cat == "Credit Card Payment" and t["direction"] == "debit":
            payment_dates.append(d)      # a payment toward the card
        elif t["direction"] == "debit" and _is_on_card(t):
            charges.append((d, t["amount"]))

    last_pay = max(payment_dates) if payment_dates else None

    def _in_month(d):
        return month is None or d[:7] == month

    month_charges = [(d, a) for d, a in charges if _in_month(d)]
    unpaid = [a for d, a in month_charges if (last_pay is None or d > last_pay)]
    return {
        "outstanding": round(sum(unpaid), 2),
        "last_payment_date": last_pay,
        "charges_since": len(unpaid),
        "charges_month_total": round(sum(a for _, a in month_charges), 2),
        "payments_count": len(payment_dates),
    }


def answer_question(question, context):
    """Answer a natural-language question about the user's finances, grounded in their data."""
    if not have_llm():
        return "Connect your ANTHROPIC_API_KEY to ask questions about your finances."
    import json
    system = (
        "You are a helpful, concise personal-finance assistant. Answer the user's question using ONLY "
        "the provided data (currency is INR, ₹). Be specific with numbers, keep it short (2-5 sentences "
        "or a tight list). If the data doesn't contain the answer, say so plainly. Note: 'Credit Card "
        "Payment' and 'Self Transfer' are excluded from spend; 'Invested' is savings, not spend."
    )
    user = f"Question: {question}\n\nMy financial data:\n{json.dumps(context, indent=2, default=str)}"
    return complete_text(system, user, max_tokens=1200) or "Sorry, I couldn't generate an answer."


def _fixed_by_category(fixed_expenses):
    d = defaultdict(float)
    for f in (fixed_expenses or []):
        d[f.get("category") or "Miscellaneous"] += f.get("amount", 0)
    return d


def _apply_fixed_floor(proposed, fixed_expenses):
    """Guarantee every category's proposed budget covers its known fixed cost."""
    proposed = {k: round(v) for k, v in (proposed or {}).items()}
    for cat, amt in _fixed_by_category(fixed_expenses).items():
        proposed[cat] = max(proposed.get(cat, 0), round(amt))
    return proposed


def recommend(summary, prev_months=None, fixed_expenses=None):
    """Returns {'analysis': str, 'proposed_budget': {category: amount}}.
    Uses the LLM when available; otherwise a simple rules-based fallback.
    The proposed budget always covers the user's fixed commitments."""
    fixed_expenses = fixed_expenses or []
    if have_llm():
        res = _llm_recommend(summary, prev_months or [], fixed_expenses)
    else:
        res = _fallback_recommend(summary)
    res["proposed_budget"] = _apply_fixed_floor(res.get("proposed_budget", {}), fixed_expenses)
    return res


def _llm_recommend(summary, prev_months, fixed_expenses):
    fixed_by_cat = {k: round(v) for k, v in _fixed_by_category(fixed_expenses).items()}
    system = (
        "You are a pragmatic personal-finance coach. Given this month's spending, the budget, "
        "prior months, and the user's FIXED monthly commitments per category, give concise, "
        "specific advice: where to cut, where there's room, and any risks. Then propose next "
        "month's budget per category (realistic, grounded in the data). "
        "IMPORTANT: each category's proposed budget must at least cover its fixed cost in "
        "'fixed_by_category', and factor these commitments into the overall plan. "
        "Return ONLY JSON: {\"analysis\": \"<4-7 short bullet-style sentences>\", "
        "\"proposed_budget\": {\"<category>\": <number>, ...}}. Currency is INR."
    )
    user = {
        "this_month": summary,
        "previous_months": prev_months,
        "fixed_by_category": fixed_by_cat,
        "fixed_total": round(sum(fixed_by_cat.values())),
    }
    import json
    result = complete_json(system, json.dumps(user, indent=2))
    if isinstance(result, dict) and "analysis" in result:
        return {
            "analysis": result.get("analysis", ""),
            "proposed_budget": result.get("proposed_budget", {}) or {},
        }
    return _fallback_recommend(summary)


def _fallback_recommend(summary):
    lines, proposed = [], {}
    over = [c for c in summary["by_category"] if c["delta"] is not None and c["delta"] < 0]
    under = [c for c in summary["by_category"] if c["delta"] is not None and c["delta"] > 0]
    if summary["net"] < 0:
        lines.append(f"You spent more than you earned this month (net ₹{summary['net']:,.0f}).")
    for c in over[:3]:
        lines.append(f"Over budget on {c['category']} by ₹{-c['delta']:,.0f} — a place to cut.")
    for c in under[:2]:
        lines.append(f"Under budget on {c['category']} by ₹{c['delta']:,.0f} — room if needed.")
    if not lines:
        lines.append("Spending is broadly within budget. Keep it steady.")
    # naive proposal: nudge over-budget categories toward actuals, keep others
    for c in summary["by_category"]:
        base = c["budget"] if c["budget"] is not None else c["spent"]
        if c["delta"] is not None and c["delta"] < 0:
            base = round((base + c["spent"]) / 2)  # meet in the middle
        proposed[c["category"]] = round(base)
    return {"analysis": " ".join(lines), "proposed_budget": proposed}
