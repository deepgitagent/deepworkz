"""Pull bank transaction-alert emails over IMAP (Yahoo by default) and turn them into transactions.

Config via environment (.env):
    IMAP_HOST            default imap.mail.yahoo.com
    YAHOO_EMAIL          your Yahoo address
    YAHOO_APP_PASSWORD   a Yahoo *app password* (Account Security -> Generate app password)
    BANK_SENDERS         comma-separated bank sender addresses to filter (optional but recommended),
                         e.g. "alerts@hdfcbank.net,noreply@icicibank.com"
"""
import os
import email as emaillib
import imaplib
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

from .llm import complete_json, have_llm
from .ingest import _hash, _iso_date


# Known Indian bank transaction-alert senders. Merged with any BANK_SENDERS from .env,
# so common banks are picked up out of the box.
DEFAULT_BANK_SENDERS = [
    "alerts@hdfcbank.bank.in", "alerts@hdfcbank.net",            # HDFC
    "credit_cards@icicibank.com", "alerts@icicibank.com",        # ICICI (.com)
    "noreply@icicibank.com", "noreply.credit@icicibank.com",
    "credit_cards@icici.bank.in", "alerts@icici.bank.in",        # ICICI (.bank.in — new RBI domain)
    "noreply@icici.bank.in", "noreply.credit@icici.bank.in",
    "alerts@axisbank.com", "cc.statements@axisbank.com",         # Axis
    "statements@sbicard.com", "alerts@sbicard.com",              # SBI Card
    "alerts@kotak.com",                                          # Kotak
]

# Subject-line fallbacks: catch bank alerts even when the FROM match fails (display-name /
# header-encoding quirks, or the mail landed via a different sender). Merged with BANK_SUBJECTS.
DEFAULT_BANK_SUBJECTS = [
    "Transaction alert for your ICICI Bank Credit Card",
    "Transaction alert for your ICICI Bank",
]


def email_config():
    user_senders = [s.strip() for s in os.environ.get("BANK_SENDERS", "").split(",") if s.strip()]
    senders = list(dict.fromkeys([*user_senders, *DEFAULT_BANK_SENDERS]))  # user first, de-duped
    user_subjects = [s.strip() for s in os.environ.get("BANK_SUBJECTS", "").split("|") if s.strip()]
    subjects = list(dict.fromkeys([*user_subjects, *DEFAULT_BANK_SUBJECTS]))
    return {
        "host": os.environ.get("IMAP_HOST", "imap.mail.yahoo.com"),
        "email": os.environ.get("YAHOO_EMAIL") or os.environ.get("IMAP_EMAIL"),
        "password": os.environ.get("YAHOO_APP_PASSWORD") or os.environ.get("IMAP_PASSWORD"),
        "senders": senders,
        "subjects": subjects,
    }


def have_email_config():
    c = email_config()
    return bool(c["email"] and c["password"])


def _plain_text(msg):
    """Extract readable text from an email message (prefer text/plain, else strip tags)."""
    import re
    if msg.is_multipart():
        parts = []
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                try:
                    payload = part.get_payload(decode=True)
                    if payload:
                        parts.append(payload.decode(part.get_content_charset() or "utf-8", "ignore"))
                except Exception:
                    continue
        text = "\n".join(parts)
    else:
        payload = msg.get_payload(decode=True)
        text = payload.decode(msg.get_content_charset() or "utf-8", "ignore") if payload else ""
    text = re.sub(r"<[^>]+>", " ", text)          # strip html tags
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def fetch_bank_emails(since_days=30, max_per_sender=200):
    """Connect to IMAP and return [{date: 'YYYY-MM-DD', subject, text}] for bank-alert emails."""
    c = email_config()
    if not (c["email"] and c["password"]):
        raise RuntimeError("Email not configured. Set YAHOO_EMAIL and YAHOO_APP_PASSWORD in .env.")

    M = imaplib.IMAP4_SSL(c["host"])
    M.login(c["email"], c["password"])
    M.select("INBOX")
    since = (datetime.utcnow() - timedelta(days=since_days)).strftime("%d-%b-%Y")

    out, seen = [], set()

    def _collect(criteria):
        typ, data = M.search(None, *criteria)
        if typ != "OK" or not data or not data[0]:
            return
        for i in data[0].split()[-max_per_sender:]:
            if i in seen:
                continue
            seen.add(i)
            typ, msgdata = M.fetch(i, "(RFC822)")
            if typ != "OK":
                continue
            msg = emaillib.message_from_bytes(msgdata[0][1])
            try:
                d = parsedate_to_datetime(msg.get("Date")).strftime("%Y-%m-%d")
            except Exception:
                d = None
            out.append({"date": d, "subject": msg.get("Subject", ""), "text": _plain_text(msg)})

    # 1) sender-based search
    senders = c["senders"] or [None]   # if no senders set, scan all mail (slower, noisier)
    for snd in senders:
        _collect((["FROM", snd] if snd else []) + ["SINCE", since])

    # 2) subject-based fallback — catches alerts the FROM filter misses (dedup via `seen`)
    for subj in c.get("subjects", []):
        _collect(["SUBJECT", f'"{subj}"', "SINCE", since])

    M.logout()
    return out


def emails_to_transactions(emails, account=None):
    """LLM-extract transactions from alert emails. Returns transaction dicts (dedup-ready)."""
    if not have_llm():
        raise RuntimeError("Email import needs ANTHROPIC_API_KEY to read the alerts.")
    system = (
        "These are bank transaction-alert emails. Extract every real money movement. "
        "Use the TRANSACTION date from the body (not the email date). Dates MUST be ISO "
        "format YYYY-MM-DD (e.g. 'Dec 04, 2026' -> '2026-12-04'). "
        "Return ONLY a JSON array; each item: "
        "{\"date\":\"YYYY-MM-DD\",\"amount\":<positive number>,"
        "\"direction\":\"debit\"|\"credit\",\"description\":\"merchant/narration\"}. "
        "debit = money out, credit = money in. Ignore OTPs, balance-only updates, promos, and statements."
    )
    txns = []
    for em in emails:
        body = (em.get("subject", "") + "\n" + em.get("text", ""))[:12000]
        rows = complete_json(system, body, max_tokens=1500)
        if not isinstance(rows, list):
            continue
        for r in rows:
            try:
                d = _iso_date(r["date"], dayfirst=False) or em.get("date")  # LLM date is month-first/ISO
                amt = abs(float(r["amount"]))
                direction = "credit" if str(r.get("direction", "")).lower().startswith("cred") else "debit"
                desc = str(r["description"]).strip()
                if not d or not desc or amt == 0:
                    continue
                txns.append({
                    "txn_date": d, "amount": amt, "direction": direction,
                    "description": desc, "account": account, "source_file": "email",
                    "dedup_hash": _hash(d, amt, direction, desc, account),
                })
            except (KeyError, ValueError, TypeError):
                continue
    return txns
