"""Ingestion: normalize a CSV (with a user column mapping) or extract a PDF statement via the LLM."""
import hashlib
import io
import pandas as pd
from .llm import complete_json, have_llm


# tokens that identify the real transaction-table header row
_HEADER_TOKENS = {
    "date", "txn", "transaction", "narration", "description", "particulars", "details",
    "remarks", "debit", "credit", "withdrawal", "deposit", "amount", "balance",
    "dr", "cr", "value date", "chq", "cheque", "ref", "type",
}


def _read_raw(data: bytes, skiprows=0):
    """Read the file with NO header (every row is data) so we can find the header ourselves."""
    if data[:4] == b"\xd0\xcf\x11\xe0":  # .xls (OLE2)
        return pd.read_excel(io.BytesIO(data), skiprows=skiprows, header=None, engine="xlrd")
    if data[:4] == b"PK\x03\x04":  # .xlsx (zip)
        return pd.read_excel(io.BytesIO(data), skiprows=skiprows, header=None, engine="openpyxl")
    last_err = None
    for enc in ("utf-8", "utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return pd.read_csv(
                io.BytesIO(data), skiprows=skiprows, header=None,
                sep=None, engine="python", on_bad_lines="skip",
            )
        except (UnicodeDecodeError, UnicodeError) as e:
            last_err = e
            continue
    raise ValueError(f"Could not read file as Excel or CSV. Last error: {last_err}")


def _find_header_row(raw, max_scan=40):
    """Return the index of the row that looks most like a transaction-table header."""
    best_i, best_score = None, 0
    for i in range(min(max_scan, len(raw))):
        vals = [str(x).strip().lower() for x in raw.iloc[i].tolist()]
        score = sum(1 for v in vals if any(tok == v or (len(v) < 25 and tok in v) for tok in _HEADER_TOKENS))
        if score > best_score:
            best_score, best_i = score, i
    return best_i if best_score >= 2 else None


def _clean_cols(cols):
    out, seen = [], {}
    for i, c in enumerate(cols):
        name = str(c).strip()
        if name == "" or name.lower() == "nan":
            name = f"col_{i}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        out.append(name)
    return out


def load_statement_table(data: bytes, skiprows=0):
    """Read a statement into a DataFrame. Auto-detects .xls/.xlsx/CSV, odd encodings, AND
    the real header row (skipping bank summary/preamble rows). `skiprows` forces a manual skip."""
    raw = _read_raw(data, skiprows=skiprows)
    if raw.empty:
        raise ValueError("File appears empty.")

    if skiprows == 0:
        hdr = _find_header_row(raw)
        if hdr is not None:
            df = raw.iloc[hdr + 1:].copy()
            df.columns = _clean_cols(raw.iloc[hdr].tolist())
            return df.reset_index(drop=True)

    # fallback: treat the first (post-skip) row as the header
    df = raw.iloc[1:].copy()
    df.columns = _clean_cols(raw.iloc[0].tolist())
    return df.reset_index(drop=True)


def _hash(txn_date, amount, direction, description, account):
    raw = f"{txn_date}|{amount:.2f}|{direction}|{description.strip().lower()}|{account or ''}"
    return hashlib.sha1(raw.encode()).hexdigest()


def _iso_date(val, dayfirst=True):
    # CSV statements are Indian day-first (DD/MM); LLM-extracted dates come back US-ish
    # month-first (MM/DD) or ISO, so those callers pass dayfirst=False.
    ts = pd.to_datetime(val, dayfirst=dayfirst, errors="coerce")
    return None if pd.isna(ts) else ts.strftime("%Y-%m-%d")


