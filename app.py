"""
China Annual Report Analyser
=============================
Tab 1 — Analyse: upload PDF, extract data, validate & save
Tab 2 — Dashboard: browse saved records, drill into any PDF

Run:  python app.py   OR   ./run.sh
"""

from __future__ import annotations  # allow `X | None` syntax on Python 3.9

import sys


def _running_under_streamlit() -> bool:
    """True when a Streamlit server is already running this script.

    On Streamlit Cloud (and any `streamlit run`) the runtime is active, so we
    must NEVER relaunch. If detection is uncertain we assume we ARE inside
    Streamlit — spawning a subprocess on the cloud leaves a blank page.
    """
    try:
        from streamlit.runtime import exists as _st_runtime_exists
        return _st_runtime_exists()
    except Exception:
        pass
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        return get_script_run_ctx() is not None
    except Exception:
        return True  # can't tell — never risk relaunching on a hosted server


# Local convenience only: `python app.py` re-invokes `streamlit run`. This block
# is skipped whenever a Streamlit server is already active (local or cloud).
if __name__ == "__main__" and not _running_under_streamlit():
    import os, subprocess
    try:
        r = subprocess.run(["lsof", "-ti:8501"], capture_output=True, text=True)
        for pid in r.stdout.strip().split():
            if pid: os.kill(int(pid), 9)
    except Exception:
        pass
    subprocess.run([sys.executable, "-m", "streamlit", "run", __file__,
                    "--server.port", "8501", "--server.headless", "false",
                    "--browser.gatherUsageStats", "false"])
    sys.exit(0)

# ── Imports ───────────────────────────────────────────────────────────────────

import base64, csv, io, json, traceback
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from extract import (
    extract_text, extract_all,
    extract_financial_tables, extract_auditor_info, extract_dividend_info,
    extract_directors,
)

# ── Paths / DB ────────────────────────────────────────────────────────────────

PROJECT_DIR = Path(__file__).parent
DB_FILE     = PROJECT_DIR / "database.csv"
REPORTS_DIR = PROJECT_DIR / "saved_reports"

DB_COLUMNS = [
    "saved_at", "filename",
    "Ticker", "Company", "Report Year",
    "Audit Opinion", "Auditor", "Audit Fee", "Internal Control Fee",
    "Net Profit", "Basic EPS", "Dividend per Share",
    "Total Dividend", "Payout Ratio",
    "Stock Bonus per 10 Shares", "Capitalization per 10 Shares",
    "Total Assets", "Independence Ratio",
]

# Map Chinese audit opinion text → standard English term
OPINION_MAP = {
    "带强调事项段的无保留意见": "Unqualified Opinion (with Emphasis)",
    "标准无保留意见":           "Unqualified Opinion",
    "无保留意见":               "Unqualified Opinion",
    "保留意见":                 "Qualified Opinion",
    "否定意见":                 "Adverse Opinion",
    "无法表示意见":             "Disclaimer of Opinion",
}

def translate_opinion(raw: str) -> str:
    raw = (raw or "").strip()
    for zh, en in OPINION_MAP.items():
        if zh in raw:
            return en
    return raw or "—"


# Columns present in the pre-"stock bonus / capitalization" schema, in their
# original on-disk order. Rows written before those two fields were added have
# 16 columns; current rows have 18. We must read BOTH widths — otherwise pandas
# (which infers width from the header) silently drops the wider rows.
_LEGACY_COLUMNS = [c for c in DB_COLUMNS
                   if c not in ("Stock Bonus per 10 Shares", "Capitalization per 10 Shares")]


