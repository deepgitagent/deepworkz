"""Personal Finance MVP — local-first budget tracker with CSV/PDF import and LLM help.

Run:  streamlit run app.py
"""
import io
import os
import calendar as _calendar
from datetime import date

import altair as alt
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from finance import db, ingest, recommend, recurring, email_sync, auth, insights, export
from finance.categorize import (
    CATEGORIES, categorize_transactions, merchant_key, recategorize_rules_only,
    effective_categories,
)
from finance.llm import have_llm

# Brand icon — used for the browser tab, login logo, and title bar
_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
_ICON_PATH = os.path.join(_ASSETS, "paisapilot-icon.png")
_FAVICON_PATH = os.path.join(_ASSETS, "paisapilot-favicon.png")
_PAGE_ICON = _FAVICON_PATH if os.path.exists(_FAVICON_PATH) else "🧭"

st.set_page_config(page_title="PaisaPilot", page_icon=_PAGE_ICON, layout="wide")

# Apple-style system UI font (San Francisco on macOS/iOS) + refined type rendering
st.markdown(
    """
    <style>
    html, body, [class*="css"], .stApp, .stMarkdown,
    [data-testid="stAppViewContainer"], [data-testid="stSidebar"] {
        font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display",
                     "SF Pro Text", "Helvetica Neue", "Segoe UI", sans-serif;
        -webkit-font-smoothing: antialiased;
        -moz-osx-font-smoothing: grayscale;
    }
    h1, h2, h3, h4, h5 {
        font-weight: 600;
        letter-spacing: -0.02em;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ===================== LOGIN GATE (per-profile, isolated data) =====================
_TAGLINE_HTML = (
    '<p style="color:#8a93a6; text-align:center; margin:4px 0 20px; font-size:1rem;">'
    "Your money, on autopilot.</p>"
)


def _render_login():
    mid = st.columns([1, 1.25, 1])[1]
    with mid:
        if os.path.exists(_ICON_PATH):
            _l, _c, _r = st.columns([1, 2, 1])
            _c.image(_ICON_PATH, use_container_width=True)
        else:
            st.markdown("<h1 style='text-align:center;'>🧭 PaisaPilot</h1>", unsafe_allow_html=True)
        st.markdown(_TAGLINE_HTML, unsafe_allow_html=True)
        profiles = auth.list_profiles()

        if profiles:
            with st.container(border=True):
                st.markdown("#### Sign in")
                # selectbox outside the form so switching profile updates the set-PIN vs sign-in branch
                slug = st.selectbox("Profile", list(profiles.keys()),
                                    format_func=lambda s: profiles[s]["name"], key="login_slug")
                if not auth.has_pin(slug):
                    st.info("First sign-in for this profile — set a PIN.")
                    with st.form("setpin_form", border=False):
                        pin = st.text_input("Set a PIN", type="password", key="setpin")
                        submitted = st.form_submit_button("Set PIN & sign in", type="primary",
                                                          use_container_width=True)
                    if submitted:  # fires on button click OR Enter in the PIN field
                        if pin:
                            auth.set_pin(slug, pin)
                            st.session_state.profile = slug
                            st.rerun()
                        else:
                            st.warning("Please enter a PIN.")
                else:
                    with st.form("signin_form", border=False):
                        pin = st.text_input("PIN", type="password", key="loginpin")
                        submitted = st.form_submit_button("Sign in", type="primary",
                                                          use_container_width=True)
                    if submitted:  # fires on button click OR Enter in the PIN field
                        if auth.verify(slug, pin):
                            st.session_state.profile = slug
                            st.rerun()
                        else:
                            st.error("Wrong PIN.")

        with st.container(border=True):
            with st.expander("➕ Create a new profile", expanded=not profiles):
                with st.form("create_form", border=False):
                    name = st.text_input("Name", key="newname", placeholder="e.g. Malini")
                    newpin = st.text_input("Choose a PIN", type="password", key="newpin")
                    created = st.form_submit_button("Create profile & sign in",
                                                    use_container_width=True)
                if created:  # fires on button click OR Enter in a field
                    if name and newpin:
                        new_slug = auth.create_profile(name, newpin)
                        if new_slug:
                            st.session_state.profile = new_slug
                            st.rerun()
                        else:
                            st.error("A profile with that name already exists.")
                    else:
                        st.warning("Please enter both a name and a PIN.")
        st.caption("<div style='text-align:center; color:#8a93a6;'>🔒 Each profile's data is private "
                   "and stored only on this device.</div>", unsafe_allow_html=True)


if "profile" not in st.session_state:
    _render_login()
    st.stop()

# Point the database at the signed-in profile's own file (full data isolation)
_profile = st.session_state.profile
db.set_active_db(auth.db_path_for(_profile))
db.init_db()

# Auto-apply the latest rule-based + learned categories on every load (free, no LLM).
_changes = recategorize_rules_only(db.get_transactions(), db.get_learned_map())
if _changes:
    db.set_categories_bulk(_changes)

# Use the dynamic category list (base + any LLM/user-created categories) across the UI.
CATEGORIES = effective_categories()

if os.path.exists(_ICON_PATH):
    # logo already contains the PaisaPilot wordmark — show it alone, no duplicate text
    st.image(_ICON_PATH, width=300)
    st.markdown(
        "<p style='color:#8a93a6; margin:-1.2rem 0 0.6rem 0.3rem; font-size:0.9rem;'>"
        "Your money, on autopilot.</p>",
        unsafe_allow_html=True,
    )
else:
    st.title("🧭 PaisaPilot")
    st.caption("Your money, on autopilot.")
_pname = auth.list_profiles().get(_profile, {}).get("name", _profile)
_sb1, _sb2 = st.sidebar.columns([2, 1])
_sb1.caption(f"👤 {_pname}")
if _sb2.button("Logout"):
    del st.session_state["profile"]
    st.rerun()

# ---- month selector (sidebar) ----
def _next_month(ym):
    y, m = map(int, ym.split("-"))
    return f"{y + (m // 12):04d}-{(m % 12) + 1:02d}"

this_month = date.today().strftime("%Y-%m")
# always offer the current and next month so you can pre-plan budgets before data arrives
months = sorted(set(db.available_months()) | {this_month, _next_month(this_month)}, reverse=True)
sel_month = st.sidebar.selectbox("Month", months, index=months.index(this_month))
db.seed_month_from_previous(sel_month)   # replicate the budget template into new/upcoming months
db.seed_fixed_from_previous(sel_month)   # carry recurring fixed costs forward into new months
st.sidebar.caption("LLM: " + ("✅ connected" if have_llm() else "⚠️ off (set ANTHROPIC_API_KEY)"))

tab_config, tab_upload, tab_budget, tab_nw, tab_dash, tab_draft, tab_reco = st.tabs(
    ["⚙️ Config", "📥 Import", "🎯 Budget & Fixed", "⚖️ Needs & Wants",
     "📊 Dashboard", "📝 Dashboard (draft)", "💡 Recommendations"]
)

# ===================== CONFIG — classify categories as Need / Want =====================
with tab_config:
    st.subheader("⚙️ Configuration — classify your categories")
    st.caption("Tag each budget and fixed-expense category as a **Need** or a **Want**. "
               "The **⚖️ Needs & Wants** tab then splits your spending using these tags. "
               "This is global — it applies to every month.")

    _kinds = db.get_category_kinds()

    # all categories that show up in Budget & Fixed: budgetable non-fixed cats + fixed cats
    _no_budget_cfg = {"Income", "Self Transfer", "Credit Card Payment"}
    _always_cfg = {"Gifts & Donations", "Travel", "Miscellaneous", "Ma-Miscellaneous", "Whey protein",
                   "Pet Expense", "Transport", "Personal Care", "Broadband"}
    _used_cfg = {t["category"] for t in db.get_transactions() if t.get("category")}
    _custom_cfg = set(db.get_custom_categories())
    _hidden_cfg = set(db.get_hidden_categories())
    _allbudgets_cfg = db.get_budgets(sel_month)
    _fixed_cats_cfg = sorted({f["category"] for f in db.get_fixed_expenses(sel_month) if f["category"]})
    _all_cats_cfg = list(CATEGORIES) + [c for c in _custom_cfg if c not in CATEGORIES]
    _budget_cats_cfg = sorted({
        c for c in _all_cats_cfg
        if c not in _no_budget_cfg and c not in _fixed_cats_cfg and c not in _hidden_cfg
        and (c in _used_cfg or c in _always_cfg or c in _custom_cfg or c in _allbudgets_cfg)
    })

    # ---------- Total monthly budget (same setting as Budget & Fixed) ----------
    st.markdown("#### 💰 Total monthly budget")

    def _eff_total_cfg():
        if "__TOTAL__" in _allbudgets_cfg:
            return float(_allbudgets_cfg["__TOTAL__"])
        prev = db.latest_budget("__TOTAL__", sel_month)
        return float(prev) if prev is not None else 0.0

    _tc1, _tc2 = st.columns([2, 1], vertical_alignment="bottom")
    _cfg_total = _tc1.number_input(f"Total monthly budget for {sel_month} (₹)", min_value=0.0,
                                   value=_eff_total_cfg(), step=1000.0, key=f"cfg_total_{sel_month}")
    if _tc2.button("Save total budget", key="cfg_save_total", use_container_width=True):
        db.set_budget(sel_month, "__TOTAL__", _cfg_total)
        st.success("Saved.")
    st.caption("Carries forward to future months. Same value shown in 🎯 Budget & Fixed.")

    # ---------- Manual monthly income (overrides the figure computed from credits) ----------
    st.markdown("#### 💵 Monthly income (take-home)")

    def _eff_income_cfg():
        if "__INCOME__" in _allbudgets_cfg:
            return float(_allbudgets_cfg["__INCOME__"])
        prev = db.latest_budget("__INCOME__", sel_month)
        return float(prev) if prev is not None else 0.0

    _ic1, _ic2 = st.columns([2, 1], vertical_alignment="bottom")
    _cfg_income = _ic1.number_input(f"Monthly income for {sel_month} (₹)", min_value=0.0,
                                    value=_eff_income_cfg(), step=1000.0, key=f"cfg_income_{sel_month}")
    _icb1, _icb2 = _ic2.columns(2)
    if _icb1.button("Save", key="cfg_save_income", use_container_width=True):
        db.set_budget(sel_month, "__INCOME__", _cfg_income)
        st.success("Saved.")
    if _icb2.button("Clear", key="cfg_clear_income", use_container_width=True):
        db.delete_budget(sel_month, "__INCOME__")
        st.success("Cleared — income will be computed from credits again.")
        st.rerun()
    st.caption("Overrides the income auto-computed from money-in transactions, so the 50/30/20 "
               "split and savings don't depend on credits being categorized perfectly. "
               "Leave 0 / Clear to use the computed figure.")

    st.divider()

    # ---------- Add / Remove a category (shared with Budget & Fixed) ----------
    with st.expander("➕ Add / 🗑 Remove a category"):
        st.caption("Categories added here also appear in Budget & Fixed. "
                   "Removing hides it everywhere and clears its Need/Want tag.")
        ca1, ca2 = st.columns(2)
        with ca1:
            _newcat = st.text_input("New category name", key="cfg_newcat")
            _newkind = st.radio("Classify the new category as", ["Need", "Want", "— decide later"],
                                horizontal=True, key="cfg_newkind")
            if st.button("➕ Add category", key="cfg_addcat"):
                if _newcat.strip():
                    nm = _newcat.strip()
                    db.add_custom_category(nm)
                    db.unhide_category(nm)
                    db.set_category_kind(nm, {"Need": "need", "Want": "want"}.get(_newkind))
                    st.success(f"Added “{nm}”.")
                    st.rerun()
                else:
                    st.warning("Enter a category name.")
        with ca2:
            _removable = sorted(set(_budget_cats_cfg) | set(_fixed_cats_cfg))
            if _removable:
                _rc = st.selectbox("Remove a category", _removable, key="cfg_rmcat")
                st.caption("Hides it from budget & pickers and clears its tag. "
                           "Existing transactions keep their label.")
                if st.button("🗑 Remove category", key="cfg_rmbtn"):
                    db.hide_category(_rc)
                    db.delete_custom_category(_rc)
                    db.delete_budget(None, _rc)
                    db.set_category_kind(_rc, None)   # clear its Need/Want tag
                    st.success(f"Removed “{_rc}”.")
                    st.rerun()
            else:
                st.caption("No categories to remove.")

    def _kind_row(cat, prefix):
        col1, col2 = st.columns([3, 3], vertical_alignment="center")
        col1.markdown(f"**{cat}**")
        cur = _kinds.get(cat)
        opts = ["Need", "Want", "— unset"]
        idx = {"need": 0, "want": 1}.get(cur, 2)
        pick = col2.radio(cat, opts, index=idx, horizontal=True,
                          key=f"{prefix}_kind_{cat}", label_visibility="collapsed")
        new = {"Need": "need", "Want": "want", "— unset": None}.get(pick)
        if new != cur:
            db.set_category_kind(cat, new)   # None clears the classification
            st.rerun()

    _unset = [c for c in (_budget_cats_cfg + _fixed_cats_cfg) if c not in _kinds]
    if _unset:
        st.info(f"⚠️ {len(_unset)} categories not yet classified: " + ", ".join(_unset))

    st.markdown("#### 🎯 Budget categories")
    if _budget_cats_cfg:
        for c in _budget_cats_cfg:
            _kind_row(c, "bud")
    else:
        st.caption("No budget categories yet.")

    st.divider()
    st.markdown("#### 📌 Fixed / recurring categories")
    if _fixed_cats_cfg:
        for c in _fixed_cats_cfg:
            _kind_row(c, "fix")
    else:
        st.caption("No fixed-expense categories yet.")

# ===================== IMPORT =====================
with tab_upload:
    with st.expander("⚡ Quick add — type it in plain English", expanded=False):
        st.caption("e.g. “₹500 lunch at Swiggy yesterday” · “paid 1200 to Pronto for cleaning” · "
                   "“got 2000 refund from Amazon”")
        nl = st.text_input("Describe the transaction", key="nl_add", label_visibility="collapsed",
                           placeholder="₹500 lunch at Swiggy yesterday")
        nl_card = st.checkbox("💳 This is a credit card charge", key="nl_card",
                              help="Count it toward the Credit Card outstanding on the Dashboard")
        nl_bank = st.radio("Which card?", ["ICICI", "HDFC"], horizontal=True, key="nl_bank") \
            if nl_card else None
        if st.button("Add transaction", key="nl_btn"):
            if not have_llm():
                st.warning("Needs ANTHROPIC_API_KEY to parse the text.")
            elif nl:
                try:
                    _acct = f"{nl_bank} Credit Card" if nl_card else "manual"
                    t = ingest.parse_nl_transaction(nl, account=_acct)
                    if t:
                        categorize_transactions([t], learned=db.get_learned_map())
                        new_ids = db.insert_transactions([t])
                        if new_ids:
                            st.session_state.setdefault("new_txn_ids", set()).update(new_ids)
                            st.success(f"Added: {t['txn_date']} · ₹{t['amount']:,.0f} · "
                                       f"{t['category']} · {t['description']}")
                            st.rerun()
                        else:
                            st.info("Looks like a duplicate — already recorded.")
                    else:
                        st.error("Couldn't parse that — try including an amount and what it was for.")
                except Exception as e:
                    st.error(f"Parse failed: {e}")

    st.subheader("Import a statement")
    account = st.text_input("Account label (e.g. 'HDFC Savings', 'Amex Card')", value="")
    up = st.file_uploader("Drag & drop your statement here, or browse (CSV, XLS, XLSX, or PDF)",
                          type=["csv", "xls", "xlsx", "pdf"])

    is_pdf = bool(up) and up.name.lower().endswith(".pdf")

    if up and not is_pdf:
        skiprows = st.number_input(
            "Manual: header rows to skip (only if auto-detect gets it wrong)",
            min_value=0, max_value=50, value=0, step=1,
        )
        try:
            df = ingest.load_statement_table(up.getvalue(), skiprows=int(skiprows))
        except Exception as e:
            st.error(f"Couldn't read the file: {e}")
            st.stop()
        df = df.dropna(axis=1, how="all")  # drop fully-empty columns
        cols = list(df.columns)

        import hashlib
        sig = hashlib.sha1("||".join(map(str, cols)).encode()).hexdigest()
        saved = db.get_import_mapping(sig)

        def _do_import(mapping):
            txns, skipped = ingest.normalize_csv(df, mapping, account=account or None, source_file=up.name)
            if not txns:
                st.error("No valid rows parsed. Check your column mapping.")
                return
            db.save_import_mapping(sig, mapping)   # remember for next time
            with st.spinner("Categorizing…"):
                categorize_transactions(txns, learned=db.get_learned_map())
            new_ids = db.insert_transactions(txns)
            st.session_state.setdefault("new_txn_ids", set()).update(new_ids)
            st.success(f"Imported {len(new_ids)} new transactions "
                       f"({len(txns) - len(new_ids)} duplicates, {skipped} skipped).")

        def _mapping_ui(s):
            s = s or {}

            def _idx(val, default=0):
                return cols.index(val) if val in cols else default

            c1, c2 = st.columns(2)
            date_col = c1.selectbox("Date column", cols, index=_idx(s.get("date_col")), key=f"mp_date_{sig}")
            desc_col = c2.selectbox("Description column", cols,
                                    index=_idx(s.get("desc_col"), min(1, len(cols) - 1)), key=f"mp_desc_{sig}")
            mode_opts = ["Single signed column", "Separate debit / credit columns"]
            mode_idx = 0 if s.get("amount_mode") == "signed" else (1 if s.get("amount_mode") == "split" else 0)
            mode = st.radio("Amount format", mode_opts, index=mode_idx, key=f"mp_mode_{sig}")
            m = {"date_col": date_col, "desc_col": desc_col}
            if mode == "Single signed column":
                m["amount_mode"] = "signed"
                m["amount_col"] = st.selectbox("Amount column", cols, index=_idx(s.get("amount_col")), key=f"mp_amt_{sig}")
                m["expense_is_negative"] = st.checkbox("Expenses are negative numbers",
                                                       value=s.get("expense_is_negative", True), key=f"mp_neg_{sig}")
            else:
                m["amount_mode"] = "split"
                m["debit_col"] = st.selectbox("Debit (money out) column", cols, index=_idx(s.get("debit_col")), key=f"mp_deb_{sig}")
                m["credit_col"] = st.selectbox("Credit (money in) column", cols, index=_idx(s.get("credit_col")), key=f"mp_cred_{sig}")
            return m

        auto_key = f"autoimp::{up.name}::{sig}"
        if saved and not st.session_state.get(auto_key):
            # Recognized format — import automatically, no manual step needed
            st.session_state[auto_key] = True
            st.success("✅ Recognized this statement format — imported automatically with your saved column mapping.")
            _do_import(saved)
            with st.expander("Preview / adjust column mapping (optional)"):
                st.dataframe(df.head(10), use_container_width=True)
                m = _mapping_ui(saved)
                if st.button("Re-import with this mapping"):
                    _do_import(m)
        else:
            # First time for this format (or already auto-imported) — show the mapping once
            st.caption("The transaction-table header is auto-detected (bank summary rows skipped). "
                       "Map the columns once — it'll be remembered for next time.")
            st.write("Detected table (first 15 rows):")
            st.dataframe(df.head(15), use_container_width=True)
            m = _mapping_ui(saved or {})
            if st.button("Parse & import CSV", type="primary"):
                _do_import(m)

    elif is_pdf:
        if not have_llm():
            st.warning("PDF import needs ANTHROPIC_API_KEY set. Use CSV, or add the key and reload.")
        elif st.button("Extract & import PDF", type="primary"):
            with st.spinner("Reading PDF and extracting transactions…"):
                text = ingest.extract_pdf_text(io.BytesIO(up.getvalue()))
                txns = ingest.pdf_to_transactions(text, account=account or None, source_file=up.name)
                if txns:
                    categorize_transactions(txns, learned=db.get_learned_map())
            if not txns:
                st.error("Couldn't extract transactions from this PDF.")
            else:
                new_ids = db.insert_transactions(txns)
                st.session_state.setdefault("new_txn_ids", set()).update(new_ids)
                st.success(f"Imported {len(new_ids)} new transactions ({len(txns) - len(new_ids)} duplicates).")

    st.divider()
    # Checkbox (not st.expander) so the section stays open while you enter the date inputs —
    # an expander re-collapses to its default on every rerun a widget inside it triggers.
    if st.checkbox("📧 Sync from bank emails (Yahoo / IMAP)", key="show_email_sync"):
        if not email_sync.have_email_config():
            st.info("Add YAHOO_EMAIL, YAHOO_APP_PASSWORD and BANK_SENDERS to your .env to enable "
                    "email sync (use a Yahoo *app password*, not your login password).")
        elif not have_llm():
            st.warning("Email sync needs ANTHROPIC_API_KEY to read the alert emails.")
        else:
            _y, _m = map(int, sel_month.split("-"))
            d1, d2, d3 = st.columns(3)
            date_from = d1.date_input("From", value=date(_y, _m, 1), key="email_from")
            date_to = d2.date_input("To", value=date.today(), key="email_to")
            acct = d3.text_input("Account label", value="Savings", key="email_acct")
            if st.button("📧 Sync now from email"):
                with st.spinner("Reading bank emails…"):
                    try:
                        since_days = max(1, (date.today() - date_from).days + 1)
                        emails = email_sync.fetch_bank_emails(since_days=since_days)
                        txns = email_sync.emails_to_transactions(emails, account=acct or None)
                        # keep only transactions within the chosen date window
                        txns = [t for t in txns
                                if date_from.isoformat() <= t["txn_date"] <= date_to.isoformat()]
                        if txns:
                            categorize_transactions(txns, learned=db.get_learned_map())
                            new_ids = db.insert_transactions(txns)
                            st.session_state.setdefault("new_txn_ids", set()).update(new_ids)
                            st.success(f"Scanned {len(emails)} emails · imported {len(new_ids)} new "
                                       f"in {date_from} … {date_to} ({len(txns) - len(new_ids)} duplicates).")
                            st.rerun()
                        else:
                            st.info(f"Scanned {len(emails)} emails — no new transactions in "
                                    f"{date_from} … {date_to}.")
                    except Exception as e:
                        st.error(f"Email sync failed: {e}")

    st.divider()
    rc1, rc2 = st.columns([3, 1])
    rc1.caption("Re-apply the latest rules (MF detection, UPI merchant parsing, your learned rules, "
                "and the LLM if connected) to ALL previously-imported transactions.")
    if rc2.button("🔄 Re-categorize all"):
        allt = db.get_transactions()
        to_recat = [t for t in allt if not t.get("manual")]   # never touch manual edits
        if to_recat:
            with st.spinner("Re-categorizing…"):
                categorize_transactions(to_recat, learned=db.get_learned_map())
                db.set_categories_bulk({int(t["id"]): t["category"] for t in to_recat})
            locked = len(allt) - len(to_recat)
            st.success(f"Re-categorized {len(to_recat)} transactions. "
                       f"{locked} manually-edited kept as-is.")
            st.rerun()
        else:
            st.info("Nothing to re-categorize (all transactions are manually locked, or none exist).")

    st.caption(f"Transactions in **{sel_month}**")
    st.markdown("**➕ Add a new category** — then pick it from the category dropdown in the table below")
    ac1, ac2 = st.columns([4, 1])
    nc = ac1.text_input("new category", key="newcat", label_visibility="collapsed",
                        placeholder="e.g. Gifts, Fitness, Donations")
    if ac2.button("Add", key="addcat", use_container_width=True):
        if nc and nc.strip():
            db.add_custom_category(nc.strip())
            st.success(f"Added '{nc.strip()}'. It's now in the category dropdown below.")
            st.rerun()
        else:
            st.warning("Enter a category name.")

    rows = db.get_transactions(month=sel_month)
    if rows:
        new_ids = st.session_state.get("new_txn_ids", set())
        new_here = sum(1 for t in rows if int(t["id"]) in new_ids)
        if new_here:
            nc1, nc2 = st.columns([4, 1])
            nc1.caption(f"🔴 {new_here} newly added this month (from your last import / email sync) — "
                        "shown first, marked red.")
            if nc2.button("Clear 🔴 markers"):
                st.session_state["new_txn_ids"] = set()
                st.rerun()

        edf = pd.DataFrame(rows)[["id", "txn_date", "description", "amount",
                                  "direction", "category", "account", "ignored"]]
        edf["ignored"] = edf["ignored"].fillna(0).astype(bool)
        edf["split"] = False
        edf.insert(0, "new", edf["id"].apply(lambda i: "🔴" if int(i) in new_ids else ""))
        # float newly-added rows to the top so they're easy to spot
        edf["_isnew"] = edf["new"] != ""
        edf = (edf.sort_values(["_isnew", "txn_date"], ascending=[False, False])
                  .drop(columns="_isnew").reset_index(drop=True))
        edited = st.data_editor(
            edf, hide_index=True, use_container_width=True,
            column_config={"new": st.column_config.TextColumn(
                               "🆕", help="Red dot = newly added in your last import / email sync", width="small"),
                           "category": st.column_config.SelectboxColumn("category", options=CATEGORIES),
                           "ignored": st.column_config.CheckboxColumn(
                               "ignore", help="Exclude this transaction from all spend/income/dashboard totals"),
                           "split": st.column_config.CheckboxColumn(
                               "✂️", help="Tick to split THIS transaction into multiple categories", width="small"),
                           "id": None},
            disabled=["new", "txn_date", "description", "amount", "direction", "account"],
            key="txn_editor",
        )
        if st.button("Save category edits"):
            orig = {int(t["id"]): t["category"] for t in rows}
            orig_ign = {int(t["id"]): bool(t.get("ignored")) for t in rows}
            changed = {int(r.id): r.category for r in edited.itertuples()
                       if orig.get(int(r.id)) != r.category}
            ign_changed = {int(r.id): bool(r.ignored) for r in edited.itertuples()
                           if orig_ign.get(int(r.id)) != bool(r.ignored)}
            if changed or ign_changed:
                learned_n = 0
                if changed:
                    # lock manual edits so auto-recategorize never overwrites them
                    db.set_categories_bulk(changed, manual=True)
                    # also learn merchant -> category where a merchant signature exists
                    for tid, cat in changed.items():
                        if cat and cat != "Miscellaneous":
                            desc = next((t["description"] for t in rows if int(t["id"]) == tid), "")
                            key = merchant_key(desc)
                            if key:
                                db.set_learned(key, cat)
                                learned_n += 1
                if ign_changed:
                    db.set_ignored_bulk(ign_changed)
                msg = []
                if changed:
                    msg.append(f"{len(changed)} category edit(s) — locked so they won't revert; "
                               f"learned {learned_n} merchant rule(s)")
                if ign_changed:
                    n_ig = sum(1 for v in ign_changed.values() if v)
                    n_un = len(ign_changed) - n_ig
                    msg.append(f"{n_ig} ignored, {n_un} un-ignored")
                st.success("Saved " + "; ".join(msg) + ".")
                st.rerun()
            else:
                st.info("No changes to save.")
        st.caption(f"📚 {db.learned_count()} learned merchant rules so far.")

        # ---------- Split a transaction into multiple categories ----------
        # Driven by the per-row ✂️ checkbox in the editor above — tick the row you want to split.
        checked_ids = [int(r.id) for r in edited.itertuples() if getattr(r, "split", False)]
        by_id = {int(t["id"]): t for t in rows}
        if checked_ids:
            st.markdown("#### ✂️ Split transaction")
            if len(checked_ids) > 1:
                st.warning("Tick the ✂️ box on just ONE row to split it.")
            else:
                src = by_id[checked_ids[0]]
                if src.get("ignored"):
                    st.info("This transaction is ignored/already split — un-ignore it first to split.")
                else:
                    st.caption(f"Splitting #{src['id']} · {src['txn_date']} · ₹{src['amount']:,.2f} · "
                               f"{(src['description'] or '')[:60]}")
                    cats = effective_categories()
                    NEWOPT = "➕ New category…"
                    nparts = int(st.number_input("Number of parts", min_value=2, max_value=6,
                                                 value=2, step=1, key="split_nparts"))
                    parts, running = [], 0.0
                    for i in range(nparts):
                        pc1, pc2 = st.columns([1, 2])
                        amt = pc1.number_input(f"Amount {i + 1}", min_value=0.0, step=50.0,
                                               value=0.0, key=f"split_amt_{src['id']}_{i}")
                        choice = pc2.selectbox(f"Category {i + 1}", cats + [NEWOPT],
                                               key=f"split_cat_{src['id']}_{i}")
                        if choice == NEWOPT:
                            choice = pc2.text_input(f"New category name {i + 1}",
                                                    key=f"split_newcat_{src['id']}_{i}").strip()
                        parts.append({"amount": amt, "category": choice})
                        running += amt
                    target = round(float(src["amount"]), 2)
                    diff = round(target - running, 2)
                    if abs(diff) < 0.01:
                        st.success(f"Parts total ₹{running:,.2f} = original ₹{target:,.2f} ✓")
                    else:
                        st.warning(f"Parts total ₹{running:,.2f} · original ₹{target:,.2f} · "
                                   f"remaining ₹{diff:,.2f}")
                    if st.button("✂️ Split this transaction", key="split_btn"):
                        clean = [{"amount": p["amount"], "category": (p["category"] or "").strip()}
                                 for p in parts]
                        if any(not p["category"] for p in clean):
                            st.error("Every part needs a category.")
                        else:
                            try:
                                for p in clean:            # persist any newly-typed categories
                                    if p["category"] not in cats:
                                        db.add_custom_category(p["category"])
                                child_ids = db.split_transaction(int(src["id"]), clean)
                                st.session_state.setdefault("new_txn_ids", set()).update(child_ids)
                                st.session_state.pop("txn_editor", None)  # reset ✂️ ticks
                                st.success(f"Split into {len(child_ids)} transactions — the original is "
                                           "hidden from totals (kept to avoid re-import).")
                                st.rerun()
                            except ValueError as e:
                                st.error(str(e))
    else:
        st.info("No transactions for this month yet. Import a statement above.")

# ===================== BUDGET & FIXED =====================
with tab_budget:
    st.subheader(f"Budget for {sel_month}")
    budgets = db.get_budgets(sel_month)
    fixed = db.get_fixed_expenses(sel_month)
    fixed_total = sum(f["amount"] for f in fixed)
    fixed_cats = {f["category"] for f in fixed}

    # carry the template forward: default to this month's value, else the most recent prior month
    def _eff(key):
        if key in budgets:
            return float(budgets[key])
        prev = db.latest_budget(key, sel_month)
        return float(prev) if prev is not None else 0.0

    total = st.number_input("Total monthly budget (₹)", min_value=0.0,
                            value=_eff("__TOTAL__"), step=1000.0, key=f"total_{sel_month}")
    if st.button("Save budget"):
        db.set_budget(sel_month, "__TOTAL__", total)
        st.success("Saved.")

    st.markdown("**Per-category budgets (optional)**")
    remaining = total - fixed_total
    st.markdown(f"**Budget to allocate across non-fixed categories: ₹{remaining:,.0f}**")
    st.caption("Non-fixed categories you've used or budgeted, plus any you add below.")

    _no_budget = {"Income", "Self Transfer", "Credit Card Payment"}
    always = {"Gifts & Donations", "Travel", "Miscellaneous", "Ma-Miscellaneous", "Whey protein",
              "Pet Expense", "Transport", "Personal Care", "Broadband"}
    used = {t["category"] for t in db.get_transactions() if t.get("category")}
    _custom = set(db.get_custom_categories())
    _hidden = set(db.get_hidden_categories())
    all_cats = list(CATEGORIES) + [c for c in _custom if c not in CATEGORIES]
    show_cats = [c for c in all_cats
                 if c not in _no_budget and c not in fixed_cats and c not in _hidden
                 and (c in used or c in always or c in _custom or c in budgets)]

    # ---------- Add / Remove a budget category ----------
    with st.expander("➕ Add / 🗑 Remove a budget category"):
        ac1, ac2 = st.columns(2)
        with ac1:
            newc = st.text_input("New category name", key=f"newbcat_{sel_month}")
            if st.button("➕ Add category", key=f"addbcat_{sel_month}"):
                if newc.strip():
                    db.add_custom_category(newc.strip())
                    db.unhide_category(newc.strip())   # re-adding un-hides a hidden one
                    st.success(f"Added “{newc.strip()}”.")
                    st.rerun()
                else:
                    st.warning("Enter a category name.")
        with ac2:
            if show_cats:
                rc = st.selectbox("Remove a category", show_cats, key=f"rmbcat_{sel_month}")
                st.caption("Hides it from the budget & pickers. Existing transactions keep their label.")
                if st.button("🗑 Remove category", key=f"rmbtn_{sel_month}"):
                    db.hide_category(rc)              # works for built-in OR custom
                    db.delete_custom_category(rc)     # also drop it if it was custom
                    db.delete_budget(None, rc)        # clear its budget line
                    st.success(f"Removed “{rc}”.")
                    st.rerun()
            else:
                st.caption("No categories to remove.")

    allocated = 0.0
    cc = st.columns(3)
    for i, cat in enumerate(show_cats):
        val = cc[i % 3].number_input(cat, min_value=0.0, value=_eff(cat), step=500.0,
                                     key=f"b_{sel_month}_{cat}")
        allocated += val
        if val != budgets.get(cat, 0.0):
            db.set_budget(sel_month, cat, val)

    st.markdown(f"**Total allocated to non-fixed categories: ₹{allocated:,.0f}**")
    diff = remaining - allocated
    if diff >= 0:
        st.markdown(f"**Excess (unallocated): :green[₹{diff:,.0f}]**")
    else:
        st.markdown(f"**Deficit (over-allocated): :red[₹{-diff:,.0f}]**")

    st.divider()
    st.subheader(f"Fixed / recurring expenses — {sel_month}")
    st.caption("Recurring costs carry forward to future months automatically. "
               "Adding here affects this month onward — never a past month.")
    with st.form("fixed_form", clear_on_submit=True):
        f1, f2, f3 = st.columns([2, 1, 1])
        fname = f1.text_input("Name (e.g. Rent, SIP, Netflix)")
        famt = f2.number_input("Amount (₹)", min_value=0.0, step=500.0)
        fcat = f3.selectbox("Category", CATEGORIES)
        fscope = st.radio("Apply to", ["Every month (carry forward)", f"Only {sel_month}"],
                          horizontal=True, key="fx_scope")
        if st.form_submit_button("Add") and fname and famt:
            _recurring = fscope.startswith("Every month")
            db.add_fixed_expense(fname, famt, fcat, month=sel_month, recurring=_recurring)
            st.success(f"Added {fname} ({'recurring' if _recurring else 'this month only'}).")
            st.rerun()
    fixed = db.get_fixed_expenses(sel_month)
    if fixed:
        st.caption("Edit any value and click Save, or Remove to delete.")
        hc1, hc2, hc3, _ = st.columns([3, 2, 2, 1])
        hc1.caption("Name"); hc2.caption("Amount"); hc3.caption("Category")
        edits = {}
        for f in fixed:
            c1, c2, c3, c4 = st.columns([3, 2, 2, 1])
            name = c1.text_input("Name", value=f["name"], key=f"fx_name_{f['id']}",
                                 label_visibility="collapsed")
            amt = c2.number_input("Amount", value=float(f["amount"]), min_value=0.0, step=500.0,
                                  key=f"fx_amt_{f['id']}", label_visibility="collapsed")
            cat_idx = CATEGORIES.index(f["category"]) if f["category"] in CATEGORIES else len(CATEGORIES) - 1
            cat = c3.selectbox("Category", CATEGORIES, index=cat_idx,
                               key=f"fx_cat_{f['id']}", label_visibility="collapsed")
            edits[f["id"]] = (name, amt, cat)
            if c4.button("Remove", key=f"del_fixed_{f['id']}"):
                db.delete_fixed_expense(f["id"])
                st.success(f"Removed {f['name']}.")
                st.rerun()
        if st.button("Save fixed expenses"):
            for fid, (n, a, ct) in edits.items():
                db.update_fixed_expense(fid, n, a, ct)
            st.success("Fixed expenses updated.")
            st.rerun()
        st.markdown(f"### **Fixed cost per month: ₹{sum(a for _, (n, a, ct) in edits.items()):,.0f}**")

    st.divider()
    st.subheader("🔁 Suggested recurring expenses")
    st.caption("Auto-detected from your history — merchants that recur ~monthly with a stable amount.")
    all_txns = db.get_transactions()
    existing_names = [f["name"] for f in db.get_fixed_expenses(sel_month)]
    suggestions = recurring.detect_recurring(all_txns, min_months=2, existing_names=existing_names)
    if not suggestions:
        st.info("Nothing yet — import at least 2 months of statements to detect recurring expenses.")
    else:
        for s in suggestions:
            c1, c2, c3, c4 = st.columns([3, 2, 2, 1])
            c1.markdown(f"**{s['name']}** · {s['category']}")
            c2.write(f"~₹{s['amount']:,.0f}/mo")
            c3.write(f"{s['months']} months · {s['count']}×")
            if c4.button("Add", key=f"rec_{s['key']}"):
                db.add_fixed_expense(s["name"], s["amount"], s["category"],
                                     month=sel_month, recurring=True)
                st.success(f"Added {s['name']} as a fixed expense.")
                st.rerun()

# ===================== NEEDS & WANTS =====================
with tab_nw:
    st.subheader(f"⚖️ Needs & Wants — {sel_month}")
    kinds = db.get_category_kinds()
    if not kinds:
        st.info("No categories classified yet. Open the **⚙️ Config** tab, tag each category "
                "as a **Need** or a **Want**, then come back here.")
    else:
        nw_txns = db.get_transactions(month=sel_month)
        nw_budgets = db.get_budgets(sel_month)
        nw_fixed = db.get_fixed_expenses(sel_month)
        nw_summary = recommend.monthly_summary(nw_txns, nw_budgets, nw_fixed)
        spent_by_cat = {r["category"]: r["spent"] for r in nw_summary["by_category"]}

        # categories to show = anything with spend this month, a budget line, or a classification
        cats_all = (set(spent_by_cat)
                    | {k for k in nw_budgets if not k.startswith("__")}
                    | set(kinds))
        needs = sorted(c for c in cats_all if kinds.get(c) == "need")
        wants = sorted(c for c in cats_all if kinds.get(c) == "want")
        unclassified = sorted(c for c in cats_all
                              if c not in kinds and spent_by_cat.get(c, 0) > 0)

        need_spend = sum(spent_by_cat.get(c, 0.0) for c in needs)
        want_spend = sum(spent_by_cat.get(c, 0.0) for c in wants)
        uncl_spend = sum(spent_by_cat.get(c, 0.0) for c in unclassified)
        tot = need_spend + want_spend + uncl_spend

        # effective per-category budget (carry forward from the most recent prior month)
        def _eff_budget(c):
            if c in nw_budgets:
                return float(nw_budgets[c])
            p = db.latest_budget(c, sel_month)
            return float(p) if p is not None else 0.0

        need_budget = sum(_eff_budget(c) for c in needs)
        want_budget = sum(_eff_budget(c) for c in wants)

        # --- Totals on top: Budget · Spent · Left for each bucket ---
        ncol, wcol = st.columns(2)
        with ncol:
            st.markdown("#### ✅ Needs")
            a, b, d = st.columns(3)
            a.metric("Budget", f"₹{need_budget:,.0f}")
            b.metric("Spent", f"₹{need_spend:,.0f}")
            _nl = need_budget - need_spend
            d.metric("Left", f"₹{_nl:,.0f}", delta="Under" if _nl >= 0 else "Over",
                     delta_color="normal" if _nl >= 0 else "inverse")
        with wcol:
            st.markdown("#### 🛍️ Wants")
            a, b, d = st.columns(3)
            a.metric("Budget", f"₹{want_budget:,.0f}")
            b.metric("Spent", f"₹{want_spend:,.0f}")
            _wl = want_budget - want_spend
            d.metric("Left", f"₹{_wl:,.0f}", delta="Under" if _wl >= 0 else "Over",
                     delta_color="normal" if _wl >= 0 else "inverse")
        _share = (f"Spend split — Needs {need_spend / tot * 100:.0f}% · "
                  f"Wants {want_spend / tot * 100:.0f}%"
                  f"{f' · Unclassified ₹{uncl_spend:,.0f}' if uncl_spend else ''}") if tot else ""
        st.caption((_share + "  ·  " if _share else "")
                   + "Rule-of-thumb: ~50% Needs · ~30% Wants · ~20% savings.")

        def _nw_section(title, cat_list):
            st.markdown(f"### {title}")
            if not cat_list:
                st.caption("Nothing classified here yet.")
                return
            h1, h2, h3, h4 = st.columns([3, 2, 2, 2])
            h1.caption("Category"); h2.caption("Budget ₹"); h3.caption("Spent ₹"); h4.caption("Left ₹")
            sec_budget = sec_spent = 0.0
            for c in cat_list:
                r1, r2, r3, r4 = st.columns([3, 2, 2, 2], vertical_alignment="center")
                r1.markdown(f"**{c}**")
                # carry forward: default to this month's value, else the most recent prior month
                if c in nw_budgets:
                    bval = float(nw_budgets[c])
                else:
                    _prevb = db.latest_budget(c, sel_month)
                    bval = float(_prevb) if _prevb is not None else 0.0
                newb = r2.number_input(c, min_value=0.0, value=bval, step=500.0,
                                       key=f"nw_b_{sel_month}_{c}", label_visibility="collapsed")
                # persist whenever it differs from what's actually stored for this month
                # (this also writes the carried-forward value into the new month)
                if newb != float(nw_budgets.get(c, 0.0)):
                    db.set_budget(sel_month, c, newb)
                sp = spent_by_cat.get(c, 0.0)
                r3.markdown(f"₹{sp:,.0f}")
                left = newb - sp
                r4.markdown(f":green[₹{left:,.0f}]" if left >= 0 else f":red[₹{left:,.0f}]")
                sec_budget += newb; sec_spent += sp
            st.markdown(f"**Subtotal — Budget ₹{sec_budget:,.0f} · Spent ₹{sec_spent:,.0f}**")

        _nw_section("✅ Needs", needs)
        st.divider()
        _nw_section("🛍️ Wants", wants)
        if unclassified:
            st.divider()
            st.warning("These categories have spend but aren't classified — "
                       "tag them in the **⚙️ Config** tab: " + ", ".join(unclassified))

# ===================== DASHBOARD =====================
with tab_dash:
    st.subheader(f"Dashboard — {sel_month}")
    txns = db.get_transactions(month=sel_month)
    budgets = db.get_budgets(sel_month)
    fixed = db.get_fixed_expenses(sel_month)
    if not txns:
        st.info("No data for this month.")
    else:
        summary = recommend.monthly_summary(txns, budgets, fixed)
        monthly_budget = summary["total_budget"]
        diff = (monthly_budget - summary["total_spend"]) if monthly_budget else None
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Monthly Budget", f"₹{monthly_budget:,.0f}" if monthly_budget else "—")
        m2.metric("Spend", f"₹{summary['total_spend']:,.0f}", help="Excludes investments")
        if diff is not None:
            m3.metric("Budget left", f"₹{diff:,.0f}",
                      delta="Excess" if diff >= 0 else "Deficit",
                      delta_color="normal" if diff >= 0 else "inverse")
        else:
            m3.metric("Budget left", "—")
        m4.metric("Invested", f"₹{summary['invested']:,.0f}", help="Mutual funds, SIPs — saved, not spent")

        # budget-used progress line (same as the draft dashboard)
        if monthly_budget and monthly_budget > 0:
            _dash_used = summary["total_spend"] / monthly_budget
            st.progress(min(_dash_used, 1.0),
                        text=f"Budget used — ₹{summary['total_spend']:,.0f} of ₹{monthly_budget:,.0f} "
                             f"({_dash_used * 100:.0f}%)")
            if _dash_used > 1:
                st.caption(f":red[⚠️ ₹{summary['total_spend'] - monthly_budget:,.0f} over budget]")
        _dash_income = summary.get("income") or summary.get("cash_in") or 0.0
        if _dash_income:
            st.caption(f"Income ₹{_dash_income:,.0f} · Invested ₹{summary['invested']:,.0f}")
        if summary.get("self_transfer"):
            st.caption(f"↔️ Self-transfers & card bill payments (ignored, not spend): "
                       f"₹{summary['self_transfer']:,.0f}")

        # --- Credit-card outstanding per card (running balance: charges − payments, floored at 0) ---
        cc = recommend.credit_card_outstanding(db.get_transactions())
        _ICICI_PAY = ("https://retailnetbanking.icici.bank.in/login-page"
                      "?utm_source=website&utm_medium=onelink&utm_campaign=home_home_na")
        _PAY_LINK = {"ICICI": _ICICI_PAY}
        st.markdown("💳 **Credit Card outstanding**")
        # all cards on one line, e.g. "ICICI: ₹1,475 due   ·   HDFC: ₹590 due"
        _parts = []
        for card in cc["by_card"]:
            _out = card["outstanding"]
            if _out > 0:
                _parts.append(f"**{card['card']}:** :red[₹{_out:,.0f} due]")
            else:
                _parts.append(f"**{card['card']}:** :green[₹0 — nothing due]")
        ccl, ccr, _ccsp = st.columns([3, 1, 2], vertical_alignment="center")
        ccl.markdown("&nbsp;&nbsp;" + "&nbsp;&nbsp;·&nbsp;&nbsp;".join(_parts))
        if any(_PAY_LINK.get(c["card"]) for c in cc["by_card"]):   # Pay Now for ICICI
            ccr.link_button("💸 Pay Now (ICICI)", _ICICI_PAY, use_container_width=True)
        _cc_total = cc["total"]
        if _cc_total > 0:
            st.markdown(f"**Total outstanding (all cards): :red[₹{_cc_total:,.0f} due]**")
        else:
            st.markdown("**Total outstanding (all cards): :green[₹0 — nothing due]**")
        st.caption("Per-card running balance (charges minus payments; partial payments reduce it; "
                   "floored at ₹0).")

        # month-on-month expenses trend (computed once; reused by the chart and the exports)
        trend = []
        for m in sorted(db.available_months()):
            ms = recommend.monthly_summary(db.get_transactions(month=m), db.get_budgets(m), fixed)
            trend.append({"month": m, "spend": ms["total_spend"]})

        # --- Downloads (XLSX + PDF of this month's dashboard) ---
        dl1, dl2, _dlsp = st.columns([1, 1, 3])
        dl1.download_button(
            "⬇️ Download XLSX",
            data=export.dashboard_xlsx(summary, summary["by_category"], trend, sel_month),
            file_name=f"paisapilot_{_profile}_{sel_month}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True)
        dl2.download_button(
            "⬇️ Download PDF",
            data=export.dashboard_pdf(summary, summary["by_category"], trend, sel_month, profile=_pname),
            file_name=f"paisapilot_{_profile}_{sel_month}.pdf",
            mime="application/pdf",
            use_container_width=True)

        # --- Month-end forecast (current month only) ---
        # Pace only variable day-to-day spend; fixed monthly costs AND large one-off purchases
        # are added once (not extrapolated across the month).
        fc = insights.month_end_forecast(summary["total_spend"], sel_month, monthly_budget,
                                         txns=txns, fixed_expenses=fixed)
        if fc:
            msg = (f"📈 **Month-end forecast:** at this pace (day {fc['days_elapsed']}/"
                   f"{fc['days_in_month']}), projected spend **₹{fc['projected']:,.0f}**")
            if fc["over_budget"] is not None:
                if fc["over_budget"] > 0:
                    msg += f" — :red[₹{fc['over_budget']:,.0f} over budget]"
                else:
                    msg += f" — :green[₹{-fc['over_budget']:,.0f} under budget]"
            st.markdown(msg)
            cap = [f"paces variable spend (₹{fc['paced_variable']:,.0f} so far)",
                   f"fixed costs ₹{fc['fixed_total']:,.0f} added once"]
            if fc["oneoff_lump"]:
                cap.append(f"large one-offs ₹{fc['oneoff_lump']:,.0f} added once (not extrapolated)")
            st.caption("Forecast: " + "; ".join(cap) + ".")

        cat_df = pd.DataFrame(summary["by_category"])
        if not cat_df.empty:
            st.markdown("**Spend by category**")
            # split into fixed-cost categories vs variable (day-to-day) ones
            _fixed_cats = {f["category"] for f in fixed}
            cat_df["type"] = cat_df["category"].apply(
                lambda c: "Fixed" if c in _fixed_cats else "Variable")
            _var = cat_df[cat_df["type"] == "Variable"]
            _fix = cat_df[cat_df["type"] == "Fixed"]
            _FIX_COLOR, _VAR_COLOR = "#ff8c42", "#4c9be8"   # orange = fixed, blue = variable

            _var_total = float(_var["spent"].sum())
            _fix_total = float(_fix["spent"].sum())
            vcol, fcol = st.columns(2)
            with vcol:
                st.markdown(f"🔵 **Variable (day-to-day) spend — ₹{_var_total:,.0f}**")
                if not _var.empty:
                    st.bar_chart(_var.set_index("category")["spent"], color=_VAR_COLOR)
                else:
                    st.caption("—")
            with fcol:
                st.markdown(f"🟠 **Fixed (monthly) spend — ₹{_fix_total:,.0f}**")
                if not _fix.empty:
                    st.bar_chart(_fix.set_index("category")["spent"], color=_FIX_COLOR)
                else:
                    st.caption("—")

            def _budget_row_color(row):
                # colour the 'delta' cell by how close spend is to budget:
                # red = over budget, amber = >=90% (approaching), green = comfortably under
                b, s = row.get("budget"), row.get("spent")
                style = ""
                if b is not None and not pd.isna(b) and b > 0:
                    ratio = (s or 0) / b
                    if ratio > 1:
                        style = "color: #ff4b4b"      # over budget
                    elif ratio >= 0.9:
                        style = "color: #e6a700"      # approaching 90%+
                    else:
                        style = "color: #2ecc71"      # under
                return [style if col == "delta" else "" for col in row.index]

            def _type_color(v):
                return f"color: {_FIX_COLOR}" if v == "Fixed" else f"color: {_VAR_COLOR}"

            styled = (cat_df[["category", "type", "spent", "budget", "delta"]].style
                      .apply(_budget_row_color, axis=1)
                      .map(_type_color, subset=["type"])
                      .format({"spent": "{:.2f}", "budget": "{:.2f}", "delta": "{:.2f}"}, na_rep=""))
            st.dataframe(styled, hide_index=True, use_container_width=True)

        # month-on-month expenses chart (reuses `trend` computed above — spend only)
        if len(trend) > 1:
            st.markdown("**Month-on-month expenses**")
            st.line_chart(pd.DataFrame(trend).set_index("month")["spend"])

        # --- Spending calendar heatmap (selected month) ---
        st.markdown("**🗓️ Spending calendar**")
        _y, _m = map(int, sel_month.split("-"))
        _daily = {}
        for t in txns:
            if t.get("ignored"):
                continue
            _cat = t.get("category") or ""
            if (t["direction"] == "debit"
                    and _cat not in recommend.EXCLUDED_CATEGORIES
                    and _cat not in recommend.INVESTMENT_CATEGORIES):
                _daily[t["txn_date"]] = _daily.get(t["txn_date"], 0.0) + t["amount"]
        _wd_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        _first_wd = date(_y, _m, 1).weekday()
        _ndays = _calendar.monthrange(_y, _m)[1]
        _cells = []
        for _d in range(1, _ndays + 1):
            _dt = date(_y, _m, _d)
            _cells.append({
                "day": _d,
                "wname": _wd_names[_dt.weekday()],
                "week": (_d + _first_wd - 1) // 7,
                "spend": round(_daily.get(_dt.isoformat(), 0.0)),
                "datestr": _dt.strftime("%a %d %b"),
            })
        _hdf = pd.DataFrame(_cells)
        _base = alt.Chart(_hdf).encode(
            x=alt.X("wname:O", title=None, sort=_wd_names,
                    axis=alt.Axis(labelColor="#b9c0cf", domain=False, ticks=False, labelAngle=0)),
            y=alt.Y("week:O", title=None, axis=None),
        )
        # green = low spend, amber = medium, red = high; ₹0 days a flat neutral (clearly empty)
        _rects = _base.mark_rect(cornerRadius=5, stroke="#000000", strokeWidth=3).encode(
            color=alt.condition(
                alt.datum.spend == 0,
                alt.value("#1c1c1e"),
                alt.Color("spend:Q", title="Spend ₹",
                          scale=alt.Scale(range=["#2ecc71", "#f4c20d", "#e74c3c"]),
                          legend=alt.Legend(labelColor="#b9c0cf", titleColor="#b9c0cf")),
            ),
            tooltip=[alt.Tooltip("datestr:N", title="Day"),
                     alt.Tooltip("spend:Q", title="Spend ₹", format=",")],
        )
        _labels = _base.mark_text(baseline="middle", fontSize=11, color="#e6e9ef").encode(
            text="day:O")
        st.altair_chart((_rects + _labels).properties(height=max(120, (_hdf["week"].max() + 1) * 46)),
                        use_container_width=True)

        # --- Top merchants & biggest transactions ---
        _tm = recommend.top_merchants(txns, n=10)
        _big = recommend.biggest_transactions(txns, n=5)
        if _tm:
            st.divider()
            tmc, bgc = st.columns(2)
            with tmc:
                st.markdown("🏪 **Top merchants** — where your money went")
                _tmdf = pd.DataFrame([
                    {"Merchant": r["merchant"],
                     "Spent": f"₹{r['total']:,.0f}",
                     "Txns": r["count"]} for r in _tm
                ])
                st.dataframe(_tmdf, hide_index=True, use_container_width=True)
            with bgc:
                st.markdown("💥 **Biggest single transactions**")
                _bgdf = pd.DataFrame([
                    {"Date": r["date"], "Merchant": r["merchant"],
                     "Amount": f"₹{r['amount']:,.0f}", "Category": r["category"]}
                    for r in _big
                ])
                st.dataframe(_bgdf, hide_index=True, use_container_width=True)

        # --- Unusual-spend alerts ---
        flags = insights.unusual_transactions(db.get_transactions(), sel_month)
        if flags:
            with st.expander(f"⚠️ Unusual transactions this month ({len(flags)})", expanded=False):
                for f in flags:
                    st.write(f"• {f['date']} — ₹{f['amount']:,.0f} · {f['category']} · "
                             f"{f['description']} — _{f['reason']}_")

        # --- AI narrative insight + Money Coach (on demand) ---
        st.divider()
        _ai1, _ai2 = st.columns(2)
        if _ai1.button("✨ Generate AI insight for this month", use_container_width=True):
            trend_full = []
            for m in sorted(db.available_months()):
                ms = recommend.monthly_summary(db.get_transactions(month=m), db.get_budgets(m), fixed)
                trend_full.append({"month": m, "spend": ms["total_spend"],
                                   "cash_in": ms["cash_in"], "invested": ms["invested"]})
            with st.spinner("Analyzing…"):
                note = insights.narrative_insight(summary, trend_full)
            if note:
                st.markdown(note)
            else:
                st.info("Connect ANTHROPIC_API_KEY for AI insights.")
        if _ai2.button("🧠 Money Coach — actionable tips", use_container_width=True):
            # previous month's summary for category deltas
            _months = sorted(db.available_months())
            _idx = _months.index(sel_month) if sel_month in _months else -1
            _prev_sum = None
            if _idx > 0:
                _pm = _months[_idx - 1]
                _prev_sum = recommend.monthly_summary(
                    db.get_transactions(month=_pm), db.get_budgets(_pm),
                    db.get_fixed_expenses(_pm))
            with st.spinner("Coaching…"):
                tips = insights.money_coach(summary, _prev_sum,
                                            recommend.top_merchants(txns, 6), sel_month)
            if tips:
                st.markdown("### 🧠 Money Coach")
                st.markdown(tips)
            else:
                st.info("Connect ANTHROPIC_API_KEY for AI coaching.")

# ===================== DASHBOARD (DRAFT) — Needs / Wants / Savings =====================
with tab_draft:
    st.subheader(f"📝 Dashboard (draft) — {sel_month}")
    st.caption("Experimental view built around the 50/30/20 rule — Needs / Wants / Savings. "
               "Classify categories in ⚙️ Config to populate it.")
    d_txns = db.get_transactions(month=sel_month)
    d_budgets = db.get_budgets(sel_month)
    d_fixed = db.get_fixed_expenses(sel_month)
    d_kinds = db.get_category_kinds()
    if not d_txns:
        st.info("No data for this month.")
    else:
        d_sum = recommend.monthly_summary(d_txns, d_budgets, d_fixed)
        d_spent_by_cat = {r["category"]: r["spent"] for r in d_sum["by_category"]}
        d_cats = set(d_spent_by_cat) | set(d_kinds)
        d_needs = sorted(c for c in d_cats if d_kinds.get(c) == "need")
        d_wants = sorted(c for c in d_cats if d_kinds.get(c) == "want")
        d_uncl = sorted(c for c in d_cats if c not in d_kinds and d_spent_by_cat.get(c, 0) > 0)
        need_sp = sum(d_spent_by_cat.get(c, 0.0) for c in d_needs)
        want_sp = sum(d_spent_by_cat.get(c, 0.0) for c in d_wants)
        uncl_sp = sum(d_spent_by_cat.get(c, 0.0) for c in d_uncl)
        total_spend = d_sum["total_spend"]
        income = d_sum["income"] or d_sum["cash_in"]
        invested = d_sum["invested"]
        sav = (income - total_spend) if income else None   # savings incl. investments

        # --- Top KPIs (budget-focused) ---
        monthly_budget = d_sum["total_budget"]
        budget_left = (monthly_budget - total_spend) if monthly_budget else None
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Monthly Budget", f"₹{monthly_budget:,.0f}" if monthly_budget else "—")
        k2.metric("Spend", f"₹{total_spend:,.0f}", help="Excludes investments & transfers")
        k3.metric("Budget left", f"₹{budget_left:,.0f}" if budget_left is not None else "—",
                  delta=("Under budget" if budget_left >= 0 else "Over budget")
                        if budget_left is not None else None,
                  delta_color=("normal" if (budget_left or 0) >= 0 else "inverse"))
        k4.metric("Savings", f"₹{sav:,.0f}" if sav is not None else "—",
                  help="Income − Spend (includes what you invested)")

        # budget progress bar — clear at-a-glance "how much of the budget is used"
        if monthly_budget and monthly_budget > 0:
            _used = total_spend / monthly_budget
            st.progress(min(_used, 1.0),
                        text=f"Budget used — ₹{total_spend:,.0f} of ₹{monthly_budget:,.0f} "
                             f"({_used * 100:.0f}%)")
            if _used > 1:
                st.caption(f":red[⚠️ ₹{total_spend - monthly_budget:,.0f} over budget]")
        else:
            st.caption("Set a Monthly Budget in ⚙️ Config or 🎯 Budget & Fixed to track it here.")
        st.caption(f"Income ₹{income:,.0f} · Invested ₹{invested:,.0f}")

        st.divider()
        # --- 50 / 30 / 20 split ---
        st.markdown("### ⚖️ Needs · Wants · Savings — 50 / 30 / 20")
        st.caption("Guideline: of your income, ~50% on Needs, ~30% on Wants, ~20% to Savings. "
                   "Top bar = your actual split · bottom bar = the target.")
        base = income if income else total_spend
        if base <= 0:
            st.info("Set this month's income (Budget tab) to compare against the 50/30/20 target.")
        else:
            _sav = max((income - total_spend), 0.0) if income else 0.0
            n_pct, w_pct, s_pct = need_sp / base * 100, want_sp / base * 100, _sav / base * 100
            c1, c2, c3 = st.columns(3)
            c1.metric("✅ Needs", f"₹{need_sp:,.0f}", f"{n_pct:.0f}% · target 50%", delta_color="off")
            c2.metric("🛍️ Wants", f"₹{want_sp:,.0f}", f"{w_pct:.0f}% · target 30%", delta_color="off")
            c3.metric("🐖 Savings", f"₹{_sav:,.0f}", f"{s_pct:.0f}% · target 20%", delta_color="off")

            _rows = [
                {"bar": "Actual", "part": "Needs",   "pct": n_pct, "order": 0},
                {"bar": "Actual", "part": "Wants",   "pct": w_pct, "order": 1},
                {"bar": "Actual", "part": "Savings", "pct": max(s_pct, 0), "order": 2},
                {"bar": "Target", "part": "Needs",   "pct": 50, "order": 0},
                {"bar": "Target", "part": "Wants",   "pct": 30, "order": 1},
                {"bar": "Target", "part": "Savings", "pct": 20, "order": 2},
            ]
            if uncl_sp > 0:
                _rows.append({"bar": "Actual", "part": "Unclassified",
                              "pct": uncl_sp / base * 100, "order": 3})
            _bdf = pd.DataFrame(_rows)
            _cmap = {"Needs": "#2ecc71", "Wants": "#4c9be8",
                     "Savings": "#f4c20d", "Unclassified": "#8a93a6"}
            _chart = alt.Chart(_bdf).mark_bar().encode(
                x=alt.X("pct:Q", title="% of income", stack="zero",
                        axis=alt.Axis(labelColor="#b9c0cf", titleColor="#b9c0cf")),
                y=alt.Y("bar:N", title=None, sort=["Actual", "Target"],
                        axis=alt.Axis(labelColor="#b9c0cf")),
                color=alt.Color("part:N",
                                scale=alt.Scale(domain=list(_cmap), range=list(_cmap.values())),
                                legend=alt.Legend(title=None, orient="bottom", labelColor="#b9c0cf")),
                order=alt.Order("order:Q"),
                tooltip=[alt.Tooltip("part:N", title="Bucket"),
                         alt.Tooltip("pct:Q", format=".0f", title="%")],
            ).properties(height=130)
            st.altair_chart(_chart, use_container_width=True)
            if uncl_sp > 0:
                st.caption(f"❓ ₹{uncl_sp:,.0f} unclassified — tag it in ⚙️ Config for an accurate split.")

        st.divider()
        # --- Needs vs Wants breakdown by category ---
        nb, wb = st.columns(2)
        with nb:
            st.markdown(f"#### ✅ Needs — ₹{need_sp:,.0f}")
            _nd = pd.DataFrame([{"category": c, "spent": d_spent_by_cat.get(c, 0.0)}
                                for c in d_needs if d_spent_by_cat.get(c, 0) > 0])
            if not _nd.empty:
                st.bar_chart(_nd.set_index("category")["spent"], color="#2ecc71")
            else:
                st.caption("No need-spend yet.")
        with wb:
            st.markdown(f"#### 🛍️ Wants — ₹{want_sp:,.0f}")
            _wd = pd.DataFrame([{"category": c, "spent": d_spent_by_cat.get(c, 0.0)}
                                for c in d_wants if d_spent_by_cat.get(c, 0) > 0])
            if not _wd.empty:
                st.bar_chart(_wd.set_index("category")["spent"], color="#4c9be8")
            else:
                st.caption("No want-spend yet.")

        st.divider()
        # --- Credit card outstanding (reuse) ---
        d_cc = recommend.credit_card_outstanding(db.get_transactions())
        st.markdown("💳 **Credit Card outstanding**")
        _dparts = [f"**{card['card']}:** " +
                   (f":red[₹{card['outstanding']:,.0f} due]" if card["outstanding"] > 0 else ":green[₹0]")
                   for card in d_cc["by_card"]]
        st.markdown("&nbsp;&nbsp;" + "&nbsp;&nbsp;·&nbsp;&nbsp;".join(_dparts)
                    if _dparts else "_No cards tracked._")

        # --- Month-end forecast (reuse) ---
        d_fc = insights.month_end_forecast(total_spend, sel_month, d_sum["total_budget"],
                                           txns=d_txns, fixed_expenses=d_fixed)
        if d_fc:
            _fm = (f"📈 **Month-end forecast:** projected spend **₹{d_fc['projected']:,.0f}** "
                   f"(day {d_fc['days_elapsed']}/{d_fc['days_in_month']})")
            if d_fc["over_budget"] is not None:
                _fm += (f" — :red[₹{d_fc['over_budget']:,.0f} over budget]" if d_fc["over_budget"] > 0
                        else f" — :green[₹{-d_fc['over_budget']:,.0f} under budget]")
            st.markdown(_fm)

        st.divider()
        # --- Top merchants (reuse) ---
        d_tm = recommend.top_merchants(d_txns, n=8)
        if d_tm:
            st.markdown("🏪 **Top merchants this month**")
            st.dataframe(pd.DataFrame([
                {"Merchant": r["merchant"], "Spent": f"₹{r['total']:,.0f}", "Txns": r["count"]}
                for r in d_tm]), hide_index=True, use_container_width=True)

# ===================== RECOMMENDATIONS =====================
with tab_reco:
    st.subheader(f"Recommendations — {sel_month}")
    txns = db.get_transactions(month=sel_month)
    budgets = db.get_budgets(sel_month)
    fixed = db.get_fixed_expenses(sel_month)
    if not txns:
        st.info("Import some transactions first.")
    elif st.button("Analyze & propose next month's budget", type="primary"):
        summary = recommend.monthly_summary(txns, budgets, fixed)
        # light prior-month context
        prev = []
        for m in sorted(db.available_months())[-4:]:
            if m == sel_month:
                continue
            mt = db.get_transactions(month=m)
            prev.append(recommend.monthly_summary(mt, db.get_budgets(m), fixed))
        with st.spinner("Thinking…"):
            out = recommend.recommend(summary, prev_months=prev, fixed_expenses=fixed)
        st.markdown("### Analysis")
        st.write(out["analysis"])
        if out.get("proposed_budget"):
            st.markdown("### Proposed budget for next month")
            pdf_ = pd.DataFrame(
                [{"category": k, "proposed": round(v)} for k, v in out["proposed_budget"].items()]
            ).sort_values("proposed", ascending=False)
            st.dataframe(pdf_, hide_index=True, use_container_width=True)
            total_proposed = sum(out["proposed_budget"].values())
            st.metric("Proposed total budget", f"₹{total_proposed:,.0f}")
            if st.button("Apply as next month's budget"):
                import datetime as _dt
                y, mo = map(int, sel_month.split("-"))
                nxt = f"{y + (mo // 12):04d}-{(mo % 12) + 1:02d}"
                for k, v in out["proposed_budget"].items():
                    db.set_budget(nxt, k, v)
                db.set_budget(nxt, "__TOTAL__", sum(out["proposed_budget"].values()))
                st.success(f"Applied to {nxt}.")

    st.divider()
    st.subheader("💬 Ask about your finances")
    st.caption("e.g. “How much did I spend on food?” · “What's my biggest category?” · "
               "“Am I over budget?” · “How does this month compare to last?”")
    q = st.text_input("Your question", key="qa_input", label_visibility="collapsed",
                      placeholder="Ask anything about your spending…")
    if st.button("Ask", key="qa_btn") and q:
        if not txns:
            st.info("Import some transactions first.")
        else:
            summ = recommend.monthly_summary(txns, budgets, fixed)
            trend = []
            for m in sorted(db.available_months()):
                ms = recommend.monthly_summary(db.get_transactions(month=m), db.get_budgets(m), fixed)
                trend.append({"month": m, "spend": ms["total_spend"],
                              "cash_in": ms["cash_in"], "invested": ms["invested"]})
            compact = [{"date": t["txn_date"], "amount": t["amount"], "dir": t["direction"],
                        "category": t["category"], "desc": (t["description"] or "")[:40]}
                       for t in txns if not t.get("ignored")][:400]
            context = {"month": sel_month, "summary": summ, "fixed_expenses": fixed,
                       "monthly_trend": trend, "transactions_this_month": compact}
            with st.spinner("Thinking…"):
                ans = recommend.answer_question(q, context)
            st.markdown(ans)
