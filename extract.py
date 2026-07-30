"""
Annual Report Extractor
=======================
Extract key financial data from Chinese A-share annual report PDFs.

Strategy (most reliable → fallback):
  1. Structured table extraction via pdfplumber (exact numbers + units + page refs)
  2. Fuzzy label matching across multiple keyword variants
  3. Regex text patterns as last resort

Usage:
    python extract.py path/to/report.pdf
    python extract.py path/to/report.pdf --pages 120 --json
"""

from __future__ import annotations  # allow `X | None` syntax on Python 3.9

import argparse
import io
import json
import re
import sys
from pathlib import Path

try:
    import pdfplumber
except ImportError:
    print("Missing dependency: pip install pdfplumber")
    sys.exit(1)


# ── Low-level helpers ─────────────────────────────────────────────────────────

def _open_pdf(pdf_source):
    """Return a BytesIO or Path suitable for pdfplumber.open()."""
    if isinstance(pdf_source, (str, Path)):
        p = Path(pdf_source)
        if not p.exists():
            raise FileNotFoundError(f"PDF not found: {p}")
        return p
    # Streamlit UploadedFile or any file-like object
    return io.BytesIO(pdf_source.read())


def _clean(s) -> str:
    """Strip newlines and extra whitespace from a cell."""
    if s is None:
        return ""
    return str(s).replace("\n", " ").strip()


def _find_re(patterns: list[str], text: str, default: str = "—") -> str:
    """Try each regex; return first capture group or default."""
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).strip()
    return default


def _fuzzy_label(label: str, fragments: list[str]) -> bool:
    """True if ANY fragment (spaces stripped) is contained in the label."""
    normalised = label.replace(" ", "").replace("\n", "")
    return any(f.replace(" ", "") in normalised for f in fragments)


def _detect_unit(page_text: str) -> str:
    """Extract currency unit from page text; default '元'.

    Handles two disclosure styles:
      • Standard A-share:   "单位：万元"  / "单位：元"
      • Large A+H company:  "（人民币百万元）" / "（人民币百万元，特别注明除外）"
    """
    # Style 1: explicit "单位：X"
    m = re.search(r"单位[：:]\s*(\S+?)(?:\s|币种|$)", page_text)
    if m:
        raw = m.group(1)
        for u in ("亿元", "百万元", "万元", "千元", "元"):
            if u in raw:
                return u
    # Style 2: parenthesised "(人民币百万元)" — A+H banks / insurers
    m2 = re.search(r"[（(](?:人民币)?(亿元|百万元|万元|千元|元)[，,）)\s]", page_text)
    if m2:
        return m2.group(1)
    return "元"


def _unit_multiplier(unit: str) -> float:
    return {
        "元": 1.0, "千元": 1_000.0, "万元": 10_000.0,
        "百万元": 1_000_000.0, "亿元": 1e8,
    }.get(unit, 1.0)


def _to_yuan_str(raw_val: str, unit: str = "元") -> str:
    """
    Convert a raw numeric string + currency unit to an actual CNY (元) amount
    formatted with western comma notation to 2 decimal places.

    Handles commas, Chinese fullwidth commas, and spaces in the value string.

    Examples
    --------
        "103.5",  "万元"           → "1,035,000.00"
        "168",    "万元"           → "1,680,000.00"
        "339,933,208.64", "元"    → "339,933,208.64"
        "33,125,516,848.00", "元" → "33,125,516,848.00"
        "0",  "万元"              → "0.00"
        "" or "—"                 → "—"
    """
    if not raw_val or str(raw_val).strip() in ("—", ""):
        return "—"
    n = _num(str(raw_val))
    if n is None:
        return str(raw_val)        # pass non-numeric text through unchanged
    yuan = round(n * _unit_multiplier(unit), 2)
    return f"{yuan:,.2f}"


def _num(s: str) -> float | None:
    """Parse a Chinese-formatted number string to float, or None."""
    try:
        return float(s.replace(",", "").replace("，", "").replace(" ", ""))
    except Exception:
        return None


# ── Text extraction ───────────────────────────────────────────────────────────

def extract_text(pdf_source, max_pages: int = 120) -> str:
    """Extract plain text from a PDF (path or file-like object)."""
    target = _open_pdf(pdf_source)
    parts = []
    with pdfplumber.open(target) as pdf:
        total = len(pdf.pages)
        n = min(total, max_pages)
        print(f"  PDF: {total} pages, reading first {n}", file=sys.stderr)
        for page in pdf.pages[:n]:
            t = page.extract_text()
            if t:
                parts.append(t)
    text = "\n".join(parts)
    print(f"  Extracted {len(text):,} chars", file=sys.stderr)
    return text


# ── Financial summary tables (主要会计数据 / 主要财务指标) ─────────────────────

def extract_financial_tables(pdf_source, max_pages: int = 30) -> dict:
    """
    Find and parse the two standard summary tables.
    Returns page numbers (0-based) alongside the data for snippet display.
    """
    target = _open_pdf(pdf_source)
    result = {
        "accounting": [],      "accounting_unit": "元",  "accounting_page": -1,
        "indicators": [],      "indicators_unit": "元",  "indicators_page": -1,
    }
    with pdfplumber.open(target) as pdf:
        for page_idx, page in enumerate(pdf.pages[:max_pages]):
            page_text = page.extract_text() or ""
            unit = _detect_unit(page_text)

            # The quarterly breakdown ("分季度主要会计数据") ALSO contains 净利润 /
            # 营业收入 rows and the words "主要会计数据", so it can be mistaken for the
            # annual summary — yielding e.g. a single quarter's profit as if it were the
            # full year (seen on *ST正平). Skip these pages for the annual summary.
            _is_quarterly = ("分季度" in page_text or "第一季度" in page_text
                             or "第四季度" in page_text)

            for table in page.extract_tables():
                if not table or not table[0]:
                    continue
                h0 = _clean(table[0][0])
                table_str = str(table)
                if _is_quarterly or "第一季度" in table_str:
                    continue

                # Strategy A: header cell says 主要会计数据 / 主要财务指标
                if "主要会计数据" in h0 and not result["accounting"]:
                    parsed = _parse_summary_table(table)
                    if len(parsed) >= 2:          # must have real data rows
                        result["accounting"]      = parsed
                        result["accounting_unit"] = unit
                        result["accounting_page"] = page_idx
                elif "主要财务指标" in h0 and not result["indicators"]:
                    parsed = _parse_summary_table(table)
                    if len(parsed) >= 2:
                        result["indicators"]      = parsed
                        result["indicators_unit"] = unit
                        result["indicators_page"] = page_idx

            # Strategy B: content-based fallback — page mentions the section,
            # table contains financial rows (empty or generic first header cell)
            if not result["accounting"] and "主要会计数据" in page_text and not _is_quarterly:
                for table in page.extract_tables():
                    if not table:
                        continue
                    ts = str(table)
                    if "净利润" in ts or "营业收入" in ts:
                        parsed = _parse_summary_table(table)
                        if len(parsed) >= 2:
                            result["accounting"]      = parsed
                            result["accounting_unit"] = unit
                            result["accounting_page"] = page_idx
                            break

            if not result["indicators"] and "主要财务指标" in page_text and not _is_quarterly:
                for table in page.extract_tables():
                    if not table:
                        continue
                    ts = str(table)
                    if "每股收益" in ts or "净资产收益率" in ts:
                        parsed = _parse_summary_table(table)
                        if len(parsed) >= 2:
                            result["indicators"]      = parsed
                            result["indicators_unit"] = unit
                            result["indicators_page"] = page_idx
                            break

    return result