def load_database() -> pd.DataFrame:
    """Read the database, tolerating rows from both the 16- and 18-column schemas.

    Uses the csv module (row-by-row) instead of pandas so that ragged rows are
    mapped by their own width rather than dropped against a single header width.
    """
    if not DB_FILE.exists():
        return pd.DataFrame(columns=DB_COLUMNS)

    rows: list[dict] = []
    with open(DB_FILE, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        next(reader, None)  # skip header — we remap by width, not by header text
        for r in reader:
            if not r or not any(cell.strip() for cell in r):
                continue
            if len(r) == len(DB_COLUMNS):
                d = dict(zip(DB_COLUMNS, r))
            elif len(r) == len(_LEGACY_COLUMNS):
                d = dict(zip(_LEGACY_COLUMNS, r))
            else:
                # Unknown width: best-effort pad/truncate to the current schema.
                padded = (r + ["—"] * len(DB_COLUMNS))[:len(DB_COLUMNS)]
                d = dict(zip(DB_COLUMNS, padded))
            rows.append({c: (d.get(c) or "—") for c in DB_COLUMNS})

    return pd.DataFrame(rows, columns=DB_COLUMNS).fillna("—")


def update_record(idx: int, row_data: dict):
    """Overwrite one row in the database by dataframe index."""
    df = load_database()
    for col, val in row_data.items():
        if col in df.columns:
            df.at[idx, col] = val
    df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")


def delete_record(idx: int):
    """Remove one row from the database by dataframe index."""
    df = load_database()
    df = df.drop(index=idx).reset_index(drop=True)
    df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")


def save_record(data: dict, filename: str, pdf_bytes: bytes | None) -> str:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    row = {"saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "filename": filename}
    for col in DB_COLUMNS[2:]:
        row[col] = data.get(col, "")

    # Rewrite the WHOLE file with the canonical header instead of appending. This
    # (a) migrates any legacy 16-column file to the current 18-column schema, and
    # (b) upserts by filename so re-saving the same PDF replaces its row rather
    # than piling up duplicates.
    df = load_database()
    if not df.empty and "filename" in df.columns:
        df = df[df["filename"] != filename]
    df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)[DB_COLUMNS].fillna("—")
    df.to_csv(DB_FILE, index=False, encoding="utf-8-sig")

    if pdf_bytes:
        company = data.get("Company", "unknown").replace("/", "-")[:20]
        year    = data.get("Report Year", "")
        dest    = REPORTS_DIR / f"{company}_{year}_{filename}"
        if not dest.exists():
            dest.write_bytes(pdf_bytes)
        return dest.name
    return ""


def find_saved_pdf(filename: str, company: str = "", year: str = "") -> Path | None:
    """Locate a saved PDF by trying several name patterns."""
    if not REPORTS_DIR.exists():
        return None
    # Try exact constructed name first
    c = company.replace("/", "-")[:20]
    candidate = REPORTS_DIR / f"{c}_{year}_{filename}"
    if candidate.exists():
        return candidate
    # Fall back: any file ending with the original filename
    for p in REPORTS_DIR.glob(f"*{filename}"):
        return p
    return None


# ── PDF renderer ──────────────────────────────────────────────────────────────

def _ensure_pymupdf() -> bool:
    try:
        import fitz; return True  # noqa
    except ImportError:
        import subprocess
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install", "pymupdf", "-q"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            return False


def render_page(pdf_bytes: bytes, page_idx: int, zoom: float = 1.8) -> bytes | None:
    if not _ensure_pymupdf() or page_idx < 0:
        return None
    try:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        if page_idx >= len(doc):
            return None
        pix = doc[page_idx].get_pixmap(matrix=fitz.Matrix(zoom, zoom))
        return pix.tobytes("png")
    except Exception:
        return None


def pdf_page_count(pdf_bytes: bytes) -> int:
    try:
        import fitz
        return len(fitz.open(stream=pdf_bytes, filetype="pdf"))
    except Exception:
        return 0


# ── UI helpers ────────────────────────────────────────────────────────────────

def field(label: str, value: str):
    """Full-width labelled row — no truncation, selectable text."""
    st.markdown(
        f"<div style='margin-bottom:10px'>"
        f"<div style='font-size:0.78em;color:#888;margin-bottom:2px'>{label}</div>"
        f"<div style='font-size:1.05em;font-weight:600;word-break:break-all'>{value or '—'}</div>"
        f"</div>",
        unsafe_allow_html=True,
    )


def section(title: str):
    st.markdown(
        f"<div style='font-size:0.9em;font-weight:700;color:#555;"
        f"margin-top:18px;margin-bottom:6px;border-bottom:1px solid #eee;"
        f"padding-bottom:4px'>{title}</div>",
        unsafe_allow_html=True,
    )


def snippet(pdf_bytes: bytes, page_idx: int, caption: str = ""):
    img = render_page(pdf_bytes, page_idx)
    if img:
        st.image(img, caption=caption or f"Page {page_idx+1}", use_container_width=True)


# ── Page config ───────────────────────────────────────────────────────────────

st.set_page_config(page_title="Annual Report Analyser", page_icon="📊", layout="wide")
st.title("📊 Annual Report Analyser")

# ── Main tabs ────────────────────────────────────────────────────────────────

tab_analyse, tab_dashboard = st.tabs(["📥 Analyse Report", "📊 Dashboard"])


# ╔═══════════════════════════════════════════════════════╗
# ║  TAB 1 — ANALYSE                                      ║
# ╚═══════════════════════════════════════════════════════╝

with tab_analyse:
    st.caption("Upload a Chinese A-share annual report PDF to extract key financial data")

    uploaded = st.file_uploader("Upload Annual Report PDF", type="pdf",
                                 label_visibility="collapsed")

    if uploaded is None:
        st.markdown("""
        ### How to use
        1. Download the annual report PDF from [cninfo.com.cn](https://www.cninfo.com.cn)
        2. Upload it above and click **Analyse**
        3. Review the extracted data, then click **✅ Validate & Save** to store it
        """)
    else:
        st.caption(f"`{uploaded.name}`  —  {uploaded.size / 1024:.0f} KB")
        run = st.button("🔬 Analyse", type="primary")

        if run:
            with st.spinner("Extracting data from PDF…"):
                try:
                    uploaded.seek(0)
                    pdf_bytes = uploaded.read()
                    buf = lambda: io.BytesIO(pdf_bytes)  # noqa

                    text      = extract_text(buf(), max_pages=300)
                    tables    = extract_financial_tables(buf(), max_pages=300)
                    auditor   = extract_auditor_info(buf(), max_pages=300)
                    dividend  = extract_dividend_info(buf(), max_pages=300)
                    directors = extract_directors(buf(), max_pages=300)
                    data      = extract_all(text, tables=tables, auditor=auditor,
                                            dividend=dividend, directors=directors)

                    st.session_state.update({
                        "data": data, "raw_text": text, "filename": uploaded.name,
                        "tables": tables, "auditor": auditor, "dividend": dividend,
                        "directors": directors, "pdf_bytes": pdf_bytes,
                    })
                except Exception:
                    st.error("Extraction failed")
                    st.code(traceback.format_exc())

        if st.session_state.get("data"):
            d          = st.session_state["data"]
            tables     = st.session_state.get("tables", {})
            auditor    = st.session_state.get("auditor", {})
            dividend   = st.session_state.get("dividend", {})
            directors  = st.session_state.get("directors", {})
            pdf_bytes  = st.session_state.get("pdf_bytes")
            filename   = st.session_state.get("filename", "report")

            # ── Part 1: Extracted data ────────────────────────────────────────
            st.divider()
            st.subheader("📋 Extracted Data")

            left, right = st.columns(2)
            with left:
                section("🏢 Company")
                field("Company Name", d.get("Company"))
                field("Ticker",       d.get("Ticker"))
                field("Report Year",  d.get("Report Year"))

                section("🔍 Audit")
                field("Audit Opinion",        d.get("Audit Opinion"))
                field("Auditor",              d.get("Auditor"))
                field("Audit Fee",            d.get("Audit Fee"))
                field("Internal Control Fee", d.get("Internal Control Fee"))

            with right:
                section("💰 Financial Highlights")
                field("Net Profit",                   d.get("Net Profit"))
                field("Basic EPS",                    d.get("Basic EPS"))
                field("Dividend per Share",           d.get("Dividend per Share"))
                field("Total Dividend",               d.get("Total Dividend"))
                field("Payout Ratio",                 d.get("Payout Ratio"))
                field("Stock Bonus per 10 Shares",    d.get("Stock Bonus per 10 Shares"))
                field("Capitalization per 10 Shares", d.get("Capitalization per 10 Shares"))
                field("Total Assets",                 d.get("Total Assets"))

            # ── Board Composition ─────────────────────────────────────────────
            st.divider()
            section("🏛️ Board Composition")
            dir_list = directors.get("directors", [])
            indep_ratio = d.get("Independence Ratio", "—")
            col_ir, _ = st.columns([2, 5])
            col_ir.metric("Board Independence", indep_ratio)

            if dir_list:
                # Build a styled table
                def _dir_badge(dtype: str) -> str:
                    if dtype == "Independent Director":
                        return "🟢 Independent"
                    elif "Employee Rep" in dtype:
                        return "🔵 Non-Independent (Employee Rep.)"
                    return "🔴 Non-Independent"

                rows_html = ""
                for d_row in dir_list:
                    sal_str = d_row.get("salary_yuan") or "—"
                    rows_html += (
                        f"<tr>"
                        f"<td style='padding:5px 10px'>{d_row['name']}</td>"
                        f"<td style='padding:5px 10px'>{d_row['role']}</td>"
                        f"<td style='padding:5px 10px'>{_dir_badge(d_row['type'])}</td>"
                        f"<td style='padding:5px 10px;text-align:right'>{sal_str}</td>"
                        f"</tr>"
                    )
                st.markdown(
                    f"<table style='width:100%;border-collapse:collapse;font-size:0.9em'>"
                    f"<thead><tr style='background:#f0f2f6'>"
                    f"<th style='padding:6px 10px;text-align:left'>Name</th>"
                    f"<th style='padding:6px 10px;text-align:left'>Role</th>"
                    f"<th style='padding:6px 10px;text-align:left'>Type</th>"
                    f"<th style='padding:6px 10px;text-align:right'>Salary (CNY)</th>"
                    f"</tr></thead><tbody>{rows_html}</tbody></table>",
                    unsafe_allow_html=True,
                )
            else:
                st.info("Director table not found in this PDF.")

            # ── Validate & Save ───────────────────────────────────────────────
            st.divider()
            col_save, col_json, _ = st.columns([2, 2, 3])
            if col_save.button("✅ Validate & Save", type="primary", use_container_width=True):
                saved = save_record(d, filename, pdf_bytes)
                st.success(
                    f"Saved to `database.csv`"
                    + (f" · PDF → `saved_reports/{saved}`" if saved else "")
                )
            col_json.download_button(
                "💾 Export JSON",
                data=json.dumps(d, ensure_ascii=False, indent=2),
                file_name=f"{Path(filename).stem}_data.json",
                mime="application/json",
                use_container_width=True,
            )

            # ── Part 2: Verification snippets ─────────────────────────────────
            st.divider()
            st.subheader("🔎 Source Verification (PDF Snippets)")

            dir_page = directors.get("_page", -1)
            if pdf_bytes and dir_page >= 0:
                with st.expander(f"📄 Board of Directors — page {dir_page+1}"):
                    snippet(pdf_bytes, dir_page, f"Page {dir_page+1} — 董事薪酬")

            opinion_page = auditor.get("_opinion_page", -1)
            if pdf_bytes and opinion_page >= 0:
                with st.expander(f"📄 Audit Opinion — page {opinion_page+1}"):
                    snippet(pdf_bytes, opinion_page, f"Page {opinion_page+1} — 审计报告")

            if pdf_bytes and auditor.get("_pages"):
                lbl = ", ".join(str(p+1) for p in auditor["_pages"][:2])
                with st.expander(f"📄 Auditor Appointment — page {lbl}"):
                    cols = st.columns(min(len(auditor["_pages"]), 2))
                    for i, pg in enumerate(auditor["_pages"][:2]):
                        with cols[i]:
                            snippet(pdf_bytes, pg)

            if pdf_bytes and tables:
                acc_p, ind_p = tables.get("accounting_page", -1), tables.get("indicators_page", -1)
                if acc_p >= 0 or ind_p >= 0:
                    lbl = ", ".join(str(p+1) for p in [acc_p, ind_p] if p >= 0)
                    with st.expander(f"📄 主要会计数据 & 主要财务指标 — page {lbl}"):
                        cols = st.columns(2)
                        if acc_p >= 0:
                            with cols[0]: snippet(pdf_bytes, acc_p, f"Page {acc_p+1} — 主要会计数据")
                        if ind_p >= 0 and ind_p != acc_p:
                            with cols[1]: snippet(pdf_bytes, ind_p, f"Page {ind_p+1} — 主要财务指标")

            if pdf_bytes and dividend.get("_pages"):
                lbl = ", ".join(str(p+1) for p in dividend["_pages"][:2])
                with st.expander(f"📄 利润分配 (Dividend) — page {lbl}"):
                    cols = st.columns(min(len(dividend["_pages"]), 2))
                    for i, pg in enumerate(dividend["_pages"][:2]):
                        with cols[i]: snippet(pdf_bytes, pg)

            if tables and (tables.get("accounting") or tables.get("indicators")):
                with st.expander("📊 Parsed Table Data"):
                    def rows_to_df(rows):
                        if not rows: return pd.DataFrame()
                        cols = [k for k in rows[0] if k != "label"]
                        return pd.DataFrame.from_dict(
                            {r["label"]: [r.get(c, "") for c in cols] for r in rows},
                            orient="index", columns=cols)
                    t1, t2 = st.tabs(["主要会计数据", "主要财务指标"])
                    with t1:
                        df = rows_to_df(tables.get("accounting", []))
                        if not df.empty: st.dataframe(df, use_container_width=True,
                                                       height=min(50+35*len(df), 500))
                    with t2:
                        df = rows_to_df(tables.get("indicators", []))
                        if not df.empty: st.dataframe(df, use_container_width=True,
                                                       height=min(50+35*len(df), 400))

            with st.expander("🔧 Raw JSON"):
                st.json(d)


# ╔═══════════════════════════════════════════════════════╗
# ║  TAB 2 — DASHBOARD                                    ║
# ╚═══════════════════════════════════════════════════════╝

with tab_dashboard:
    db = load_database()

    if db.empty:
        st.info("No records yet. Go to **📥 Analyse Report**, extract data and click **✅ Validate & Save**.")
    else:
        # ── Summary cards ─────────────────────────────────────────────────────
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total Records", len(db))
        m2.metric("Companies",     db["Company"].nunique())
        m3.metric("Report Years",  db["Report Year"].nunique())
        m4.metric("Saved PDFs",    len(list(REPORTS_DIR.glob("*.PDF")) +
                                        list(REPORTS_DIR.glob("*.pdf")))
                  if REPORTS_DIR.exists() else 0)

        st.divider()

        # ── Download full DB ──────────────────────────────────────────────────
        st.download_button(
            "⬇️ Download database.csv",
            data=db.to_csv(index=False).encode("utf-8-sig"),
            file_name="database.csv", mime="text/csv",
        )

        st.markdown("##### All Records")

        # ── Per-row table with drill-down button ──────────────────────────────
        HDR = st.columns([1, 2, 1, 1, 1, 2, 2, 1])
        for h, t in zip(HDR, ["Ticker", "Company", "Year", "Div/Share", "EPS",
                                "Auditor", "Opinion", ""]):
            h.markdown(f"<span style='font-size:0.8em;color:#888'>{t}</span>",
                       unsafe_allow_html=True)

        for idx, row in db.iterrows():
            c1,c2,c3,c4,c5,c6,c7,c8 = st.columns([1, 2, 1, 1, 1, 2, 2, 1])
            c1.write(row.get("Ticker", "—"))
            c2.write(row.get("Company", "—"))
            c3.write(row.get("Report Year", "—"))
            c4.write(row.get("Dividend per Share", "—"))
            c5.write(row.get("Basic EPS", "—"))
            c6.write(row.get("Auditor", "—"))
            c7.write(translate_opinion(row.get("Audit Opinion", "")))
            if c8.button("📄 Open", key=f"drill_{idx}"):
                st.session_state["drill_idx"] = idx

        # ── Drill-down panel ──────────────────────────────────────────────────
        drill_idx = st.session_state.get("drill_idx")
        if drill_idx is not None and drill_idx < len(db):
            row = db.iloc[drill_idx]
            st.divider()

            # Find saved PDF up-front (needed for Re-analyse button)
            pdf_path = find_saved_pdf(
                row.get("filename", ""),
                row.get("Company", ""),
                row.get("Report Year", ""),
            )

            # ── Header row with action buttons ────────────────────────────────
            hc1, hc2, hc3, hc4, hc5 = st.columns([1, 4, 1, 1, 1])
            if hc1.button("✖ Close", key="close_drill"):
                for k in ("drill_idx", "edit_mode", "confirm_delete"):
                    st.session_state.pop(k, None)
                st.rerun()

            hc2.subheader(f"{row.get('Company', '—')}  ·  {row.get('Report Year', '—')}")

            edit_mode = st.session_state.get("edit_mode", False)
            if hc3.button("✏️ Edit" if not edit_mode else "✖ Cancel", key="toggle_edit"):
                st.session_state["edit_mode"] = not edit_mode
                st.session_state.pop("confirm_delete", None)
                st.rerun()

            # Re-analyse (only if PDF exists)
            if pdf_path and pdf_path.exists():
                if hc4.button("🔄 Re-analyse", key="reanalyse_btn"):
                    with st.spinner("Re-analysing saved PDF…"):
                        try:
                            from extract import (
                                extract_text, extract_financial_tables,
                                extract_auditor_info, extract_dividend_info,
                                extract_directors, extract_all,
                            )
                            _pb = pdf_path.read_bytes()
                            _buf = lambda: io.BytesIO(_pb)
                            _text  = extract_text(_buf(), max_pages=300)
                            _tabs  = extract_financial_tables(_buf(), max_pages=300)
                            _aud   = extract_auditor_info(_buf(), max_pages=300)
                            _div   = extract_dividend_info(_buf(), max_pages=300)
                            _dirs  = extract_directors(_buf(), max_pages=300)
                            _data  = extract_all(_text, tables=_tabs, auditor=_aud,
                                                 dividend=_div, directors=_dirs)
                            update_record(drill_idx, _data)
                            st.success("Re-analysis complete — record updated.")
                            st.rerun()
                        except Exception:
                            st.error("Re-analysis failed.")
                            st.code(traceback.format_exc())
            else:
                hc4.button("🔄 Re-analyse", key="reanalyse_btn", disabled=True,
                           help="PDF not found in saved_reports/")

            if hc5.button("🗑️ Delete", key="delete_btn", type="secondary"):
                st.session_state["confirm_delete"] = True
                st.session_state["edit_mode"] = False

            # Delete confirmation
            if st.session_state.get("confirm_delete"):
                st.warning("⚠️ Delete this record from the database? The saved PDF will remain.")
                dc1, dc2, _ = st.columns([1, 1, 5])
                if dc1.button("Yes, delete", type="primary", key="confirm_del_yes"):
                    delete_record(drill_idx)
                    for k in ("drill_idx", "edit_mode", "confirm_delete"):
                        st.session_state.pop(k, None)
                    st.rerun()
                if dc2.button("Cancel", key="confirm_del_no"):
                    st.session_state.pop("confirm_delete", None)
                    st.rerun()

            # ── Edit form ─────────────────────────────────────────────────────
            if edit_mode:
                st.markdown("---")
                # Editable fields (exclude metadata cols saved_at, filename)
                EDIT_FIELDS = [
                    "Ticker", "Company", "Report Year",
                    "Audit Opinion", "Auditor", "Audit Fee", "Internal Control Fee",
                    "Net Profit", "Basic EPS", "Dividend per Share",
                    "Total Dividend", "Payout Ratio",
                    "Stock Bonus per 10 Shares", "Capitalization per 10 Shares",
                    "Total Assets", "Independence Ratio",
                ]
                edited: dict = {}
                ec1, ec2 = st.columns(2)
                for i, f_name in enumerate(EDIT_FIELDS):
                    col = ec1 if i % 2 == 0 else ec2
                    current_val = row.get(f_name, "")
                    if current_val == "—":
                        current_val = ""
                    edited[f_name] = col.text_input(f_name, value=current_val,
                                                     key=f"edit_{f_name}_{drill_idx}")
                if st.button("💾 Save Changes", type="primary", key="save_edit"):
                    update_record(drill_idx, edited)
                    st.session_state["edit_mode"] = False
                    st.success("Changes saved.")
                    st.rerun()

            # ── Read-only data view ───────────────────────────────────────────
            else:
                # Reload row in case re-analyse just updated it
                row = load_database().iloc[drill_idx] if drill_idx < len(load_database()) else row

                dl, dr = st.columns(2)
                with dl:
                    section("🏢 Company")
                    field("Ticker",       row.get("Ticker"))
                    field("Company",      row.get("Company"))
                    field("Report Year",  row.get("Report Year"))

                    section("🔍 Audit")
                    field("Audit Opinion",        row.get("Audit Opinion"))
                    field("Auditor",              row.get("Auditor"))
                    field("Audit Fee",            row.get("Audit Fee"))
                    field("Internal Control Fee", row.get("Internal Control Fee"))

                with dr:
                    section("💰 Financial Highlights")
                    field("Net Profit",                   row.get("Net Profit"))
                    field("Basic EPS",                    row.get("Basic EPS"))
                    field("Dividend per Share",           row.get("Dividend per Share"))
                    field("Total Dividend",               row.get("Total Dividend"))
                    field("Payout Ratio",                 row.get("Payout Ratio"))
                    field("Stock Bonus per 10 Shares",    row.get("Stock Bonus per 10 Shares", "—"))
                    field("Capitalization per 10 Shares", row.get("Capitalization per 10 Shares", "—"))
                    field("Total Assets",                 row.get("Total Assets"))

                    section("🏛️ Board")
                    field("Board Independence", row.get("Independence Ratio", "—"))

            # PDF download
            st.markdown("---")
            if pdf_path and pdf_path.exists():
                pdf_bytes_dl = pdf_path.read_bytes()
                st.download_button(
                    "⬇️ Download Annual Report PDF",
                    data=pdf_bytes_dl,
                    file_name=pdf_path.name,
                    mime="application/pdf",
                )
            else:
                st.warning("PDF not found in `saved_reports/`. It may have been moved.")
