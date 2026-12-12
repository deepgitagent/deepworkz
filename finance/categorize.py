"""Transaction categorization: fast keyword rules first, LLM fallback for the rest."""
import re
from .llm import complete_json, have_llm

# Mutual funds / SIPs / pension — money OUT but it's investment, not spend.
# \b word-boundaries keep short tokens like "mf"/"sip" from matching inside other words.
_INVEST_RE = re.compile(
    r"\b(mutual\s*fund|mutual|mf|sip|folio|elss|nps)\b|bsestarmf|mf\s*util|indian\s*clearing",
    re.I,
)

# user custom rules
_SELF_RE = re.compile(r"\b(self|sef)\b", re.I)          # /Sef — moving money between own accounts
# Credit-card BILL PAYMENTS (MMT/CC BillPay from savings) and "payment received" card alerts.
# Excluded from spend — the card PURCHASES (imported from card emails) are the real spend,
# so counting the bill payment too would double-count.
_CCPAY_RE = re.compile(
    r"payment\s+received\s+on.*credit\s*card|cc\s*bill\s*pay|credit\s*card\s*bill|"
    r"\bmmt\b[\s/|\-]+imps",   # MMT/IMPS bill transfer only — NOT 'MMT' MakeMyTrip purchases
    re.I)
_FIRSTCLUB_RE = re.compile(r"first\s*club", re.I)       # FirstClub -> Groceries
_LICIOUS_RE = re.compile(r"\blicious", re.I)            # Licious -> Food-Meat (\b avoids "delicious")
_WIFE_RE = re.compile(r"malini\s*mis", re.I)           # MALINI MIS -> Wife
_LAUNDRY_RE = re.compile(r"laundr", re.I)              # laundrymat/laundromat/laundry -> Laundry
_DOGWALK_RE = re.compile(r"anjinappa", re.I)           # ANJINAPPA -> Dog Walker
_CARWASH_RE = re.compile(r"dilal\s*uddi", re.I)        # DILAL UDDI -> Car wash
_TEA_RE = re.compile(r"\btea\b", re.I)                 # standalone word TEA -> Tea expense
_ASTRO_RE = re.compile(r"\bastro|\bdhyay", re.I)        # \bastro avoids false-matching "gastro"
_KRISHN_RE = re.compile(r"new\s*krishn", re.I)
_HOMESVC_RE = re.compile(r"\bpronto\b|urbanclap|urban\s*company", re.I)  # home services -> Utilities
# SUDHEEKSHA / "pet expense" / any word starting with "pet" (pet, pets, petcare, petsmart…)
# -> Pet Expense. \bpet(?!rol) guards against petrol/petroleum (fuel); \b avoids "carpet".
# SUDHEEKSHA/SUDEEKSHA, HUFT (Heads Up For Tails), Supertails, "pet expense", any pet* word
# (not petrol) -> Pet Expense.
_PET_RE = re.compile(r"sud(?:h)?eeksha|pet\s*expense|\bhuft\b|super\s*tails|\bpet(?!rol)\w*", re.I)
_BESCOM_RE = re.compile(r"bescom", re.I)  # Bangalore electricity board -> Electricity

CATEGORIES = [
    "Income", "Groceries", "Food & Dining", "Petrol/Diesel", "Shopping",
    "Utilities", "Rent & Housing", "Entertainment", "Health", "Travel",
    "Subscriptions", "Education", "Investments", "Insurance", "Loan & EMI",
    "Personal Care", "Services", "Astrology", "Gifts & Donations", "Food-Meat",
    "Wife", "Tea expense", "Laundry", "Dog Walker", "Car wash", "Whey protein",
    "Pet Expense", "Electricity", "Broadband", "Credit Card", "Credit Card Payment",
    "Transfers", "Self Transfer", "Cash", "Fees & Charges", "Ma-Miscellaneous", "Miscellaneous",
]