def _parse_summary_table(table: list) -> list[dict]:
    """Parse a Chinese annual-report summary table with mid-table column changes."""
    if len(table) < 2:
        return []
    col_headers = [_clean(c) for c in table[0]]
    rows_out = []
    for row in table[1:]:
        if not row:
            continue
        label = _clean(row[0])
        if not label and len(row) > 1 and _clean(row[1]):
            col_headers = [_clean(c) for c in row]
            continue
        if not label:
            continue
        entry = {"label": label}
        for i, h in enumerate(col_headers[1:], start=1):
            entry[h] = _clean(row[i]) if i < len(row) else ""
        rows_out.append(entry)
    return rows_out


def _table_lookup(rows: list[dict], fragments: list[str], year_hint: str = "2025") -> str:
    """Fuzzy-match label and return the latest-year column value."""
    for row in rows:
        if _fuzzy_label(row.get("label", ""), fragments):
            for col in (f"{year_hint}年", f"{year_hint}年末"):
                if row.get(col, ""):
                    return row[col]
            vals = [v for k, v in row.items() if k != "label" and v]
            if vals:
                return vals[0]
    return ""


# ── Auditor info extraction ───────────────────────────────────────────────────

def extract_auditor_info(pdf_source, max_pages: int = 120) -> dict:
    """
    Extract auditor name, statutory audit fee, and internal control audit fee
    from the auditor-appointment table. Returns page indices for snippet display.

    _pages[0] is always the appointment table page (聘任/解聘), most relevant for display.
    """
    target = _open_pdf(pdf_source)
    info = {
        "auditor": "", "audit_fee": "", "audit_fee_unit": "万元",
        "ic_audit_fee": "", "ic_audit_fee_unit": "万元",
        "_pages": [], "_opinion_page": -1,
    }
    auditor_candidates: list[str] = []
    appointment_page: int = -1   # page with the formal appointment table (Strategy 1)
    _doc_unit = "万元"   # tracks document-level unit across pages (notes pages lack own header)
    total_pages = 0

    with pdfplumber.open(target) as pdf:
        total_pages = len(pdf.pages)
        for page_idx, page in enumerate(pdf.pages[:max_pages]):
            page_text = page.extract_text() or ""
            unit = _detect_unit(page_text)
            # Track the most recently seen explicit unit declaration
            if unit != "元":
                _doc_unit = unit

            # Inline check for notes-style fee: "其中：审计费 280 130" (large A+H companies)
            # Runs each page — avoids needing a separate second PDF pass in Strategy 5.
            if not info["audit_fee"] and "审计费" in page_text:
                _maf = re.search(r"其中[：:]\s*审计费\s+([0-9,，.]+)", page_text)
                if _maf and _num(_maf.group(1)):
                    info["audit_fee"]      = _maf.group(1)
                    info["audit_fee_unit"] = _doc_unit
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)

            # Inline check for A+H text-layout fee table (平安/CMB style):
            #   （人民币百万元）  应付费用
            #   财务报表审计服务－年度审计、中期审阅及季度商定程序  169
            #   内部控制审计服务  7
            if not info["ic_audit_fee"] and "内部控制审计" in page_text:
                _mic = re.search(r"内部控制审计(?:服务)?\s+([0-9,，.]+)", page_text)
                if _mic and _num(_mic.group(1)):
                    info["ic_audit_fee"]      = _mic.group(1)
                    info["ic_audit_fee_unit"] = _doc_unit
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)
            # Also capture audit fee from the same block if not yet found:
            # "财务报表审计服务－年度审计、中期审阅及季度商定程序  169"
            if not info["audit_fee"] and "财务报表审计服务" in page_text:
                _mfa = re.search(r"财务报表审计服务[^\n]{0,30}?(\d[\d,，]*)", page_text)
                if _mfa and _num(_mfa.group(1)):
                    info["audit_fee"]      = _mfa.group(1)
                    info["audit_fee_unit"] = _doc_unit
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)

            # Narrative fee statements (works when the appointment table has a split
            # label/value layout that pdfplumber can't align into rows, e.g. 雅戈尔,
            # or when the IC fee is stated only in prose, e.g. 莱茵生物):
            #   "支付...审计工作的报酬共205万元，其中财务审计费用175万元、内部控制审计费用30万元"
            #   "支付致同会计师事务所...内部控制审计费用25万元"
            if not info["audit_fee"]:
                _mfee = re.search(r"财务(?:报表)?审计费用[^0-9]{0,4}([0-9][0-9,，.]*)\s*万元", page_text)
                if _mfee and _num(_mfee.group(1)):
                    info["audit_fee"]      = _mfee.group(1)
                    info["audit_fee_unit"] = "万元"
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)
            if not info["ic_audit_fee"]:
                _mfic = re.search(r"内部控制审计费用[^0-9]{0,4}([0-9][0-9,，.]*)\s*万元", page_text)
                if _mfic and _num(_mfic.group(1)):
                    info["ic_audit_fee"]      = _mfic.group(1)
                    info["ic_audit_fee_unit"] = "万元"
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)

            for table in page.extract_tables():
                if not table:
                    continue
                table_str = str(table)

                # Strategy 1: 聘任/解聘 table (原聘任 / 现聘任 columns) — highest priority
                if "境内会计师事务所名称" in table_str or "境内会计师事务所报酬" in table_str:
                    if appointment_page == -1:
                        appointment_page = page_idx
                    for row in table:
                        cells = [_clean(c) for c in (row or [])]
                        if not cells:
                            continue
                        label = cells[0]
                        current = cells[-1]   # last col = 现聘任 (current)
                        if "会计师事务所名称" in label and "会计师" in current:
                            # Must start with a Chinese character (not a year/number)
                            if re.match(r"[一-鿿]", current):
                                auditor_candidates.append(current)
                        if "会计师事务所报酬" in label and re.search(r"\d", current):
                            if not info["audit_fee"]:
                                info["audit_fee"] = current
                                # Unit may be stated in the label itself e.g. "报酬（万元）"
                                if "万元" in label:
                                    info["audit_fee_unit"] = "万元"
                                elif "亿元" in label:
                                    info["audit_fee_unit"] = "亿元"
                                else:
                                    info["audit_fee_unit"] = unit or "万元"
                        # IC fee often follows in the same table
                        if "内部控制" in label and re.search(r"\d", current):
                            if not info["ic_audit_fee"] and re.match(r"^[\d.,，]+$", current.replace(" ", "")):
                                info["ic_audit_fee"] = current
                                info["ic_audit_fee_unit"] = unit or "万元"

                # Strategy 2: Company info section
                # table_str may have embedded newlines inside cell text (e.g.
                # "公司聘请的会计\n师事务所（境内）"), so normalise for the check.
                table_str_flat = table_str.replace("\n", "")
                if "公司聘请的会计师事务所" in table_str_flat:
                    for row in table:
                        cells = [_clean(c) for c in (row or [])]
                        if len(cells) >= 3 and "名称" in (cells[1] if len(cells) > 1 else ""):
                            if "会计师" in cells[2]:
                                auditor_candidates.append(cells[2])

                # Strategy 3: Internal control audit fee table
                # Table structure: header=['', '名称', '报酬'], row=['内部控制审计会计师事务所', name, fee]
                # Avoid matching meeting-minutes that merely mention 内部控制审计报告 in passing.
                if "内部控制审计" in table_str and not info["ic_audit_fee"]:
                    # Only proceed if the table looks like a proper data table (has a header row
                    # with a 报酬/费用 column, or has a row where the first cell is 内部控制审计...)
                    looks_like_fee_table = "报酬" in table_str or "费用" in table_str
                    for row in table:
                        cells = [_clean(c) for c in (row or [])]
                        if not cells or len(cells) < 2:
                            continue
                        label = cells[0]
                        # Match rows whose label starts with 内部控制审计
                        if "内部控制审计" in label and looks_like_fee_table:
                            fee_val = cells[-1]
                            if fee_val and re.match(r"^[\d.,，]+$", fee_val.replace(" ", "")):
                                info["ic_audit_fee"] = fee_val
                                info["ic_audit_fee_unit"] = (
                                    info.get("audit_fee_unit") or unit or "万元"
                                )
                                if page_idx not in info["_pages"] and page_idx != appointment_page:
                                    info["_pages"].append(page_idx)

            # Strategy 4: Text regex for auditor name (per-PAGE, not per-table)
            # Runs OUTSIDE the for-table loop so it works on pages with no tables.
            # All patterns anchored to start with a Chinese character so we
            # never capture year-prefixed strings like "2025年度会计师事务所".
            # NON-GREEDY .+? so the literal "会计师事务所" terminator isn't
            # consumed by the generic char class.
            if not auditor_candidates and "会计师事务所" in page_text:
                # Non-greedy stem + literal anchor + optional "(特殊普通合伙)" suffix
                _AUD = r"([一-龥][^\n]{1,40}?(?:会计师|审计师)事务所(?:[（(][^）)\n]{1,25}[）)][^）\s]{0,5})?)"
                m = _find_re(
                    [
                        # "已经 X会计师事务所（特殊普通合伙）审计" — A+H annual reports
                        r"已经\s*" + _AUD + r"\s*审计",
                        # Banks: "国内审计师：安永华明会计师事务所"
                        r"国内审计师[：:]\s*" + _AUD,
                        r"本公司审计师\s*" + _AUD,
                        r"现聘任[^\n]{0,20}?" + _AUD,
                        r"审计机构[：:]\s*" + _AUD,
                        r"聘请\s*" + _AUD,
                        # Summary reports (摘要) that lack the appointment table but
                        # name the auditor in the opinion sentence, e.g. *ST正平:
                        # "中瑞诚会计师事务所（特殊普通合伙）为本公司出具了…审计报告".
                        # The "（特殊普通合伙）" suffix reliably marks the firm name.
                        r"([一-龥]{2,18}(?:会计师|审计师)事务所)[（(]特殊普通合伙[)）]",
                        r"([一-龥]{2,18}(?:会计师|审计师)事务所)[^。\n]{0,8}出具",
                    ],
                    page_text,
                )
                if m != "—":
                    # Strip leading single-char prepositions that can be accidentally
                    # captured (e.g. "由安永..." when text reads "聘请由安永...")
                    m = re.sub(r"^[由为经聘]\s*", "", m)
                    if "会计师事务所" in m:
                        auditor_candidates.append(m)

            # Track audit report page: the actual financial-statement audit report
            # is identified by "全体股东" (addressee) + "(一)审计意见" section heading.
            # This excludes the internal-control audit report page which only mentions
            # "内部控制审计报告意见类型" without the shareholder addressee line.
            if (info["_opinion_page"] == -1
                    and "全体股东" in page_text
                    and "审计意见" in page_text):
                info["_opinion_page"] = page_idx

    # Strategy 5: Scan pages BEYOND max_pages for "其中：审计费 X"
    # This is needed only if the main loop didn't cover the full document
    # (e.g. 平安 has notes at page 310 but max_pages may be 200).
    # The inline check above already handled pages[:max_pages]; here we handle
    # pages[max_pages:] so there's zero duplicate work.
    if not info["audit_fee"] and total_pages > max_pages:
        with pdfplumber.open(target) as _pdf2:
            for _pi, _page in enumerate(_pdf2.pages[max_pages:], start=max_pages):
                _pt = _page.extract_text() or ""
                _u = _detect_unit(_pt)
                if _u != "元":
                    _doc_unit = _u
                if "审计费" not in _pt:
                    continue
                _m = re.search(r"其中[：:]\s*审计费\s+([0-9,，.]+)", _pt)
                if _m and _num(_m.group(1)):
                    info["audit_fee"]      = _m.group(1)
                    info["audit_fee_unit"] = _doc_unit
                    if _pi not in info["_pages"]:
                        info["_pages"].append(_pi)
                    break

    # Ensure appointment page is always first in _pages for snippet display
    if appointment_page >= 0:
        info["_pages"] = [appointment_page] + [p for p in info["_pages"] if p != appointment_page]

    if auditor_candidates:
        best = max(auditor_candidates, key=len)
        info["auditor"] = re.sub(r"\s+", "", best)

    return info


