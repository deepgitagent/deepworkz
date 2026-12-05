"""Dashboard exporters: build an XLSX workbook or a PDF report (bytes) for a month's summary."""
import io
import pandas as pd


def _summary_rows(summary):
    """Flatten the key dashboard metrics into (label, value) rows."""
    mb = summary.get("total_budget") or 0
    spend = summary.get("total_spend", 0)
    left = (mb - spend) if mb else None
    return [
        ("Monthly Budget", mb if mb else None),
        ("Spend (excl. investments)", spend),
        ("Budget left", left),
        ("Invested", summary.get("invested", 0)),
        ("Cash flow in", summary.get("cash_in", 0)),
        ("Net (cash in - spend)", summary.get("net", 0)),
        ("Self-transfers & card bill payments (ignored)", summary.get("self_transfer", 0)),
    ]


def dashboard_xlsx(summary, cat_rows, trend, month):
    """Return an .xlsx (bytes) with Summary, By Category, and Monthly Trend sheets."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xl:
        sdf = pd.DataFrame(_summary_rows(summary), columns=["Metric", "Amount (₹)"])
        sdf.to_excel(xl, sheet_name="Summary", index=False)

        cdf = pd.DataFrame(cat_rows or [])
        if not cdf.empty:
            cdf = cdf.rename(columns={"category": "Category", "spent": "Spent (₹)",
                                      "budget": "Budget (₹)", "delta": "Left (₹)"})
        cdf.to_excel(xl, sheet_name="By Category", index=False)

        tdf = pd.DataFrame(trend or [])
        if not tdf.empty:
            tdf = tdf.rename(columns={"month": "Month", "spend": "Expenses (₹)"})
        tdf.to_excel(xl, sheet_name="Monthly Trend", index=False)
    return buf.getvalue()


def _latin1(s):
    """fpdf2 core fonts are latin-1 only; drop/replace anything outside that range."""
    return str(s).encode("latin-1", "replace").decode("latin-1")


def _rupees(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    return f"Rs {v:,.0f}"


def dashboard_pdf(summary, cat_rows, trend, month, profile=""):
    """Return a one-/two-page PDF (bytes) summarizing the month. Uses fpdf2 (core fonts,
    so the Rupee glyph is written as 'Rs' to stay within latin-1)."""
    from fpdf import FPDF

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "PaisaPilot - Dashboard", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    sub = f"Month: {month}" + (f"  |  Profile: {_latin1(profile)}" if profile else "")
    pdf.cell(0, 7, sub, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Summary block
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "Summary", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    for label, val in _summary_rows(summary):
        pdf.cell(120, 7, label, border=1)
        pdf.cell(60, 7, _rupees(val), border=1, align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    # Spend by category
    if cat_rows:
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 8, "Spend by category", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(80, 7, "Category", border=1)
        pdf.cell(35, 7, "Spent", border=1, align="R")
        pdf.cell(35, 7, "Budget", border=1, align="R")
        pdf.cell(30, 7, "Left", border=1, align="R", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        for c in cat_rows:
            pdf.cell(80, 7, _latin1(c.get("category", ""))[:38], border=1)
            pdf.cell(35, 7, _rupees(c.get("spent")), border=1, align="R")
            pdf.cell(35, 7, _rupees(c.get("budget")), border=1, align="R")
            pdf.cell(30, 7, _rupees(c.get("delta")), border=1, align="R", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)

    # Monthly trend
    if trend and len(trend) > 1:
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 8, "Month-on-month expenses", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(60, 7, "Month", border=1)
        pdf.cell(60, 7, "Expenses", border=1, align="R", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        for t in trend:
            pdf.cell(60, 7, str(t.get("month", "")), border=1)
            pdf.cell(60, 7, _rupees(t.get("spend")), border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    out = pdf.output()               # fpdf2 returns a bytearray
    return bytes(out)
