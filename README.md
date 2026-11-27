# Personal Finance MVP

A local-first personal budget tracker. Import your bank/card statements (CSV or PDF),
auto-categorize spending, track actual-vs-budget month on month, and get LLM-driven
recommendations plus a proposed next-month budget.

**Private by design:** everything runs on your machine in a local SQLite file (`finance.db`).
Only short transaction *description strings* are sent to the LLM (for categorization,
PDF extraction, and recommendations) — never account numbers or the DB.

## Features (MVP)
- 📥 Import **CSV** (with a column mapper) or **PDF** statement (LLM extracts transactions)
- 🏷️ Auto-categorization (keyword rules + LLM fallback), editable in the UI
- 🎯 Monthly total + per-category budgets, and fixed/recurring expenses
- 📊 Dashboard: spend by category, budget-left, month-on-month trend
- 💡 Recommendations: where to cut / where there's room, and a proposed next-month budget you can apply
- 🔁 Re-import safe: duplicate transactions are detected and skipped

## Setup
```bash
cd personal-finance-mvp
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env        # then paste your ANTHROPIC_API_KEY
streamlit run app.py
```

Without an API key the app still works: categorization uses rules only (unknowns → "Other"),
recommendations use a simple rules fallback, and PDF import is disabled (use CSV).

## How to use
1. **Import** tab → upload a statement. For CSV, map the Date / Description / Amount columns.
2. Review and fix categories inline, then **Save category edits**.
3. **Budget & Fixed** tab → set your monthly budget and add recurring expenses (rent, SIPs, subscriptions).
4. **Dashboard** → see where the money went.
5. **Recommendations** → generate analysis + a proposed next-month budget, and apply it.

## Getting statements (you're on iPhone, so no SMS access)
- Most Indian banks let you download statements as **CSV/Excel** or **PDF** from net-banking.
- CSV is the most reliable; PDF works via the LLM extractor but varies by bank layout.

## Project layout
```
app.py                 Streamlit UI (4 tabs)
finance/
  db.py                SQLite storage (transactions, budgets, fixed expenses)
  ingest.py            CSV normalization + PDF text extraction + LLM transaction extraction
  categorize.py        keyword rules + LLM categorization
  recommend.py         monthly summary + recommendations + proposed budget
  llm.py               thin Claude wrapper (degrades gracefully with no key)
```

## Roadmap ideas (post-MVP)
- Recurring-transaction detection (auto-learn fixed expenses)
- Savings goals + runway
- Account Aggregator (Setu/Finvu) for automated bank pulls
- Anomaly / unusual-spend alerts
- Multi-currency, richer charts
```