# ── Dividend extraction ───────────────────────────────────────────────────────

def extract_dividend_info(pdf_source, max_pages: int = 80) -> dict:
    """
    Extract dividend distribution data from the 利润分配 section.

    Looks for:
      - 每10股派息数 → dividend per 10 shares → compute per share
      - 现金分红金额 / 合计分红金额 → total dividend
      - Payout ratio (may be in the table or calculated)
    """
    target = _open_pdf(pdf_source)
    info = {
        "dividend_per_10_shares": "",
        "dividend_per_share": "",
        "total_dividend": "",
        "total_dividend_unit": "元",
        "payout_ratio": "",
        "stock_bonus_per_10": "",    # 每10股送红股数（股）
        "capitalization_per_10": "", # 每10股转增数（股）
        "_pages": [],
    }

    # Keywords that identify the dividend section / table
    DIV_KEYWORDS = ("派息", "现金分红金额", "合计分红金额", "利润分配及资本公积",
                    "送红股", "转增数", "每10股", "股息", "每股股息",
                    "现金红利", "派发现金", "现金分红", "不进行现金分红",
                    "利润分配预案", "利润分配的提案")

    with pdfplumber.open(target) as pdf:
        for page_idx, page in enumerate(pdf.pages[:max_pages]):
            page_text = page.extract_text() or ""
            if not any(kw in page_text for kw in DIV_KEYWORDS):
                continue

            unit = _detect_unit(page_text)

            for table in page.extract_tables():
                if not table:
                    continue
                table_str = str(table)
                if not any(kw in table_str for kw in DIV_KEYWORDS):
                    continue
                if page_idx not in info["_pages"]:
                    info["_pages"].append(page_idx)

                for row in table:
                    cells = [_clean(c) for c in (row or [])]
                    if len(cells) < 2:
                        continue
                    label, *vals = cells
                    val = vals[-1] if vals else ""

                    # Dividend per 10 shares (cash)
                    if _fuzzy_label(label, ["每10股派息数", "每10股派息", "每股派息"]):
                        if re.search(r"\d", val) and not info["dividend_per_10_shares"]:
                            info["dividend_per_10_shares"] = val
                            n = _num(val)
                            if n is not None:
                                info["dividend_per_share"] = f"{n / 10:.4f}".rstrip("0").rstrip(".")

                    # Stock bonus (送红股) per 10 shares
                    if _fuzzy_label(label, ["每10股送红股数", "送红股数", "送股数"]):
                        if re.search(r"\d", val) and not info["stock_bonus_per_10"]:
                            info["stock_bonus_per_10"] = val

                    # Capitalization of capital reserve (转增) per 10 shares
                    if _fuzzy_label(label, ["每10股转增数", "转增数", "每10股转增"]):
                        if re.search(r"\d", val) and not info["capitalization_per_10"]:
                            info["capitalization_per_10"] = val

                    # Total cash dividend (prefer 合计 over 现金分红金额).
                    # Exclude MULTI-YEAR cumulative figures ("最近三个会计年度累计现金
                    # 分红金额") which would otherwise be mistaken for the current-year
                    # dividend — e.g. 白银有色 paid nothing in 2025 but reports a 3-year
                    # cumulative of 54.8M.
                    _is_cumulative = any(x in label for x in
                                         ("累计", "三个会计年度", "近三年", "最近三", "三年"))
                    if (_fuzzy_label(label, ["合计分红金额", "现金分红金额"])
                            and "比率" not in label and not _is_cumulative):
                        if re.search(r"\d", val) and not info["total_dividend"]:
                            info["total_dividend"] = val
                            info["total_dividend_unit"] = unit or "元"

                    # Payout ratio
                    if _fuzzy_label(label, ["净利润的比率", "分红比率", "派息比率", "payout"]):
                        if re.search(r"\d", val) and not info["payout_ratio"]:
                            info["payout_ratio"] = val

            # ── Explicit zero / not-applicable detection ─────────────────────────
            # 1) Company ticked "√不适用" for the entire profit distribution plan.
            #    Pattern: "利润分配及资本公积金转增股本预案 □适用 √不适用"
            #    Seen in SMIC and other non-dividend companies on A-share reports.
            if re.search(r"利润分配[^√]{0,30}√不适用", page_text):
                if not info["total_dividend"]:       info["total_dividend"]       = "0"
                if not info["dividend_per_share"]:   info["dividend_per_share"]   = "0"
                if not info["stock_bonus_per_10"]:   info["stock_bonus_per_10"]   = "0"
                if not info["capitalization_per_10"]:info["capitalization_per_10"]= "0"
                if not info["payout_ratio"]:         info["payout_ratio"]         = "0"

            # 2) Explicit text statements for individual components
            if not info["stock_bonus_per_10"]:
                if re.search(r"不送红股|不进行送股|每10股送[红]?股.*?0[股]?|送股数.*?0", page_text):
                    info["stock_bonus_per_10"] = "0"
            if not info["capitalization_per_10"]:
                if re.search(r"不实施资本公积金转增|不以公积金转增|不进行.*转增|每10股转增.*?0[股]?|转增数.*?0", page_text):
                    info["capitalization_per_10"] = "0"

            # ── Text-based fallbacks for fields not found in tables ────────────
            if not info["dividend_per_10_shares"]:
                # Priority 1: "全年" prefixed = full-year aggregate.
                #   ICBC: "全年派发现金股息合计每 10 股人民币 3.103 元"
                #   Note: PDF text may have spaces inside "每 10 股".
                _full_yr = re.search(
                    r"全年.{0,30}每\s*10\s*股(?:人民币)?\s*([0-9.]+)\s*元",
                    page_text,
                )
                if _full_yr:
                    v = _full_yr.group(1)
                    n = _num(v)
                    if n is not None:
                        info["dividend_per_10_shares"] = v
                        info["dividend_per_share"] = (
                            f"{n/10:.4f}".rstrip("0").rstrip(".")
                        )
                        if page_idx not in info["_pages"]:
                            info["_pages"].append(page_idx)

            if not info["dividend_per_10_shares"]:
                # Fallback: generic "每10股 X 元" (may capture interim only)
                m = re.search(
                    r"(?:合计)?每\s*10\s*股(?:人民币)?\s*([0-9.]+)\s*元",
                    page_text,
                )
                if m:
                    v = m.group(1)
                    n = _num(v)
                    if n is not None and not info["dividend_per_10_shares"]:
                        info["dividend_per_10_shares"] = v
                        info["dividend_per_share"] = (
                            f"{n/10:.4f}".rstrip("0").rstrip(".")
                        )
                        if page_idx not in info["_pages"]:
                            info["_pages"].append(page_idx)

            if not info["dividend_per_share"]:
                # Various bank/insurance formats for full-year per-share dividend
                for pat in [
                    # 平安: "全年股息每股现金人民币2.70元"
                    r"全年(?:股息|现金股息)每股(?:现金)?(?:人民币)?\s*([0-9.]+)\s*元",
                    # CMB: "全年每股现金分红2.016元"
                    r"全年每股现金分红\s*([0-9.]+)\s*元",
                    r"每股股息[^0-9]{0,10}([0-9.]+)",
                    # CMB table: "每股派息数（含税）  2.016"
                    r"每股派息数[^0-9]{0,10}([0-9.]+)",
                ]:
                    m = re.search(pat, page_text)
                    if m:
                        v = m.group(1)
                        if _num(v) and not info["dividend_per_share"]:
                            info["dividend_per_share"] = v
                            if page_idx not in info["_pages"]:
                                info["_pages"].append(page_idx)
                            break

            # Three-year dividend comparison table (bank disclosure style):
            # "年度 送红股 每股派息 转增 现金分红金额 归属净利 比率"
            # "2025（注） – 2.016 – 50,843 143,874 35.34"
            # Parse the latest year row: columns fixed-order when "净利润的比率" header exists.
            if "净利润的比率" in page_text:
                # Match: 20XX [optional footnote] – dividend – total attr_profit payout
                # Use the LAST match (most recent year at bottom of multi-year table)
                _row_m = None
                for _m_candidate in re.finditer(
                    r"\b(20\d{2})[^0-9\n]{0,10}"
                    r"[–－\-]\s*([0-9.]+)\s*[–－\-]\s*([0-9,，.]+)\s+[0-9,，.]+\s+([0-9.]+)",
                    page_text,
                ):
                    _row_m = _m_candidate   # keep the last (most recent year)
                if _row_m:
                    # Groups: 1=year, 2=div_per_share, 3=total_div, 4=payout_ratio
                    _dps = _row_m.group(2)
                    _tot = _row_m.group(3)
                    _pr  = _row_m.group(4)
                    if _num(_dps) and not info["dividend_per_share"]:
                        info["dividend_per_share"] = _dps
                    if _num(_tot) and not info["total_dividend"]:
                        info["total_dividend"] = _tot
                        # This table format is used by large A+H banks that report in
                        # 百万元.  Only use the page-level unit if it is more specific
                        # than the bare "元" (which means "no explicit header found").
                        info["total_dividend_unit"] = (
                            unit if unit not in ("元", "") else "百万元"
                        )
                    if _num(_pr) and not info["payout_ratio"]:
                        info["payout_ratio"] = _pr
                    if not info["stock_bonus_per_10"]:
                        info["stock_bonus_per_10"] = "0"
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)

            # Full-year aggregate stated in prose with an explicit payout ratio, e.g.
            # 雅戈尔: "公司2025年度向全体股东共派发现金红利人民币1,995,549,220.52元
            #         （含税），占本年度归属于上市公司股东的净利润的比例为81.54%"
            # The same page often lists smaller interim/quarterly "共派发现金红利"
            # amounts, so we ONLY trust the one tied to the "占…净利润…比例" clause.
            if not info["total_dividend"] or not info["payout_ratio"]:
                _fy = re.search(
                    r"共派发现金红利(?:人民币)?\s*([0-9][0-9,，.]*)\s*元"
                    r"[^。]{0,30}?占[^。]{0,40}?净利润[^。]{0,12}?比例为\s*([0-9.]+)\s*%",
                    page_text,
                )
                if _fy:
                    if not info["total_dividend"] and _num(_fy.group(1)):
                        info["total_dividend"]      = _fy.group(1)
                        info["total_dividend_unit"] = "元"
                    if not info["payout_ratio"]:
                        info["payout_ratio"] = _fy.group(2)
                    if not info["stock_bonus_per_10"] and not re.search(r"送红股|送股", page_text):
                        info["stock_bonus_per_10"] = "0"
                    if not info["capitalization_per_10"] and re.search(r"不[以进].{0,8}转增", page_text):
                        info["capitalization_per_10"] = "0"
                    if page_idx not in info["_pages"]:
                        info["_pages"].append(page_idx)

            if not info["total_dividend"]:
                # "预计派发47,210,862.3元（含税）"
                m = re.search(r"预计派发\s*([0-9,，.]+)\s*元", page_text)
                if m:
                    v = m.group(1)
                    if _num(v):
                        info["total_dividend"] = v
                        info["total_dividend_unit"] = "元"
                        if page_idx not in info["_pages"]:
                            info["_pages"].append(page_idx)

            if not info["total_dividend"]:
                # Banks: "总派息额约人民币1,105.93亿元" or "派息总额约人民币601.97亿元"
                # ICBC has MULTIPLE occurrences (interim + final + full-year) on the
                # same page — take the LAST match which is the full-year aggregate.
                _td_matches = re.findall(
                    r"(?:总派息额|派息总额)[^0-9]{0,8}([0-9,，.]+)\s*(亿元|万元|元)",
                    page_text,
                )
                if _td_matches:
                    v, u = _td_matches[-1]   # last = full year
                    if _num(v):
                        info["total_dividend"]      = v
                        info["total_dividend_unit"] = u
                        if page_idx not in info["_pages"]:
                            info["_pages"].append(page_idx)

            # ── Annual cash-only dividend → infer stock_bonus = 0 ─────────────
            # When a bank/company announces ANNUAL cash dividends ("全年派发现金股息")
            # with no mention of stock bonus, it is implicitly 0.
            if "全年派发现金股息" in page_text or "全年现金股息" in page_text:
                if not re.search(r"送红股|送股", page_text):
                    if not info["stock_bonus_per_10"]:
                        info["stock_bonus_per_10"] = "0"

            # ── A+H companies: sum interim + final dividend totals ─────────────
            # 平安 style on the same page:
            #   "2025年中期股息...共计人民币17,202,259,895.25元（含税）"
            #   "2025年末期股息派发总额为人民币31,688,373,491.25元（含税）"
            # Anchor to the REPORT YEAR so we don't accidentally pick up prior-year amounts.
            if not info["total_dividend"] and "中期" in page_text and "末期" in page_text:
                # Match interim: "中期股息...共计人民币[\n]17,202,...元"
                # Allow a newline between "人民币" and the number (text wraps in PDF)
                _interim_all = re.findall(
                    r"中期股息.{0,150}共计(?:人民币)?[\s]*([0-9,，.]+)[\s]*元",
                    page_text, re.DOTALL,
                )
                # Restrict to 8+ digit numbers (avoid matching per-share figures like 0.95)
                _interim_all = [v for v in _interim_all if _num(v) and _num(v) >= 1e7]
                # Final total: "末期股息派发总额为人[换行]民币31,688,...元"
                # Note: pdfplumber sometimes wraps mid-word (e.g. "人\n民币"),
                # so we match "总额" and then skip ANY content to the large number.
                _final_m = re.search(
                    r"末期股息(?:派发)?总额[\s\S]{0,40}?([0-9]{2,}[0-9,，.]*)\s*元",
                    page_text,
                )
                # Use the LAST interim match (most recent) and the final match
                if _interim_all and _final_m:
                    _vi = _num(_interim_all[-1])
                    _vf = _num(_final_m.group(1))
                    if _vi is not None and _vf is not None:
                        _total_yuan = _vi + _vf
                        info["total_dividend"]      = f"{_total_yuan:,.2f}"
                        info["total_dividend_unit"] = "元"
                        if page_idx not in info["_pages"]:
                            info["_pages"].append(page_idx)

            # ── A+H cash-only dividend: infer stock_bonus=0 and cap=0 ──────────
            # When an A+H company announces only cash dividends (中期 + 末期) with
            # no mention of 送红股 or 转增, the distribution is cash-only.
            if ("中期股息" in page_text or "末期股息" in page_text):
                if not re.search(r"送红股|转增股本|转增资本", page_text):
                    if not info["stock_bonus_per_10"]:
                        info["stock_bonus_per_10"] = "0"
                    if not info["capitalization_per_10"]:
                        info["capitalization_per_10"] = "0"

    return info


