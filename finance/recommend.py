"""Monthly summary + LLM-driven recommendations and a proposed next-month budget."""
from collections import defaultdict
from .categorize import extract_merchant
from .llm import complete_json, complete_text, have_llm


INVESTMENT_CATEGORIES = {"Investments"}
# ignored entirely (both debit & credit): own-account moves and card bill payments
EXCLUDED_CATEGORIES = {"Self Transfer", "Credit Card Payment"}


def _real_spend_txns(txns):
    """Debit transactions that count as real spend — excludes ignored rows, self-transfers,
    card bill payments and investments (same basis as monthly_summary's total_spend)."""
    out = []
    for t in txns:
        if t.get("ignored"):
            continue
        if t["direction"] != "debit":
            continue
        cat = t.get("category") or "Miscellaneous"
        if cat in EXCLUDED_CATEGORIES or cat in INVESTMENT_CATEGORIES:
            continue
        out.append(t)
    return out


def top_merchants(txns, n=10):
    """Top merchants by total spend this period. Returns [{merchant, total, count}]."""
    agg = defaultdict(lambda: {"total": 0.0, "count": 0})
    for t in _real_spend_txns(txns):
        name = (extract_merchant(t.get("description", "")) or "Unknown").title()
        agg[name]["total"] += t["amount"]
        agg[name]["count"] += 1
    rows = [{"merchant": m, "total": round(v["total"], 2), "count": v["count"]}
            for m, v in agg.items()]
    rows.sort(key=lambda r: -r["total"])
    return rows[:n]


def biggest_transactions(txns, n=5):
    """The n largest single spend transactions this period."""
    rows = sorted(_real_spend_txns(txns), key=lambda t: -t["amount"])[:n]
    return [{
        "merchant": (extract_merchant(t.get("description", "")) or "Unknown").title(),
        "description": t.get("description", ""),
        "amount": round(t["amount"], 2),
        "date": t.get("txn_date", ""),
        "category": t.get("category") or "Miscellaneous",
    } for t in rows]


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


CARD_ISSUERS = ("ICICI", "HDFC")


def _card_issuer(t):
    """Which card a charge/payment belongs to. Keyword on description/account wins; otherwise
    manual entries default to HDFC (user's HDFC card is mostly added by hand) and email alerts
    default to ICICI (the card that sends transaction alerts)."""
    text = ((t.get("description") or "") + " " + (t.get("account") or "")).lower()
    if "hdfc" in text or "2372" in text:
        return "HDFC"
    if "icici" in text or "7008" in text:
        return "ICICI"
    return "HDFC" if (t.get("source_file") or "") == "manual" else "ICICI"


def _running_balance(events):
    """events: list of (date, order, kind, amount). Charges add, payments subtract (floored at 0)."""
    bal = charges_total = payments_total = 0.0
    for _d, _o, kind, amt in sorted(events, key=lambda e: (e[0], e[1])):
        if kind == "charge":
            bal += amt
            charges_total += amt
        else:
            bal = max(0.0, bal - amt)
            payments_total += amt
    return round(bal, 2), round(charges_total, 2), round(payments_total, 2)


def credit_card_outstanding(all_txns):
    """Credit-card balance due PER CARD via a running ledger in date order: each card charge adds
    to that card's balance, each card payment reduces it (floored at 0). Nets by AMOUNT, so partial
    payments reduce the balance correctly. Ignored rows excluded.
    Returns {total, by_card: [{card, outstanding, charges_total, payments_total}, ...]}."""
    per_card = {}
    for t in all_txns:
        if t.get("ignored"):
            continue
        cat = t.get("category") or ""
        d = t.get("txn_date") or ""
        if cat == "Credit Card Payment" and t["direction"] == "debit":
            per_card.setdefault(_card_issuer(t), []).append((d, 1, "pay", t["amount"]))
        elif t["direction"] == "debit" and _is_on_card(t):
            per_card.setdefault(_card_issuer(t), []).append((d, 0, "charge", t["amount"]))

    order = {c: i for i, c in enumerate(CARD_ISSUERS)}
    cards, total = [], 0.0
    for issuer in sorted(per_card, key=lambda c: order.get(c, 99)):
        bal, ch, pay = _running_balance(per_card[issuer])
        total += bal
        cards.append({"card": issuer, "outstanding": bal,
                      "charges_total": ch, "payments_total": pay})
    return {"total": round(total, 2), "by_card": cards}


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
