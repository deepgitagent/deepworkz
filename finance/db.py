"""SQLite storage: transactions, budgets, fixed expenses. Local-first, nothing leaves the machine."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

_DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(__file__)), "finance.db")
_ACTIVE_DB = None  # set per-session via set_active_db() to pick a profile's database


def set_active_db(path):
    """Point all DB operations at a specific file (one per profile, for isolation)."""
    global _ACTIVE_DB
    _ACTIVE_DB = path


def _db_path():
    return _ACTIVE_DB or os.environ.get("FINANCE_DB", _DEFAULT_DB)


TOTAL_KEY = "__TOTAL__"  # special "category" used for the overall monthly budget


@contextmanager
def _conn():
    c = sqlite3.connect(_db_path())
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db():
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                txn_date    TEXT NOT NULL,          -- ISO YYYY-MM-DD
                amount      REAL NOT NULL,          -- always positive
                direction   TEXT NOT NULL,          -- 'debit' | 'credit'
                description TEXT NOT NULL,
                category    TEXT,
                account     TEXT,
                source_file TEXT,
                dedup_hash  TEXT UNIQUE,
                created_at  TEXT
            );

            CREATE TABLE IF NOT EXISTS budgets (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                month    TEXT NOT NULL,             -- 'YYYY-MM'
                category TEXT NOT NULL,             -- real category or __TOTAL__
                amount   REAL NOT NULL,
                UNIQUE(month, category)
            );

            CREATE TABLE IF NOT EXISTS fixed_expenses (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                name     TEXT NOT NULL,
                amount   REAL NOT NULL,
                category TEXT,
                active   INTEGER DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS learned_categories (
                merchant_key TEXT PRIMARY KEY,   -- normalized merchant signature
                category     TEXT NOT NULL,
                updated_at   TEXT
            );

            CREATE TABLE IF NOT EXISTS import_mappings (
                signature  TEXT PRIMARY KEY,      -- hash of the statement's column names
                mapping    TEXT NOT NULL,         -- JSON of the column mapping
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS custom_categories (
                name       TEXT PRIMARY KEY,      -- LLM-created or user-added category
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS hidden_categories (
                name       TEXT PRIMARY KEY,      -- category hidden from pickers/budget (built-in or custom)
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS category_kinds (
                category   TEXT PRIMARY KEY,      -- a budget/fixed category
                kind       TEXT NOT NULL,         -- 'need' | 'want'
                updated_at TEXT
            );
            """
        )
        # migration: per-transaction manual-override flag (locks manual category edits)
        try:
            c.execute("ALTER TABLE transactions ADD COLUMN manual INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # column already exists

        # migration: per-transaction ignore flag (excludes it from all spend/income/dashboard math)
        try:
            c.execute("ALTER TABLE transactions ADD COLUMN ignored INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # column already exists

        # migration: make fixed_expenses month-scoped with forward carry-over.
        #   month     = the 'YYYY-MM' this entry belongs to (NULL = legacy global, all months)
        #   recurring = 1 carries forward to future months when they're seeded; 0 = only this month
        for _col, _ddl in [("month", "ALTER TABLE fixed_expenses ADD COLUMN month TEXT"),
                           ("recurring", "ALTER TABLE fixed_expenses ADD COLUMN recurring INTEGER DEFAULT 1")]:
            try:
                c.execute(_ddl)
            except sqlite3.OperationalError:
                pass  # column already exists
        # back-fill legacy global fixed costs to the earliest data month so they carry forward
        # (instead of appearing in every month, including past ones)
        c.execute("UPDATE fixed_expenses SET recurring=1 WHERE recurring IS NULL")
        c.execute("UPDATE fixed_expenses SET month=(SELECT MIN(substr(txn_date,1,7)) FROM transactions) "
                  "WHERE month IS NULL AND EXISTS (SELECT 1 FROM transactions)")

        # migration: rename legacy "Other" category -> "Miscellaneous" (idempotent)
        c.execute("UPDATE transactions   SET category='Miscellaneous' WHERE category='Other'")
        c.execute("UPDATE fixed_expenses SET category='Miscellaneous' WHERE category='Other'")
        c.execute("UPDATE learned_categories SET category='Miscellaneous' WHERE category='Other'")
        c.execute("UPDATE budgets SET category='Miscellaneous' "
                  "WHERE category='Other' AND month NOT IN "
                  "(SELECT month FROM budgets WHERE category='Miscellaneous')")

        # migration: category is "Transport" (fuel + commute); undo the brief "Petrol/Diesel"
        # rename for anyone who already restarted on that version (idempotent, no-op otherwise)
        c.execute("UPDATE transactions   SET category='Transport' WHERE category='Petrol/Diesel'")
        c.execute("UPDATE fixed_expenses SET category='Transport' WHERE category='Petrol/Diesel'")
        c.execute("UPDATE learned_categories SET category='Transport' WHERE category='Petrol/Diesel'")
        c.execute("UPDATE OR REPLACE category_kinds SET category='Transport' WHERE category='Petrol/Diesel'")
        c.execute("UPDATE budgets SET category='Transport' "
                  "WHERE category='Petrol/Diesel' AND month NOT IN "
                  "(SELECT month FROM budgets WHERE category='Transport')")
        c.execute("UPDATE custom_categories SET name='Transport' WHERE name='Petrol/Diesel'")
        c.execute("UPDATE hidden_categories SET name='Transport' WHERE name='Petrol/Diesel'")
        # seed the requested Need/Want tags ONCE (force), then leave the user free to re-tag later
        c.execute("CREATE TABLE IF NOT EXISTS schema_flags (key TEXT PRIMARY KEY)")
        if not c.execute("SELECT 1 FROM schema_flags WHERE key='nw_seed_v1'").fetchone():
            _nw_now = datetime.utcnow().isoformat()
            c.execute("INSERT INTO category_kinds (category, kind, updated_at) VALUES ('Transport','need',?) "
                      "ON CONFLICT(category) DO UPDATE SET kind='need', updated_at=excluded.updated_at", (_nw_now,))
            c.execute("INSERT INTO category_kinds (category, kind, updated_at) VALUES ('Travel','want',?) "
                      "ON CONFLICT(category) DO UPDATE SET kind='want', updated_at=excluded.updated_at", (_nw_now,))
            c.execute("INSERT INTO schema_flags (key) VALUES ('nw_seed_v1')")


# ---------- transactions ----------
def insert_transactions(txns):
    """txns: list of dicts with keys txn_date, amount, direction, description,
    category, account, source_file, dedup_hash. Returns the list of row IDs actually
    inserted (dedup-aware). len() of the result is the count of new rows."""
    new_ids = []
    now = datetime.utcnow().isoformat()
    with _conn() as c:
        for t in txns:
            try:
                cur = c.execute(
                    """INSERT INTO transactions
                       (txn_date, amount, direction, description, category,
                        account, source_file, dedup_hash, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        t["txn_date"], float(t["amount"]), t["direction"],
                        t["description"], t.get("category"), t.get("account"),
                        t.get("source_file"), t["dedup_hash"], now,
                    ),
                )
                new_ids.append(cur.lastrowid)
            except sqlite3.IntegrityError:
                pass  # duplicate dedup_hash -> skip
    return new_ids


def get_transactions(month=None, direction=None):
    q = "SELECT * FROM transactions WHERE 1=1"
    args = []
    if month:
        q += " AND substr(txn_date,1,7) = ?"
        args.append(month)
    if direction:
        q += " AND direction = ?"
        args.append(direction)
    q += " ORDER BY txn_date DESC, id DESC"
    with _conn() as c:
        return [dict(r) for r in c.execute(q, args).fetchall()]


def update_category(txn_id, category):
    with _conn() as c:
        c.execute("UPDATE transactions SET category=? WHERE id=?", (category, txn_id))


def set_categories_bulk(id_to_cat, manual=False):
    """Set categories for transactions. If manual=True, lock them so auto-recategorize won't overwrite."""
    with _conn() as c:
        for tid, cat in id_to_cat.items():
            if manual:
                c.execute("UPDATE transactions SET category=?, manual=1 WHERE id=?", (cat, tid))
            else:
                c.execute("UPDATE transactions SET category=? WHERE id=?", (cat, tid))


def get_transaction(txn_id):
    with _conn() as c:
        r = c.execute("SELECT * FROM transactions WHERE id=?", (txn_id,)).fetchone()
    return dict(r) if r else None


def split_transaction(txn_id, parts):
    """Split one transaction into N parts. parts: list of {'amount': float, 'category': str}.
    The original row is kept but marked ignored (excluded from all totals, and its dedup_hash
    stays so a re-import/re-sync won't resurrect it); each part becomes a new manual, categorized
    child row that DOES count. Returns the list of new child IDs."""
    orig = get_transaction(txn_id)
    if not orig:
        raise ValueError("Transaction not found.")
    amounts = [round(float(p["amount"]), 2) for p in parts]
    if len(amounts) < 2:
        raise ValueError("A split needs at least 2 parts.")
    if any(a <= 0 for a in amounts):
        raise ValueError("Each split amount must be greater than 0.")
    total = round(sum(amounts), 2)
    orig_amt = round(float(orig["amount"]), 2)
    if abs(total - orig_amt) > 0.01:
        raise ValueError(f"Split parts add up to {total:.2f}, but the original is {orig_amt:.2f}. "
                         "They must match.")
    now = datetime.utcnow().isoformat()
    base_hash = orig.get("dedup_hash") or f"id{txn_id}"
    n = len(parts)
    new_ids = []
    with _conn() as c:
        c.execute("UPDATE transactions SET ignored=1 WHERE id=?", (txn_id,))
        for i, p in enumerate(parts):
            cur = c.execute(
                """INSERT INTO transactions
                   (txn_date, amount, direction, description, category, account,
                    source_file, dedup_hash, created_at, manual, ignored)
                   VALUES (?,?,?,?,?,?,?,?,?,1,0)""",
                (
                    orig["txn_date"], round(float(p["amount"]), 2), orig["direction"],
                    f"{orig['description']} [split {i + 1}/{n}: {p['category']}]",
                    p["category"], orig.get("account"), "split",
                    f"{base_hash}:split:{i + 1}", now,
                ),
            )
            new_ids.append(cur.lastrowid)
    return new_ids


def set_ignored_bulk(id_to_ignored):
    """Mark/unmark transactions as ignored. id_to_ignored: {id: 0|1|bool}."""
    with _conn() as c:
        for tid, flag in id_to_ignored.items():
            c.execute("UPDATE transactions SET ignored=? WHERE id=?", (1 if flag else 0, tid))


def available_months():
    with _conn() as c:
        rows = c.execute(
            "SELECT DISTINCT substr(txn_date,1,7) m FROM transactions ORDER BY m DESC"
        ).fetchall()
    return [r["m"] for r in rows]


# ---------- budgets ----------
def set_budget(month, category, amount):
    with _conn() as c:
        c.execute(
            """INSERT INTO budgets (month, category, amount) VALUES (?,?,?)
               ON CONFLICT(month, category) DO UPDATE SET amount=excluded.amount""",
            (month, category, float(amount)),
        )


def delete_budget(month, category):
    """Remove a single category's budget line for a month (e.g. a fixed cost that shouldn't
    take discretionary budget). Pass month=None to remove it across all months."""
    with _conn() as c:
        if month is None:
            c.execute("DELETE FROM budgets WHERE category=?", (category,))
        else:
            c.execute("DELETE FROM budgets WHERE month=? AND category=?", (month, category))


def get_budgets(month):
    with _conn() as c:
        rows = c.execute("SELECT category, amount FROM budgets WHERE month=?", (month,)).fetchall()
    return {r["category"]: r["amount"] for r in rows}


def seed_month_from_previous(month):
    """If `month` has no budget rows yet, copy them from the most recent prior month
    (replicates the budget template — total, income, per-category — forward). Returns True if seeded."""
    with _conn() as c:
        if c.execute("SELECT 1 FROM budgets WHERE month=? LIMIT 1", (month,)).fetchone():
            return False
        prev = c.execute(
            "SELECT month FROM budgets WHERE month<? ORDER BY month DESC LIMIT 1", (month,)
        ).fetchone()
        if not prev:
            return False
        rows = c.execute(
            "SELECT category, amount FROM budgets WHERE month=?", (prev["month"],)
        ).fetchall()
        for r in rows:
            c.execute(
                "INSERT OR IGNORE INTO budgets (month, category, amount) VALUES (?,?,?)",
                (month, r["category"], r["amount"]),
            )
    return True


def latest_budget(category, upto_month):
    """Most recent budget amount for a category in any month <= upto_month (for carry-forward)."""
    with _conn() as c:
        row = c.execute(
            "SELECT amount FROM budgets WHERE category=? AND month<=? ORDER BY month DESC LIMIT 1",
            (category, upto_month),
        ).fetchone()
    return row["amount"] if row else None


# ---------- fixed expenses (month-scoped, carry forward) ----------
def add_fixed_expense(name, amount, category, month=None, recurring=True):
    """Add a fixed cost. `month`=the 'YYYY-MM' it belongs to (None keeps legacy global).
    recurring=True carries it forward into future months; False = only this month."""
    with _conn() as c:
        c.execute(
            "INSERT INTO fixed_expenses (name, amount, category, active, month, recurring) "
            "VALUES (?,?,?,1,?,?)",
            (name, float(amount), category, month, 1 if recurring else 0),
        )


def get_fixed_expenses(month=None):
    """Fixed costs for a month: that month's own entries plus any legacy global (NULL-month) ones.
    month=None returns every active fixed cost (used where the view isn't month-specific)."""
    with _conn() as c:
        if month is None:
            q, args = "SELECT * FROM fixed_expenses WHERE active=1 ORDER BY amount DESC", ()
        else:
            q = ("SELECT * FROM fixed_expenses WHERE active=1 AND (month IS NULL OR month=?) "
                 "ORDER BY amount DESC")
            args = (month,)
        return [dict(r) for r in c.execute(q, args).fetchall()]


def seed_fixed_from_previous(month):
    """If `month` has no fixed costs yet, copy the RECURRING ones from the most recent prior
    month that has them (carry-forward). 'Only this month' entries are not carried. Returns True if seeded."""
    with _conn() as c:
        if c.execute("SELECT 1 FROM fixed_expenses WHERE active=1 AND month=? LIMIT 1",
                     (month,)).fetchone():
            return False
        prev = c.execute(
            "SELECT month FROM fixed_expenses WHERE active=1 AND month IS NOT NULL AND month<? "
            "ORDER BY month DESC LIMIT 1", (month,)
        ).fetchone()
        if not prev:
            return False
        rows = c.execute(
            "SELECT name, amount, category FROM fixed_expenses "
            "WHERE active=1 AND month=? AND recurring=1", (prev["month"],)
        ).fetchall()
        for r in rows:
            c.execute(
                "INSERT INTO fixed_expenses (name, amount, category, active, month, recurring) "
                "VALUES (?,?,?,1,?,1)",
                (r["name"], r["amount"], r["category"], month),
            )
    return True


def update_fixed_expense(fid, name, amount, category):
    with _conn() as c:
        c.execute(
            "UPDATE fixed_expenses SET name=?, amount=?, category=? WHERE id=?",
            (name, float(amount), category, fid),
        )


def delete_fixed_expense(fid):
    with _conn() as c:
        c.execute("UPDATE fixed_expenses SET active=0 WHERE id=?", (fid,))


# ---------- learned merchant -> category rules ----------
def set_learned(merchant_key, category):
    if not merchant_key or not category:
        return
    with _conn() as c:
        c.execute(
            """INSERT INTO learned_categories (merchant_key, category, updated_at)
               VALUES (?,?,?)
               ON CONFLICT(merchant_key) DO UPDATE SET
                 category=excluded.category, updated_at=excluded.updated_at""",
            (merchant_key, category, datetime.utcnow().isoformat()),
        )


def get_learned_map():
    with _conn() as c:
        return {r["merchant_key"]: r["category"]
                for r in c.execute("SELECT merchant_key, category FROM learned_categories").fetchall()}


def learned_count():
    with _conn() as c:
        return c.execute("SELECT COUNT(*) n FROM learned_categories").fetchone()["n"]


# ---------- remembered statement-column mappings ----------
def save_import_mapping(signature, mapping):
    import json
    with _conn() as c:
        c.execute(
            """INSERT INTO import_mappings (signature, mapping, updated_at) VALUES (?,?,?)
               ON CONFLICT(signature) DO UPDATE SET mapping=excluded.mapping, updated_at=excluded.updated_at""",
            (signature, json.dumps(mapping), datetime.utcnow().isoformat()),
        )


def get_import_mapping(signature):
    import json
    with _conn() as c:
        r = c.execute("SELECT mapping FROM import_mappings WHERE signature=?", (signature,)).fetchone()
    return json.loads(r["mapping"]) if r else None


# ---------- custom (LLM/user-created) categories ----------
def add_custom_category(name):
    name = (name or "").strip()
    if not name:
        return
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO custom_categories (name, created_at) VALUES (?,?)",
                  (name, datetime.utcnow().isoformat()))


def get_custom_categories():
    with _conn() as c:
        return [r["name"] for r in c.execute("SELECT name FROM custom_categories ORDER BY name").fetchall()]


def delete_custom_category(name):
    """Remove a user/LLM-created category. Existing transactions keep their label (not re-categorised);
    this just takes it out of the custom list and dropdowns."""
    with _conn() as c:
        c.execute("DELETE FROM custom_categories WHERE name=?", (name,))


def hide_category(name):
    """Hide ANY category (built-in or custom) from budget/pickers. Existing transactions keep it."""
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO hidden_categories (name, created_at) VALUES (?,?)",
                  (name, datetime.utcnow().isoformat()))


def unhide_category(name):
    with _conn() as c:
        c.execute("DELETE FROM hidden_categories WHERE name=?", (name,))


def get_hidden_categories():
    with _conn() as c:
        return [r["name"] for r in c.execute("SELECT name FROM hidden_categories").fetchall()]


# ---------- Need / Want classification (for the Needs & Wants view) ----------
def set_category_kind(category, kind):
    """Classify a category as 'need' or 'want'. kind=None clears the classification."""
    if not category:
        return
    with _conn() as c:
        if kind in ("need", "want"):
            c.execute(
                """INSERT INTO category_kinds (category, kind, updated_at) VALUES (?,?,?)
                   ON CONFLICT(category) DO UPDATE SET kind=excluded.kind, updated_at=excluded.updated_at""",
                (category, kind, datetime.utcnow().isoformat()),
            )
        else:
            c.execute("DELETE FROM category_kinds WHERE category=?", (category,))


def get_category_kinds():
    """Returns {category: 'need'|'want'} for all classified categories."""
    with _conn() as c:
        return {r["category"]: r["kind"]
                for r in c.execute("SELECT category, kind FROM category_kinds").fetchall()}