# ── Director / board composition extraction ───────────────────────────────────

def extract_directors(pdf_source, max_pages: int = 80) -> dict:
    """
    Extract current board directors from the 董事和高级管理人员 salary table.

    Strategy
    --------
    1. Find the salary table (header: 姓名 | 职务 | … | 薪酬总额 | 是否关联方).
       - Keep only rows where 职务 contains a director keyword.
       - Drop rows where the name contains a departure keyword (已离任/已辞职/…).
    2. Find the attendance table whose col[1] values are '是'/'否'.
       - Build an independence_map {name: is_independent_bool}.
    3. Cross-reference: classify each director.
       - Map from attendance table overrides role-based inference.
       - '职工代表' in role → employee-representative non-independent director.

    Returns
    -------
    {
        "directors": [{"name", "role", "type", "salary_wan"}, …],
        "independence_ratio": "3/9 (33%)",
        "_page": <0-based page index of salary table, -1 if not found>
    }
    """
    DEPARTURE    = ("已离任", "已辞职", "已免职", "已去职", "已退休")
    STATUS_GONE  = ("离任",)  # values in 任职状态 column that mean departed

    target = _open_pdf(pdf_source)
    result: dict = {"directors": [], "independence_ratio": "", "_page": -1}

    raw_salary_rows: list[tuple[str, str, str, str]] = []  # (name, role, salary, salary_unit)
    independence_map: dict[str, bool] = {}             # clean_name → True if independent
    # Accumulate page texts during main loop to avoid re-opening the PDF for the
    # independence ratio text fallback (which would mean a second full-doc scan).
    _board_texts: list[str] = []

    with pdfplumber.open(target) as pdf:
        for page_idx, page in enumerate(pdf.pages[:max_pages]):
            page_text_d = page.extract_text() or ""
            if "独立" in page_text_d or "董事会" in page_text_d:
                _board_texts.append(page_text_d)
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue
                header = [_clean(c) for c in (table[0] or [])]
                header_str = " ".join(header)

                # ── Salary table ───────────────────────────────────────────────
                if "姓名" in header_str and "职务" in header_str and (
                        "薪酬" in header_str or "报酬" in header_str):
                    # ── Dynamic column detection ───────────────────────────────
                    name_col   = next((i for i, h in enumerate(header) if "姓名" in h), 0)
                    role_col   = next((i for i, h in enumerate(header) if "职务" in h), 1)
                    # 任职状态 column (present in some formats)
                    status_col = next((i for i, h in enumerate(header)
                                       if "任职" in h or "状态" in h), -1)
                    # Salary: has 薪酬/报酬 but NOT 关联
                    salary_col = next(
                        (i for i, h in enumerate(header)
                         if ("薪酬" in h or "报酬" in h) and "关联" not in h),
                        -1,
                    )
                    # Detect salary unit from column header.
                    # Chinese executive pay is almost always disclosed in 万元;
                    # override only when the header explicitly says otherwise.
                    salary_unit = "万元"
                    if 0 <= salary_col < len(header):
                        _sh = header[salary_col]
                        if "亿元" in _sh:
                            salary_unit = "亿元"
                        elif "千元" in _sh:
                            salary_unit = "千元"
                        elif "元" in _sh and "万" not in _sh:
                            salary_unit = "元"

                    if result["_page"] == -1:
                        result["_page"] = page_idx

                    for row in table[1:]:
                        cells = [_clean(c) for c in (row or [])]
                        if not cells or len(cells) <= role_col:
                            continue
                        raw_name = cells[name_col]
                        role     = cells[role_col]

                        # Skip summary rows (name is "合计" etc.)
                        if _fuzzy_label(raw_name, ["合计"]):
                            continue

                        # Skip departed — check 任职状态 column first, then name suffix
                        if status_col >= 0 and status_col < len(cells):
                            if any(s in cells[status_col] for s in STATUS_GONE):
                                continue
                        elif any(kw in raw_name for kw in DEPARTURE):
                            continue

                        # Director role check:
                        # Strip "董事会" (as a noun meaning "the board") before checking
                        # so "董事会秘书" won't match "董事".
                        role_for_check = role.replace("董事会", "")
                        if "董事" not in role_for_check:
                            continue   # not a director role

                        salary = cells[salary_col] if 0 <= salary_col < len(cells) else ""
                        raw_salary_rows.append((raw_name, role, salary, salary_unit))

                # ── Attendance / independence table ────────────────────────────
                # Signature: col[0]=director name, col[1]='是' or '否', col[2..]=numbers
                if len(table) >= 2:
                    data_rows = [r for r in table if r and _clean(r[0])]
                    for row in data_rows:
                        cells = [_clean(c) for c in row]
                        if len(cells) >= 3 and cells[1] in ("是", "否"):
                            # Make sure remaining cells are numeric (attendance counts)
                            rest = [cells[j] for j in range(2, min(5, len(cells)))]
                            if any(re.match(r"^\d+$", v) for v in rest if v):
                                name_raw = cells[0]
                                # Normalise name (remove spaces added by PDF extraction)
                                name_clean = name_raw.replace(" ", "")
                                # Remove departure annotations
                                for kw in DEPARTURE:
                                    name_clean = name_clean.replace(kw, "").replace("（）", "")
                                name_clean = name_clean.strip()
                                if name_clean:
                                    independence_map[name_clean] = (cells[1] == "是")

    # ── Deduplicate salary rows by name (keep first occurrence) ──────────────────
    seen: set[str] = set()
    for raw_name, role, salary, salary_unit in raw_salary_rows:
        # Clean name: remove departure suffix & extra spaces
        clean = raw_name.replace(" ", "")
        for kw in DEPARTURE:
            clean = clean.replace(kw, "").replace("（）", "")
        clean = clean.strip()
        if clean in seen:
            continue
        seen.add(clean)

        # ── Classify director type ────────────────────────────────────────────
        # Priority: (1) attendance table, (2) explicit "独立" in role, (3) non-independent
        is_indep = independence_map.get(clean)
        if is_indep is None:
            is_indep = "独立" in role

        if is_indep:
            d_type = "Independent Director"
        elif "职工代表" in role:
            d_type = "Non-Independent Director (Employee Rep.)"
        else:
            d_type = "Non-Independent Director"

        salary_yuan = _to_yuan_str(salary, salary_unit) if salary else "—"
        result["directors"].append({
            "name":        raw_name.strip(),
            "role":        role,
            "type":        d_type,
            "salary_wan":  salary,         # raw value as extracted (for reference)
            "salary_yuan": salary_yuan,    # normalized CNY amount, western notation
        })

    # ── Independence ratio ─────────────────────────────────────────────────────
    total = len(result["directors"])
    if total:
        indep = sum(1 for d in result["directors"] if d["type"] == "Independent Director")
        pct   = f"{indep / total * 100:.0f}%"
        result["independence_ratio"] = f"{indep}/{total} ({pct})"

    # Text fallback for A+H large companies (no structured directors table):
    # "董事会现有15名成员，其中执行董事5名、非执行董事4名、独立非执行董事6名"
    # Uses _board_texts collected during the main loop — NO second PDF open.
    if not result["independence_ratio"]:
        for _pt3 in _board_texts:
            _mt = re.search(r"董事会(?:现有|共有|合计|由|共)?\s*(\d+)\s*名(?:成员|董事)", _pt3)
            # Independent-director count appears in either order:
            #   "独立董事3名"  OR  "3名独立董事" / "与3名独立董事" (雅戈尔).
            _mi = (re.search(r"独立(?:非执行)?董事\s*(\d+)\s*名", _pt3)
                   or re.search(r"(\d+)\s*名独立(?:非执行)?董事", _pt3))
            if _mt and _mi:
                _tot = int(_mt.group(1))
                _ind = int(_mi.group(1))
                if 1 <= _ind <= _tot <= 30:
                    _pct = f"{_ind / _tot * 100:.0f}%"
                    result["independence_ratio"] = f"{_ind}/{_tot} ({_pct})"
                    break

    return result