def normalize_csv(df, mapping, account=None, source_file=None):
    """mapping keys:
        date_col, desc_col, amount_mode ('signed' | 'split'),
        amount_col (signed mode) + expense_is_negative (bool),
        debit_col, credit_col (split mode)
    Returns (transactions, skipped_count).
    """
    txns, skipped = [], 0
    for _, row in df.iterrows():
        d = _iso_date(row.get(mapping["date_col"]))
        desc = str(row.get(mapping["desc_col"], "")).strip()
        if not d or not desc:
            skipped += 1
            continue

        amount, direction = None, None
        if mapping["amount_mode"] == "signed":
            raw = _to_float(row.get(mapping["amount_col"]))
            if raw is None:
                skipped += 1
                continue
            neg_is_expense = mapping.get("expense_is_negative", True)
            is_expense = (raw < 0) if neg_is_expense else (raw > 0)
            amount = abs(raw)
            direction = "debit" if is_expense else "credit"
        else:  # split debit / credit columns
            debit = _to_float(row.get(mapping.get("debit_col")))
            credit = _to_float(row.get(mapping.get("credit_col")))
            if debit and debit != 0:
                amount, direction = abs(debit), "debit"
            elif credit and credit != 0:
                amount, direction = abs(credit), "credit"
            else:
                skipped += 1
                continue

        if amount is None or amount == 0:
            skipped += 1
            continue

        txns.append({
            "txn_date": d, "amount": amount, "direction": direction,
            "description": desc, "account": account, "source_file": source_file,
            "dedup_hash": _hash(d, amount, direction, desc, account),
        })
    return txns, skipped


def _to_float(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).replace(",", "").replace("₹", "").replace("INR", "").strip()
    if s in ("", "-", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_nl_transaction(text, account=None):
    """Parse a plain-English note like '₹500 lunch at Swiggy yesterday' into a transaction dict."""
    if not have_llm():
        raise RuntimeError("Natural-language entry needs ANTHROPIC_API_KEY.")
    from datetime import date as _date
    import re as _re
    today = _date.today().isoformat()
    system = (
        f"Parse this plain-English money note into a transaction. Today is {today}. "
        "If the note mentions a date (relative like 'yesterday' or absolute), resolve it; OTHERWISE use "
        "today's date. Return ONLY JSON: {\"date\":\"YYYY-MM-DD\",\"amount\":<positive number>,"
        "\"direction\":\"debit\"|\"credit\",\"description\":\"<merchant/what>\"}. "
        "Default direction is debit (money spent) unless it's clearly income."
    )
    r = complete_json(system, text)
    if not isinstance(r, dict):
        return None
    # only trust the model's date if the note actually mentions one; otherwise use today
    _mentions_date = bool(_re.search(
        r"\b(yesterday|today|tomorrow|last|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b"
        r"|\d{1,2}[/\-]\d{1,2}", text, _re.I))
    try:
        # LLM returns the date month-first/ISO, so parse dayfirst=False (avoids Dec 7 -> Jul 12)
        d = (_iso_date(r["date"], dayfirst=False) if (_mentions_date and r.get("date")) else today) or today
        amt = abs(float(r["amount"]))
        direction = "credit" if str(r.get("direction", "")).lower().startswith("cred") else "debit"
        desc = str(r["description"]).strip()
        if not desc or amt == 0:
            return None
        return {
            "txn_date": d, "amount": amt, "direction": direction, "description": desc,
            "account": account, "source_file": "manual",
            "dedup_hash": _hash(d, amt, direction, desc, account),
        }
    except (KeyError, ValueError, TypeError):
        return None


def extract_pdf_text(file_like):
    import pdfplumber
    text = []
    with pdfplumber.open(file_like) as pdf:
        for page in pdf.pages:
            text.append(page.extract_text() or "")
    return "\n".join(text)


def pdf_to_transactions(text, account=None, source_file=None):
    """Use the LLM to pull transactions out of raw statement text."""
    if not have_llm():
        raise RuntimeError("PDF extraction needs ANTHROPIC_API_KEY. Use CSV, or set the key.")
    system = (
        "You extract transactions from a bank/card statement. Return ONLY a JSON array. "
        "Each item: {\"date\": \"YYYY-MM-DD\", \"amount\": <positive number>, "
        "\"direction\": \"debit\"|\"credit\", \"description\": \"...\"}. "
        "debit = money out, credit = money in. Ignore opening/closing balances and summary rows."
    )
    # keep token use bounded on huge statements
    rows = complete_json(system, text[:60000], max_tokens=8000)
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        try:
            d = _iso_date(r["date"], dayfirst=False)   # LLM returns ISO / month-first
            amt = abs(float(r["amount"]))
            direction = "credit" if str(r.get("direction", "")).lower().startswith("cred") else "debit"
            desc = str(r["description"]).strip()
            if not d or not desc or amt == 0:
                continue
            out.append({
                "txn_date": d, "amount": amt, "direction": direction,
                "description": desc, "account": account, "source_file": source_file,
                "dedup_hash": _hash(d, amt, direction, desc, account),
            })
        except (KeyError, ValueError, TypeError):
            continue
    return out