# keyword -> category (lowercased substring match on the description)
RULES = {
    "swiggy": "Food & Dining", "zomato": "Food & Dining", "restaurant": "Food & Dining",
    "starbucks": "Food & Dining", "cafe": "Food & Dining", "dominos": "Food & Dining",
    "bigbasket": "Groceries", "blinkit": "Groceries", "zepto": "Groceries",
    "dmart": "Groceries", "grofers": "Groceries", "instamart": "Groceries",
    "uber": "Petrol/Diesel", "ola": "Petrol/Diesel", "rapido": "Petrol/Diesel", "irctc": "Petrol/Diesel",
    "fuel": "Petrol/Diesel", "petrol": "Petrol/Diesel", "metro": "Petrol/Diesel", "fastag": "Petrol/Diesel",
    "amazon": "Shopping", "flipkart": "Shopping", "myntra": "Shopping", "ajio": "Shopping",
    "electricity": "Utilities", "water bill": "Utilities", "gas": "Utilities",
    "broadband": "Utilities", "airtel": "Utilities", "jio": "Utilities", "recharge": "Utilities",
    "rent": "Rent & Housing", "maintenance": "Rent & Housing",
    "netflix": "Subscriptions", "spotify": "Subscriptions", "prime": "Subscriptions",
    "hotstar": "Subscriptions", "youtube": "Subscriptions", "icloud": "Subscriptions",
    "bookmyshow": "Entertainment", "pvr": "Entertainment", "inox": "Entertainment",
    "pharmacy": "Health", "apollo": "Health", "hospital": "Health", "medical": "Health",
    "pharmeasy": "Health", "1mg": "Health",
    "makemytrip": "Travel", "goibibo": "Travel", "airlines": "Travel", "indigo": "Travel",
    "hotel": "Travel", "oyo": "Travel",
    "mutual fund": "Investments", "sip": "Investments", "zerodha": "Investments",
    "groww": "Investments", "nps": "Investments",
    "salary": "Income", "interest": "Income", "refund": "Income", "cashback": "Income",
    "atm": "Cash", "cash withdrawal": "Cash",
    "fee": "Fees & Charges", "charge": "Fees & Charges", "gst": "Fees & Charges",
    "upi": "Transfers", "neft": "Transfers", "imps": "Transfers", "transfer": "Transfers",
}


# payment-rail / noise tokens to strip when deriving a stable merchant signature
_MERCHANT_STOP = {
    # rails & generic noise
    "upi", "neft", "imps", "ach", "ecs", "rtgs", "pos", "atm", "inb", "mb", "ib", "nb",
    "trf", "txn", "ref", "debit", "credit", "pur", "pmt", "payment", "bil", "pay",
    "to", "from", "via", "bank", "india", "ltd", "pvt", "limited", "the", "and", "for",
    # bank short-names (often the trailing token in UPI strings)
    "icici", "hdfc", "sbi", "axis", "kotak", "yesbank", "yes", "pnb", "bob", "baroda",
    "idfc", "idbi", "indusind", "rbl", "federal", "canara", "union", "boi", "iob", "uco",
    "citi", "hsbc", "dbs", "scb", "standard", "chartered", "kvb", "dcb", "bandhan", "ippb",
}


def extract_merchant(description):
    """Pull the human merchant name out of a messy description.
    UPI strings are structured as UPI/<MERCHANT>/<vpa>/<Payment xx>/<BANK>/<ref>/<IBL...>,
    so the merchant is the first field after 'UPI' that isn't a VPA handle or a number."""
    import re as _re
    d = (description or "").strip()
    if not d:
        return ""
    parts = [p.strip() for p in _re.split(r"[\/\-|]", d) if p.strip()]
    if not parts:
        return d
    if parts[0].lower().startswith("upi") and len(parts) >= 2:
        for cand in parts[1:]:
            c = cand.strip()
            if "@" in c or c.replace(" ", "").isdigit():   # VPA handle or pure number
                continue
            if c.lower() in ("payment", "pay", "paytm"):
                continue
            return c
    return parts[0]


def _normalize(text):
    import re as _re
    d = _re.sub(r"[^a-z0-9]+", " ", (text or "").lower())
    toks = []
    for t in d.split():
        if any(ch.isdigit() for ch in t):
            continue
        if len(t) <= 2 or t in _MERCHANT_STOP:
            continue
        toks.append(t)
    return " ".join(toks[:3])


def merchant_key(description):
    """Stable merchant signature for learned-category lookup — parses the UPI merchant first."""
    return _normalize(extract_merchant(description))


def legacy_merchant_key(description):
    """Old signature (whole description). Kept so category edits saved before the
    merchant-extraction upgrade still match."""
    return _normalize(description)


def hard_rule(description, direction=None):
    """Authoritative deterministic rules (custom directives + investments + income).
    These OVERRIDE learned rules, so 'astro -> Astrology' / '/Sef -> Self Transfer' always win."""
    d = (description or "").lower()
    # Credit-card bill payment first — a CC BillPay may also look like a self payment,
    # but it IS a real spend, so it must win over the self-transfer rule.
    if _CCPAY_RE.search(d):
        return "Credit Card Payment"
    if _SELF_RE.search(d):
        return "Self Transfer"
    if _FIRSTCLUB_RE.search(d):
        return "Groceries"
    if _LICIOUS_RE.search(d):
        return "Food-Meat"
    if _WIFE_RE.search(d):
        return "Wife"
    if _LAUNDRY_RE.search(d):
        return "Laundry"
    if _DOGWALK_RE.search(d):
        return "Dog Walker"
    if _CARWASH_RE.search(d):
        return "Car wash"
    if _ASTRO_RE.search(d):
        return "Astrology"
    # specific tea merchants first, then the generic TEA word
    if _KRISHN_RE.search(d):
        return "Tea expense"
    if _TEA_RE.search(d):
        return "Tea expense"
    if _HOMESVC_RE.search(d):
        return "Utilities"
    if _PET_RE.search(d):
        return "Pet Expense"
    if _BESCOM_RE.search(d):
        return "Electricity"
    if _INVEST_RE.search(d):      # MF/SIP debit may also contain UPI/ACH/bank tokens
        return "Investments"
    if direction == "credit" and ("salary" in d or "interest" in d or "refund" in d or "cashback" in d):
        return "Income"
    return None