# ── Text-regex fallbacks ──────────────────────────────────────────────────────

def _get_company_name(text: str) -> str:
    return _find_re(
        [
            # Highest priority: explicit formal name declaration
            r"法定中文名称[：:]\s*(.{2,30}(?:股份|集团|有限)(?:公司)?)",
            # Standard A-share formats
            r"公司(?:的)?中文名称\s*[：:]?\s*(.{2,30}(?:股份|集团|有限)(?:公司)?)",
            r"公司(?:中文)?名称[：:]\s*(.{2,30}(?:股份|集团|有限)(?:公司)?)",
            # A+H report footer: "二零二五年年报 中国平安保险（集团）股份有限公司"
            r"年(?:度)?年报\s+(.{5,40}?(?:股份有限公司|集团有限公司))",
            # A+H glossary: "公司、 指 中国平安保险（集团）股份有限公司"
            r"公司[、，][^指]{0,30}指\s+(.{5,40}?(?:股份有限公司|集团有限公司|有限责任公司))",
            # Short name — stop at semicolon / Chinese semicolon / bracket (avoids
            # capturing "招商银行；股票代码：" when the line is "A股简称：招商银行；代码：600036")
            r"公司(?:的)?(?:中文)?简称\s*[：:]\s*([^；;\s（(]{2,10})",
            r"股票简称[：:]\s*([^；;\s（(]{2,10})",
            r"证券简称[：:]\s*([^；;\s（(]{2,10})",
        ],
        text,
    )


def _get_ticker(text: str) -> str:
    return _find_re(
        [
            r"公司代码[：:\s]+(\d{6})",
            r"股票代码[：:\s]+(\d{6})",
            r"股票代碼[：:\s]+(\d{6})",     # Traditional Chinese (招商银行 cover)
            r"证券代码[：:\s]+(\d{6})",
            # "(601318.SH)" / "(600036.SH)" style — A+H listed companies
            r"[（(](\d{6})\.(SH|SZ|BJ)[）)]",
        ],
        text,
    )


def _get_report_year(text: str) -> str:
    # Despace first so spaced covers like "2025\n年 度报 告" (PyMuPDF layout) →
    # "2025年度报告" are matched, and the cover/title year is found (it appears at
    # the very start of the document) before any in-body reference to another year.
    flat = text.replace(" ", "").replace("\n", "")
    return _find_re(
        [
            # Matches BOTH "2025年度报告" (single 年度, as on 雅戈尔's cover) and
            # "2025年年度报告" (the more common double form) — leftmost wins.
            r"(\d{4})年年?度报告",
            r"(\d{4})年报",
        ],
        flat,
    ) or _find_re(
        [r"(\d{4})年(?:度)?年(?:度)?报(?:告)?", r"(\d{4})年度报告"],
        text,
    )


def _norm_opinion(s: str) -> str:
    """Normalise a raw opinion phrase to one of the canonical labels."""
    if "强调事项段" in s or "持续经营重大不确定性" in s:
        return "带强调事项段的无保留意见"
    if "标准无保留意见" in s:
        return "标准无保留意见"
    if "无保留意见" in s:
        return "无保留意见"
    if "无法表示意见" in s:
        return "无法表示意见"
    if "否定意见" in s:
        return "否定意见"
    if "保留意见" in s:
        return "保留意见"
    return "—"