def keyword_rule(description):
    d = (description or "").lower()
    for kw, cat in RULES.items():
        if kw in d:
            return cat
    return None


def categorize_rule(description, direction=None):
    return hard_rule(description, direction) or keyword_rule(description)


def effective_categories():
    """Base categories plus any custom ones created for the active profile."""
    out = list(CATEGORIES)
    try:
        from . import db
        for c in db.get_custom_categories():
            if c not in out:
                out.append(c)
        hidden = set(db.get_hidden_categories())
        out = [c for c in out if c not in hidden]
    except Exception:
        pass
    return out


def _valid_new_category(name):
    """Guard against junk: a new category must be a short, clean, 1-3 word name."""
    name = (name or "").strip()
    return (2 <= len(name) <= 24
            and bool(re.match(r"^[A-Za-z][A-Za-z0-9 &/\-]{1,23}$", name))
            and name.lower() != "miscellaneous")


def categorize_llm(descriptions):
    """descriptions: list of unique strings. Returns {description: category}.
    The model may CREATE a new short category when none of the existing ones fit."""
    if not descriptions or not have_llm():
        return {}
    cats = effective_categories()
    system = (
        "You categorize bank/card transaction descriptions. Return ONLY a JSON object mapping each "
        "input description to one category. Prefer a category from this list: " + ", ".join(cats) + ". "
        "If none fits well, you MAY create a NEW short category name (1-2 words, Title Case) that best "
        "describes the spend — and reuse that same name for similar items. Only use 'Miscellaneous' when "
        "the spend is genuinely unclear. Mutual funds, SIPs, ELSS, NPS, demat/brokerage buys are "
        "'Investments' (money saved, not spent)."
    )
    user = "Categorize these transaction descriptions:\n" + "\n".join(f"- {d}" for d in descriptions)
    result = complete_json(system, user)
    if not isinstance(result, dict):
        return {}

    try:
        from . import db
    except Exception:
        db = None
    known = set(cats)
    clean = {}
    for k, v in result.items():
        v = (v or "Miscellaneous").strip()
        if v not in known:
            if _valid_new_category(v):
                if db:
                    db.add_custom_category(v)      # persist the new category
                known.add(v)
            else:
                v = "Miscellaneous"
        clean[k] = v
    return clean


def recategorize_rules_only(txns, learned=None):
    """Apply learned + keyword/custom rules ONLY (no LLM, free). Returns {id: new_category}
    for transactions whose category should change. Unmatched ones are left untouched, so
    existing LLM/manual categories are preserved. Safe to run on every app load."""
    learned = learned or {}
    changes = {}
    for t in txns:
        if "id" not in t:
            continue
        if t.get("manual"):
            continue  # user manually set this category — never auto-overwrite it
        desc = t.get("description", "")
        new = (hard_rule(desc, t.get("direction"))      # authoritative directives win
               or learned.get(merchant_key(desc))
               or learned.get(legacy_merchant_key(desc))
               or keyword_rule(desc))
        if new and new != t.get("category"):
            changes[int(t["id"])] = new
    return changes


def categorize_transactions(txns, learned=None):
    """Set each txn's 'category'. Priority: your learned merchant rules -> keyword rules -> LLM.
    `learned` is a {merchant_key: category} map (from db.get_learned_map())."""
    learned = learned or {}
    unresolved = []
    for t in txns:
        desc = t.get("description", "")
        cat = hard_rule(desc, t.get("direction"))    # authoritative directives win first
        if cat:
            t["category"] = cat
            continue
        k_new, k_old = merchant_key(desc), legacy_merchant_key(desc)
        if k_new and k_new in learned:
            t["category"] = learned[k_new]           # then your past correction
            continue
        if k_old and k_old in learned:               # edits saved before the upgrade
            t["category"] = learned[k_old]
            continue
        cat = keyword_rule(desc)
        if cat:
            t["category"] = cat
        else:
            unresolved.append(t)

    if unresolved:
        # send the CLEAN merchant name to the LLM (e.g. "Astrotalk"), not the raw UPI blob
        for t in unresolved:
            t["_merch"] = extract_merchant(t.get("description", "")) or t.get("description", "")
        uniq = sorted({t["_merch"] for t in unresolved})
        mapping = categorize_llm(uniq)
        for t in unresolved:
            t["category"] = mapping.get(t["_merch"], "Miscellaneous")
            t.pop("_merch", None)
    return txns