def _get_audit_opinion(text: str) -> str:
    """Classify the CURRENT-YEAR financial-statement audit opinion.

    Two failure modes this guards against:
      • Leftmost-alternation bug: a bare "无保留意见" earlier in the doc beating the
        fuller "带强调事项段的无保留意见" (*ST椰岛).
      • Picking up the WRONG opinion from context that describes a *prior year* or
        the *internal-control* report, e.g. *ST正平 whose 2025 financial opinion is
        "带强调事项段的无保留意见" but which also says "公司2024年度财务报表被出具无法
        表示意见的审计报告，2024年度内部控制被出具否定意见".

    Strategy: anchor on the auditor's active issuance of the FINANCIAL-statement
    report — "（为本公司）出具了 <opinion> 的审计报告" — which refers to the current
    year. Most-specific alternatives are listed first so they win at a given match
    position. Prior-year disclosures use the passive "被出具" / a "20XX年度" prefix
    and internal-control ones say "内部控制…出具", so they are excluded.
    """
    flat = text.replace(" ", "").replace("\n", "")
    # Most-specific → least-specific. Note the emphasis variant tolerates inserted
    # clauses (椰岛: "带有强调事项段、持续经营重大不确定性段落…的无保留意见").
    OPN = (r"带强调事项段的无保留意见"
           r"|带有?强调事项段[^。]{0,80}?无保留意见"
           r"|标准的?无保留意见"
           r"|无保留意见"
           r"|无法表示意见"
           r"|否定意见"
           r"|保留意见")

    # Try, in order of confidence, declarations that refer to the CURRENT-YEAR
    # FINANCIAL-statement opinion. We never use a bare leftmost match, which would
    # pick up prior-year context (正平: 2024 内控 "否定意见") or strip the "标准"
    # qualifier. The internal-control opinion uses "审计报告意见类型" (note the extra
    # 报告), so the financial "审计意见类型" anchor below does not catch it.
    for pat in (
        r"出具了?(" + OPN + r")的(?:标准)?审计报告",          # 椰岛/正平/雅戈尔/白银
        r"为本公司出具了?(" + OPN + r")",
        r"(?<!报告)审计意见类型[：:]?\s*(" + OPN + r")",        # 莱茵 (审计意见类型 标准的无保留意见)
    ):
        m = re.search(pat, flat)
        if m:
            return _norm_opinion(m.group(1))

    # Last-resort priority scan (whole doc). Emphasis/going-concern → 带强调事项段.
    if "无保留意见" in flat:
        if "强调事项段" in flat:
            return "带强调事项段的无保留意见"
        if "标准无保留意见" in flat or "标准的无保留意见" in flat:
            return "标准无保留意见"
        return "无保留意见"
    return "—"


def _get_eps_text(text: str) -> str:
    return _find_re(
        [
            # Split-layout summary/income tables: label then "（元／股）" unit then the
            # value on a following line, e.g. "基本每股收益（元／股）\n-0.06".
            # Allow up to 8 non-digit chars (incl. the newline) between unit and value.
            r"基本每股收益[（(]元[／/]股[)）][^0-9\-−]{0,8}([−\-]?[0-9]+\.[0-9]+)",
            # Skip optional footnote ref like "（6）" before the actual number.
            # Pattern: "基本每股收益" + optional（N）footnote + whitespace + number
            r"基本每股收益(?:[（(]\s*\d+\s*[）)])?\s*([−\-]?[0-9][0-9.]*)",
            r"每股收益[（(]基本[)）](?:[（(]\s*\d+\s*[）)])?\s*([−\-]?[0-9][0-9.]*)",
        ],
        text,
    )


# ── Master extraction ─────────────────────────────────────────────────────────

def extract_all(
    text: str,
    tables: dict | None = None,
    auditor: dict | None = None,
    dividend: dict | None = None,
    directors: dict | None = None,
    year: str = "2025",
) -> dict:
    """
    Build the final extraction dict.
    Priority: structured table data → text regex fallback.
    """
    acc      = (tables    or {}).get("accounting", [])
    ind      = (tables    or {}).get("indicators", [])
    acc_unit = (tables    or {}).get("accounting_unit", "元")
    aud      = auditor   or {}
    div      = dividend  or {}
    dirs     = directors or {}

    # ── Fallback unit detection from full text ────────────────────────────────
    # Large A+H companies (banks, insurers) have no proper table rows; their unit
    # appears as "(人民币百万元)" in body text rather than "单位：万元".
    if acc_unit == "元" and not acc:
        # Search the FULL extracted text — large A+H companies (banks, insurers)
        # declare "(人民币百万元)" on their financial-summary page, which may be
        # well past the first 5000 chars.
        for u in ("百万元", "亿元", "万元"):
            _m = re.search(r"[（(](?:人民币)?(" + re.escape(u) + r")[，,）)\s]", text)
            if _m:
                acc_unit = _m.group(1)
                break

    def from_acc(fragments):
        return _table_lookup(acc, fragments, year)

    def from_ind(fragments):
        return _table_lookup(ind, fragments, year)

    def _fmt(val, unit):
        if not val or val == "—":
            return val or "—"
        return f"{val} {unit}" if unit and unit != "元" else val

    # ── Company / report ──────────────────────────────────────────────────────
    company     = _get_company_name(text)
    report_year = _get_report_year(text) or year

    # ── Audit ─────────────────────────────────────────────────────────────────
    audit_opinion = _get_audit_opinion(text)

    auditor_name = aud.get("auditor") or _find_re(
        [
            r"审计机构[：:]\s*(.{2,30}会计师事务所)",
            r"聘请\s*(.{2,30}会计师事务所)",
            r"(.{2,30}会计师事务所)(?:（特殊普通合伙）)?\s*出具",
        ],
        text,
    )

    audit_fee_val  = aud.get("audit_fee", "")
    audit_fee_unit = aud.get("audit_fee_unit", "万元")
    audit_fee      = _to_yuan_str(audit_fee_val, audit_fee_unit) if audit_fee_val else "—"

    ic_fee_val  = aud.get("ic_audit_fee", "")
    ic_fee_unit = aud.get("ic_audit_fee_unit", "万元")
    ic_audit_fee = _to_yuan_str(ic_fee_val, ic_fee_unit) if ic_fee_val else "—"

    # ── Net profit (always 归属于上市公司股东/母公司股东的净利润) ─────────────
    # IMPORTANT: a value extracted from the parsed summary table is in `acc_unit`,
    # but a value pulled from prose / the financial statements carries its OWN unit.
    # Conflating the two caused net profit to be multiplied by 10,000 (a 万元 unit
    # picked up elsewhere in the document being applied to an already-元 figure) —
    # e.g. 雅戈尔 net profit appeared as 24.47 *trillion* instead of 2.45 billion.
    net_profit = from_acc([
        "归属于上市公司股东的净利润",
        "归属于母公司所有者的净利润",
        "归属于母公司股东的净利润",   # Insurance / holding companies
        "归属于本行股东的净利润",     # Commercial banks (CMB, ICBC style)
        "归属于上市公司股东的净利",
    ])
    np_unit = acc_unit if net_profit else "元"

    if not net_profit:
        # (a) Narrative with an EXPLICIT unit — the most reliable source for summary
        #     reports (摘要) where the annual table cells are split across lines and
        #     can't be parsed, e.g. *ST正平:
        #       "归属于上市公司股东的净利润为-14,165.93万元"
        #     Also handles 雅戈尔's "实现归属于上市公司股东的净利润244,733.92万元".
        _flat = text.replace(" ", "").replace("\n", "")
        _mnp = re.search(
            r"归属于(?:上市公司|母公司|本行)(?:所有者|股东)?的净利润[为约是达]?\s*"
            r"(-?[0-9][0-9,，.]*)\s*(万元|亿元)",
            _flat,
        )
        if _mnp and _num(_mnp.group(1)) is not None:
            net_profit = _mnp.group(1)
            np_unit    = _mnp.group(2)

    if not net_profit:
        # (b) Financial-statement / cross-reference text — these are always in 元.
        net_profit = _find_re(
            [
                # Dividend section cross-reference
                r"合并报表中归属于上市公司普通股股东的净利润[^0-9]{0,5}([0-9,，.]+)",
                # Bank text layout: "归属于本行/母公司股东的净利润  368,562 …"
                r"归属于本行股东的净利润\s+([0-9,，.]+)",
                r"归属于母公司股东的净利润\s+([0-9,，.]+)",
                r"归属于上市公司股东的净利润\s+([0-9,，.]+)",
            ],
            text,
        )
        if net_profit and net_profit != "—":
            np_unit = "元"

    # ── EPS ──────────────────────────────────────────────────────────────────
    eps = from_ind(["基本每股收益", "每股收益（基本）"]) or _get_eps_text(text)

    # ── Dividend ──────────────────────────────────────────────────────────────
    # Per-share dividend from the distribution table (每10股派息数 / 10)
    dividend_per_share = div.get("dividend_per_share", "")
    if not dividend_per_share:
        # Legacy regex fallback: "每10股派发现金红利0.6元"
        d10 = _find_re([r"每10股派(?:发)?现金[^0-9]{0,3}([0-9.]+)\s*元"], text)
        if d10 != "—":
            n = _num(d10)
            dividend_per_share = f"{n/10:.4f}".rstrip("0").rstrip(".") if n else "—"

    total_dividend = div.get("total_dividend", "")
    total_div_unit = div.get("total_dividend_unit", "元")

    # Stock bonus and capitalization per 10 shares
    stock_bonus_per_10   = div.get("stock_bonus_per_10", "")
    capitalization_per_10 = div.get("capitalization_per_10", "")
    payout_ratio = div.get("payout_ratio", "")

    # Explicit "no stock bonus / no capital-reserve transfer" statements, e.g.
    # 雅戈尔: "本年度不送红股，也不以资本公积金转增股本".
    if not stock_bonus_per_10 and re.search(r"不(?:进行|予)?送(?:红)?股", text):
        stock_bonus_per_10 = "0"
    if not capitalization_per_10 and re.search(
            r"不(?:以|用|进行|予)[^。\n]{0,10}(?:资本)?公积金转增|不(?:进行|予)?转增股本", text):
        capitalization_per_10 = "0"

    # ── Explicit "no distribution" detection ──────────────────────────────────
    # When the company states it will NOT pay a cash dividend for the year, the
    # current-year dividend is 0 — do NOT let a stray 3-year-cumulative figure or
    # similar leak through (e.g. 白银有色: "2025年度拟不进行现金分红").
    _no_div = bool(re.search(
        r"(?:拟?不进行|不予|本年度不|年度拟不|拟?不实施)[^。\n]{0,6}"
        r"(?:现金分红|利润分配|现金利润分配|分配预案)",
        text,
    ))
    if _no_div and not total_dividend:
        total_dividend = "0"
        total_div_unit = "元"
        if not dividend_per_share:    dividend_per_share    = "0"
        if not stock_bonus_per_10:    stock_bonus_per_10    = "0"
        if not capitalization_per_10: capitalization_per_10 = "0"
        if not payout_ratio:          payout_ratio          = "0"

    total_dividend_fmt = _to_yuan_str(total_dividend, total_div_unit) if total_dividend else "—"

    # Payout ratio: prefer table value, otherwise calculate
    if not payout_ratio and total_dividend and net_profit:
        td  = _num(total_dividend)
        np_ = _num(net_profit)
        if td is not None and np_ and np_ > 0:
            # Normalise both to 元 so units cancel correctly. Net profit carries its
            # own unit (np_unit), which is NOT necessarily the summary-table unit.
            td_yuan  = td  * _unit_multiplier(total_div_unit)
            np_yuan  = np_ * _unit_multiplier(np_unit)
            if np_yuan > 0:
                payout_ratio = f"{td_yuan / np_yuan * 100:.2f}"
    payout_ratio_fmt = f"{payout_ratio}%" if payout_ratio and "%" not in payout_ratio else payout_ratio

    # ── Balance sheet ─────────────────────────────────────────────────────────
    total_assets = from_acc(["总资产", "资产总计", "资产总额"])
    ta_unit = acc_unit if total_assets else "元"
    if not total_assets:
        # (a) Narrative with an EXPLICIT unit — for summary reports whose annual
        #     table cells are split across lines, e.g. *ST正平:
        #       "本期末资产总额731,246.84万元" (= 7.31 billion 元).
        _flat = text.replace(" ", "").replace("\n", "")
        _mta = re.search(
            r"(?:本期末)?(?:资产总额|资产总计|总资产)[为约达]?\s*"
            r"([0-9][0-9,，.]*)\s*(万元|亿元)",
            _flat,
        )
        if _mta and _num(_mta.group(1)) is not None:
            total_assets = _mta.group(1)
            ta_unit      = _mta.group(2)
    if not total_assets:
        # (b) Text fallback (figures here are in 元).  Require ≥6 digit characters
        #     before any decimal to avoid matching ratios like "总资产回报率 1".
        total_assets = _find_re(
            [
                # Direct "总资产 13,070,523" text line (bank summary pages)
                r"(?:^|[\n\r])总资产\s+([0-9][0-9,，]{5,}(?:\.[0-9]+)?)",
                # Standard "资产总计" label followed by large number
                r"资产总计[^0-9\-−]{0,10}([0-9][0-9,，]{5,}(?:\.[0-9]+)?)",
                # 运达能源 style: "资产总额（元） 53,484,535,189.74"
                r"资产总额[^0-9\-−]{0,10}([0-9][0-9,，]{5,}(?:\.[0-9]+)?)",
                # Narrative "达53.48万亿元" → too imprecise; only use as last resort
                r"总资产[^0-9\-−]{0,5}([0-9][0-9,，]{5,}(?:\.[0-9]+)?)",
            ],
            text,
        )
        if total_assets and total_assets != "—":
            ta_unit = "元"

    ticker = _get_ticker(text)

    return {
        "Ticker":                ticker,
        "Company":               company,
        "Report Year":           report_year,
        # Audit
        "Audit Opinion":         audit_opinion,
        "Auditor":               auditor_name,
        "Audit Fee":             audit_fee,
        "Internal Control Fee":  ic_audit_fee,
        # Financials
        "Net Profit":            _to_yuan_str(net_profit, np_unit) if net_profit else "—",
        "Basic EPS":             eps,
        "Dividend per Share":         dividend_per_share or "—",
        "Total Dividend":             total_dividend_fmt or "—",
        "Payout Ratio":               payout_ratio_fmt or "—",
        "Stock Bonus per 10 Shares":  stock_bonus_per_10 or "—",
        "Capitalization per 10 Shares": capitalization_per_10 or "—",
        # Balance sheet
        "Total Assets":          _to_yuan_str(total_assets, ta_unit) if total_assets else "—",
        # Board composition
        "Independence Ratio":    dirs.get("independence_ratio") or "—",
        # Internal metadata (not shown in UI)
        "_acc_unit":             acc_unit,
    }


def print_results(data: dict) -> None:
    w = 26
    print("\n" + "=" * 58)
    print("  EXTRACTION RESULTS")
    print("=" * 58)
    for key, val in data.items():
        if key.startswith("_"):
            continue
        ok = "✓" if val and val != "—" else "✗"
        print(f"  {ok}  {key:<{w}} {val}")
    print("=" * 58)
    found = sum(1 for k, v in data.items() if not k.startswith("_") and v and v != "—")
    total = sum(1 for k in data if not k.startswith("_"))
    print(f"  Found {found}/{total} fields\n")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Extract key data from a Chinese annual report PDF")
    parser.add_argument("pdf", nargs="?", help="PDF path")
    parser.add_argument("--pages", type=int, default=120)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--save-text", metavar="FILE")
    args = parser.parse_args()

    pdf_path = args.pdf or input("Enter PDF path: ").strip().strip('"\'')
    if not pdf_path:
        sys.exit(0)

    print(f"\nReading: {pdf_path}", file=sys.stderr)
    text      = extract_text(pdf_path, max_pages=args.pages)
    tables    = extract_financial_tables(pdf_path, max_pages=args.pages)
    auditor   = extract_auditor_info(pdf_path, max_pages=args.pages)
    dividend  = extract_dividend_info(pdf_path, max_pages=args.pages)
    directors = extract_directors(pdf_path, max_pages=args.pages)

    if args.save_text:
        Path(args.save_text).write_text(text, encoding="utf-8")

    data = extract_all(text, tables=tables, auditor=auditor, dividend=dividend,
                       directors=directors)

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print_results(data)
        out = Path(pdf_path).with_suffix(".json")
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  Results → {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
