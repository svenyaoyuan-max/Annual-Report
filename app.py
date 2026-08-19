"""
Index Fund Portfolio — a dollar-cost-averaging tracker for SPY & QQQ.

Single-file Streamlit app.

    Client :  <url>/?c=<token>   read-only dashboard (optional PIN)
    Admin  :  <url>/             password login, full console

Run locally:   streamlit run app.py
Everything (storage, pricing, math, UI) lives in this one file. Data is stored
as JSON documents behind a pluggable backend (local files, or a private GitHub
data repo when configured in secrets) — see the DATA LAYER section.
"""
from __future__ import annotations

import os
import json
import secrets
import datetime as dt
import math

import bcrypt
import streamlit as st
import plotly.graph_objects as go

# ============================================================= CONFIG
st.set_page_config(page_title="Index Fund Portfolio", page_icon="📈",
                   layout="wide", initial_sidebar_state="collapsed")

INDEX_NAME = {"SPY": "S&P 500", "QQQ": "Nasdaq 100"}
FUNDS = list(INDEX_NAME.keys())
BLUE, ORANGE, GRID, MUTED = "#2a78d6", "#eb6834", "#e1e0d9", "#898781"


# Fund fundamentals shown on the client dashboard. These are static reference
# figures — edit the numbers here to update what clients see (weights in %).
FUND_FACTS = {
    "SPY": {
        "stats": [
            ("Index P/E", "25.75"),
            ("Price / Cash Flow", "18.80"),
            ("Price / Book", "5.39"),
            ("Return on Equity", "154.46%"),
            ("Dividend yield", "1.18% (est.)"),
            ("Expense ratio", "0.0945%"),
            ("Net assets (AUM)", "US$814.8 B"),
            ("Holdings", "503"),
        ],
        "holdings": [
            ("NVIDIA", 7.90), ("Apple", 6.79), ("Microsoft", 5.64), ("Amazon", 4.08),
            ("Alphabet A", 3.14), ("Broadcom", 3.00), ("Alphabet C", 2.52),
            ("Meta Platforms", 1.96), ("Eli Lilly", 1.46), ("Micron Technology", 1.46),
        ],
    },
    "QQQ": {
        "stats": [
            ("Index P/E", "33.10"),
            ("Price / Cash Flow", "24.60"),
            ("Price / Book", "8.20"),
            ("Return on Equity", "42.90%"),
            ("Dividend yield", "0.55% (est.)"),
            ("Expense ratio", "0.20%"),
            ("Net assets (AUM)", "US$360.0 B"),
            ("Holdings", "101"),
        ],
        "holdings": [
            ("NVIDIA", 9.80), ("Apple", 8.10), ("Microsoft", 7.60), ("Broadcom", 5.30),
            ("Amazon", 5.10), ("Meta Platforms", 3.80), ("Netflix", 3.10),
            ("Costco", 2.70), ("Tesla", 2.50), ("Alphabet A", 2.40),
        ],
    },
}


def hbar(rows, empty_text="Not configured."):
    """Horizontal weight bars for the Top-10 holdings card."""
    if not rows:
        return f"<div style='color:#898781;font-size:13px'>{empty_text}</div>"
    mx = max(w for _, w in rows) or 1
    out = ""
    for nm, w in rows:
        out += (f"<div class='bar'><span class='n'>{nm}</span>"
                f"<span class='track'><span class='fill' style='width:{w / mx * 100:.0f}%'></span></span>"
                f"<span class='pct'>{w:.2f}%</span></div>")
    return out


# ===================================================== INTERNATIONALISATION (i18n)
MON_EN = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

RANGE_LABELS = {
    "en": {"1M": "1M", "3M": "3M", "YTD": "YTD", "1Y": "1Y", "3Y": "3Y", "5Y": "5Y"},
    "zh": {"1M": "1个月", "3M": "3个月", "YTD": "年初至今",
           "1Y": "1年", "3Y": "3年", "5Y": "5年"},
}

STAT_LABEL_ZH = {
    "Index P/E": "指数市盈率 (P/E)",
    "Price / Cash Flow": "市现率 (P/CF)",
    "Price / Book": "市净率 (P/B)",
    "Return on Equity": "净资产收益率 (ROE)",
    "Dividend yield": "股息率",
    "Expense ratio": "费用率",
    "Net assets (AUM)": "资产规模 (AUM)",
    "Holdings": "持仓数量",
    "NAV": "单位净值 (NAV)",
}

HOLDING_ZH = {
    "NVIDIA": "英伟达", "Apple": "苹果", "Microsoft": "微软",
    "Amazon": "亚马逊", "Alphabet A": "谷歌 A", "Alphabet C": "谷歌 C",
    "Broadcom": "博通", "Meta Platforms": "Meta", "Eli Lilly": "礼来",
    "Micron Technology": "美光", "Netflix": "奈飞", "Costco": "好市多",
    "Tesla": "特斯拉",
}

TR = {
    "en": {
        "signed_in": "Signed in:", "subtitle": "Dollar-cost-averaging dashboard",
        "summary": "Portfolio summary · as of {d}",
        "current_value": "Current value", "shares_share": "{sh} shares · ${px} / share",
        "total_invested": "Total invested", "monthly_buys": "{n} monthly buys of ${amt}",
        "n_purchases": "{n} purchase(s)", "no_purchases": "no purchases yet",
        "unrealized": "Unrealized P&amp;L", "avg_cost": "avg cost ${c}",
        "total_return": "Total return", "price_only": "price-only basis",
        "dca_since": "DCA since {mon} {yr}",
        "mwr": "Money-weighted", "mwr_tag": "ann.", "mwr_sub": "annualized (money-weighted)",
        "mwr_wait": "annualizes after ~1 month",
        "pv_vs_inv": "Portfolio value vs amount invested",
        "amount_invested": "Amount invested", "portfolio_value": "Portfolio value",
        "price_buys": "{fund} price & your purchases",
        "price_wait": "Price history will appear once loaded.",
        "fund_price": "{fund} price", "your_buys": "Your buys", "avg_cost_line": "Avg cost ${c}",
        "hist_note": "Showing all {yr} yr of {fund} price history currently loaded — longer ranges fill in once more history is refreshed.",
        "bought": "Bought {sh} sh @ ${px}",
        "valuation": "Index valuation & fund facts", "top10": "Top 10 holdings", "not_conf": "Not configured.",
        "tx_history": "Transaction history", "no_tx": "No transactions yet.",
        "buy": "Buy", "sell": "Sell", "dca": "DCA",
        "order_type": "Order type", "executed": "Executed", "shares_lbl": "Shares",
        "fees": "Fees", "total_cost": "Total cost", "value_now": "Value now", "note_admin": "Note (admin):",
        "no_conf": "No trade confirmation attached to this transaction.",
        "pin_prompt": "Enter your PIN to view your portfolio", "pin_label": "PIN",
        "view_portfolio": "View my portfolio", "pin_wrong": "Incorrect PIN.",
        "link_invalid": "This link is not valid or has been deactivated. Please contact your administrator.",
        "no_price": "No price data yet for this fund.", "est": "(est.)",
    },
    "zh": {
        "signed_in": "已登录：", "subtitle": "定投（美元成本平均）仪表盘",
        "summary": "投资组合概览 · 截至 {d}",
        "current_value": "当前市值", "shares_share": "{sh} 份 · 每份 ${px}",
        "total_invested": "累计投入", "monthly_buys": "每月定投，共 {n} 笔，每笔 ${amt}",
        "n_purchases": "{n} 笔买入", "no_purchases": "暂无买入",
        "unrealized": "未实现盈亏", "avg_cost": "平均成本 ${c}",
        "total_return": "总回报率", "price_only": "仅按价格计算",
        "dca_since": "自 {yr} 年 {mon} 月起定投",
        "mwr": "资金加权回报", "mwr_tag": "年化", "mwr_sub": "年化（资金加权）",
        "mwr_wait": "约一个月后显示年化",
        "pv_vs_inv": "组合市值 vs 累计投入",
        "amount_invested": "累计投入", "portfolio_value": "组合市值",
        "price_buys": "{fund} 价格与买入记录",
        "price_wait": "价格历史加载后将在此显示。",
        "fund_price": "{fund} 价格", "your_buys": "买入点", "avg_cost_line": "平均成本 ${c}",
        "hist_note": "当前仅加载了 {fund} 近 {yr} 年的价格数据 —— 刷新更多历史后，更长周期会自动补全。",
        "bought": "买入 {sh} 份 @ ${px}",
        "valuation": "指数估值与基金概况", "top10": "前十大持仓", "not_conf": "暂未配置。",
        "tx_history": "交易记录", "no_tx": "暂无交易记录。",
        "buy": "买入", "sell": "卖出", "dca": "定投",
        "order_type": "订单类型", "executed": "成交日期", "shares_lbl": "份额",
        "fees": "手续费", "total_cost": "总成本", "value_now": "当前市值", "note_admin": "备注（管理员）：",
        "no_conf": "本笔交易暂未附上成交确认。",
        "pin_prompt": "请输入 PIN 码查看您的投资组合", "pin_label": "PIN 码",
        "view_portfolio": "查看我的投资组合", "pin_wrong": "PIN 码不正确。",
        "link_invalid": "此链接无效或已停用，请联系您的管理员。",
        "no_price": "该基金暂无价格数据。", "est": "（估算）",
    },
}


AUTH_TR = {
    "en": {
        "portal_title": "Index Fund Portfolio", "portal_sub": "Sign in to view your portfolio",
        "username": "Username", "password": "Password", "sign_in": "Sign in",
        "bad_login": "Invalid username or password.",
        "sign_out": "Sign out", "change_pw": "Change my password",
        "current_pw": "Current password", "new_pw": "New password (at least 6 characters)",
        "update_pw": "Update password", "pw_updated": "Password updated.",
        "pw_short": "Use at least 6 characters.", "pw_wrong": "Current password is incorrect.",
        "inactive": "This account is inactive or was removed. Please contact your administrator.",
    },
    "zh": {
        "portal_title": "指数基金投资组合", "portal_sub": "登录查看您的投资组合",
        "username": "用户名", "password": "密码", "sign_in": "登录",
        "bad_login": "用户名或密码不正确。",
        "sign_out": "退出登录", "change_pw": "修改我的密码",
        "current_pw": "当前密码", "new_pw": "新密码（至少 6 位）",
        "update_pw": "更新密码", "pw_updated": "密码已更新。",
        "pw_short": "密码至少需要 6 位。", "pw_wrong": "当前密码不正确。",
        "inactive": "该账户已停用或已被移除，请联系管理员。",
    },
}


def lang_selector(scope):
    """Prominent EN / 中文 switch, right-aligned. Returns 'en' or 'zh'."""
    opts = {"English": "en", "中文": "zh"}
    row = st.columns([1, 1])
    with row[1]:
        pick = st.radio("🌐 Language / 语言", list(opts.keys()),
                        horizontal=True, key=f"lang_{scope}")
    return opts.get(pick, "en")





def _secret(key, default=None):
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


ADMIN_BOOTSTRAP_PW = _secret("admin_password", "admin123")
def _default_base_url():
    # 1) explicit secret always wins
    url = _secret("base_url")
    if url:
        return url.rstrip("/")
    # 2) infer the public URL from request headers (works on Streamlit Cloud,
    #    which sits behind a proxy that sets X-Forwarded-Host / -Proto)
    try:
        h = st.context.headers or {}
        host = h.get("X-Forwarded-Host") or h.get("Host")
        if host and "localhost" not in host and "127.0.0.1" not in host:
            proto = h.get("X-Forwarded-Proto") or "https"
            return f"{proto}://{host}"
    except Exception:
        pass
    # 3) local dev fallback: use the actual running port
    try:
        port = st.get_option("server.port") or 8501
    except Exception:
        port = 8501
    return f"http://localhost:{port}"


def money(x) -> str:
    try:
        f = float(x)
        if math.isnan(f) or math.isinf(f):
            return "0.00"
        return f"{f:,.2f}"
    except (TypeError, ValueError):
        return "0.00"


def now_iso() -> str:
    return dt.datetime.utcnow().isoformat(timespec="seconds")


# ============================================================= DATA LAYER
# All data is stored as JSON documents behind a pluggable backend:
#   LocalBackend  -> files under ./data          (used on your Mac)
#   GitHubBackend -> files in a PRIVATE data repo (used when github_token +
#                    github_repo are set in secrets)
# IMPORTANT: the data repo must be SEPARATE from the code repo, otherwise every
# saved transaction would push a commit that redeploys the app.
GH_TOKEN = _secret("github_token")
GH_REPO = _secret("github_repo")          # e.g. "sven/index-fund-data" (separate, private)
GH_BRANCH = _secret("github_branch", "main")


class LocalBackend:
    def __init__(self, root):
        self.root = root

    def read(self, path):
        p = os.path.join(self.root, path)
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            return f.read()

    def write(self, path, data):
        p = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)


class GitHubBackend:
    """Reads/writes files in a private GitHub repo via the contents API."""
    def __init__(self, token, repo, branch):
        self.token, self.repo, self.branch = token, repo, branch
        self.base = f"https://api.github.com/repos/{repo}/contents/"

    def _h(self):
        return {"Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def read(self, path):
        import requests
        import base64
        r = requests.get(self.base + path, headers=self._h(),
                         params={"ref": self.branch}, timeout=20)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return base64.b64decode(r.json()["content"])

    def _sha(self, path):
        import requests
        r = requests.get(self.base + path, headers=self._h(),
                         params={"ref": self.branch}, timeout=20)
        return r.json().get("sha") if r.status_code == 200 else None

    def write(self, path, data):
        import requests
        import base64
        payload = {"message": f"update {path}", "branch": self.branch,
                   "content": base64.b64encode(data).decode()}
        sha = self._sha(path)
        if sha:
            payload["sha"] = sha
        r = requests.put(self.base + path, headers=self._h(), json=payload, timeout=30)
        r.raise_for_status()


@st.cache_resource(show_spinner=False)
def backend():
    if GH_TOKEN and GH_REPO:
        return GitHubBackend(GH_TOKEN, GH_REPO, GH_BRANCH)
    return LocalBackend(os.environ.get("DCA_DATA", "data"))


def using_github():
    return bool(GH_TOKEN and GH_REPO)


@st.cache_data(ttl=15, show_spinner=False)
def _read_raw(path):
    return backend().read(path)


def _read_json(path, default):
    raw = _read_raw(path)
    return json.loads(raw) if raw else default


def _write_json(path, obj):
    backend().write(path, json.dumps(obj, indent=1).encode())
    _read_raw.clear()


P_ADMIN, P_CLIENTS, P_FUNDS = "admin.json", "clients.json", "funds.json"


def _p_tx(cid):
    return f"tx/{cid}.json"


def _hash(pw):
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def _verify(pw, h):
    return bool(h) and bcrypt.checkpw(pw.encode(), h.encode())


def _id():
    return secrets.token_hex(8)


def new_token():
    return secrets.token_urlsafe(12)


# --- admin
def admin_exists():
    return bool(_read_json(P_ADMIN, {}).get("pw_hash"))


def set_admin(username, password):
    _write_json(P_ADMIN, {"username": username, "pw_hash": _hash(password)})


def check_admin(username, password):
    a = _read_json(P_ADMIN, {})
    return a.get("username") == username and _verify(password, a.get("pw_hash"))


# --- clients
def list_clients():
    return _read_json(P_CLIENTS, [])


def _save_clients(lst):
    _write_json(P_CLIENTS, lst)


def create_client(name, fund, pin=None):
    clients = list_clients()
    c = {"id": _id(), "name": name, "fund": fund, "token": new_token(),
         "pin_hash": _hash(pin) if pin else None, "active": True, "created_at": now_iso()}
    clients.append(c)
    _save_clients(clients)
    return {"id": c["id"], "token": c["token"]}


def _update_client(cid, **fields):
    clients = list_clients()
    for c in clients:
        if c["id"] == cid:
            c.update(fields)
    _save_clients(clients)


def update_client(cid, name, fund):
    _update_client(cid, name=name, fund=fund)


def set_client_active(cid, active):
    _update_client(cid, active=bool(active))


def set_client_pin(cid, pin):
    _update_client(cid, pin_hash=_hash(pin) if pin else None)


def rotate_token(cid):
    t = new_token()
    _update_client(cid, token=t)
    return t


def get_client_by_token(token):
    for c in list_clients():
        if c["token"] == token and c.get("active", True):
            return c
    return None


def client_has_pin(row):
    return bool(row.get("pin_hash"))


def check_client_pin(row, pin):
    if not row.get("pin_hash"):
        return True
    return _verify(pin, row["pin_hash"]) if pin else False


def get_client(cid):
    for c in list_clients():
        if c["id"] == cid:
            return c
    return None


def set_client_login(cid, username, password):
    _update_client(cid, username=(username.strip() or None),
                   login_hash=_hash(password) if password else None)


def set_client_username(cid, username):
    _update_client(cid, username=(username.strip() or None))


def set_client_password(cid, password):
    _update_client(cid, login_hash=_hash(password) if password else None)


def client_has_login(row):
    return bool(row.get("username") and row.get("login_hash"))


def client_username_taken(username, exclude_cid=None):
    u = (username or "").strip().lower()
    if not u:
        return False
    for c in list_clients():
        if c.get("id") != exclude_cid and (c.get("username") or "").strip().lower() == u:
            return True
    return False


def find_client_by_login(username, password):
    u = (username or "").strip().lower()
    if not u or not password:
        return None
    for c in list_clients():
        if (c.get("username") or "").strip().lower() == u and c.get("active", True):
            if _verify(password, c.get("login_hash")):
                return c
    return None


def export_backup():
    """Everything needed to fully restore the app, as one JSON-able dict."""
    files = {P_ADMIN: _read_json(P_ADMIN, {}),
             P_CLIENTS: _read_json(P_CLIENTS, []),
             P_FUNDS: _read_json(P_FUNDS, {})}
    for c in _read_json(P_CLIENTS, []):
        files[_p_tx(c["id"])] = _read_json(_p_tx(c["id"]), [])
    return {"app": "index-fund-portfolio", "version": 1,
            "exported_at": now_iso(), "files": files}


def import_backup(obj):
    """Overwrite all documents from a backup dict. Returns number of files written."""
    if not isinstance(obj, dict) or obj.get("app") != "index-fund-portfolio":
        raise ValueError("This file is not an Index Fund Portfolio backup.")
    n = 0
    for path, content in (obj.get("files") or {}).items():
        ok = path in (P_ADMIN, P_CLIENTS, P_FUNDS) or (path.startswith("tx/") and path.endswith(".json"))
        if not ok or ".." in path:
            continue
        _write_json(path, content)
        n += 1
    return n


# --- transactions (one JSON file per client; images stored inline as base64)
def list_transactions(cid):
    import base64
    rows = _read_json(_p_tx(cid), [])
    for t in rows:
        b = t.get("image_b64")
        t["image"] = base64.b64decode(b) if b else None
    rows.sort(key=lambda t: (t.get("date", ""), t.get("id", "")))
    return rows


def add_transaction(cid, fund, date, shares, price, fees=0.0, ttype="Buy",
                    note="", image=None, image_mime=None):
    import base64
    rows = _read_json(_p_tx(cid), [])
    rows.append({"id": _id(), "client_id": cid, "fund": fund, "date": date,
                 "type": ttype, "shares": shares, "price": price, "fees": fees,
                 "note": note,
                 "image_b64": base64.b64encode(image).decode() if image else None,
                 "image_mime": image_mime, "created_at": now_iso()})
    _write_json(_p_tx(cid), rows)


def update_transaction(cid, tid, date, shares, price, fees, ttype, note, fund=None,
                       image=None, image_mime=None, replace_image=False):
    import base64
    rows = _read_json(_p_tx(cid), [])
    for t in rows:
        if t["id"] == tid:
            t.update({"date": date, "shares": shares, "price": price,
                      "fees": fees, "type": ttype, "note": note})
            if fund:
                t["fund"] = fund
            if replace_image:
                t["image_b64"] = base64.b64encode(image).decode() if image else None
                t["image_mime"] = image_mime
            t.pop("image", None)
    _write_json(_p_tx(cid), rows)


def delete_transaction(cid, tid):
    rows = [t for t in _read_json(_p_tx(cid), []) if t.get("id") != tid]
    _write_json(_p_tx(cid), rows)


def delete_client(cid):
    _save_clients([c for c in list_clients() if c["id"] != cid])
    try:
        _write_json(_p_tx(cid), [])   # empty their transaction file
    except Exception:
        pass


# --- fund prices
def _funds():
    return _read_json(P_FUNDS, {})


def get_fund_info(fund):
    return _funds().get(fund)


def set_price_series(fund, series):
    funds = _funds()
    cur = funds.get(fund, {})
    cur["price_series"] = series
    funds[fund] = cur
    _write_json(P_FUNDS, funds)


def set_manual_price(fund, price):
    funds = _funds()
    cur = funds.get(fund, {})
    cur["manual_price"] = price
    funds[fund] = cur
    _write_json(P_FUNDS, funds)


# ============================================================= PRICING
def fetch_history_yf(fund, period="5y"):
    import yfinance as yf  # lazy: keeps the app importable without network
    h = yf.Ticker(fund).history(period=period, auto_adjust=False)
    if h.empty:
        raise RuntimeError(f"yfinance returned no data for {fund}")
    h.index = h.index.tz_localize(None)
    out = []
    for d, v in h["Close"].items():
        try:
            c = float(v)
        except (TypeError, ValueError):
            continue
        if math.isnan(c) or c <= 0:          # yfinance can return NaN for an incomplete last day
            continue
        out.append({"date": d.strftime("%Y-%m-%d"), "close": round(c, 2)})
    if not out:
        raise RuntimeError(f"yfinance returned only empty prices for {fund}")
    return out


def refresh_prices(fund, period="5y"):
    try:
        series = fetch_history_yf(fund, period)
        set_price_series(fund, series)
        return series, None
    except Exception as e:
        return get_price_series(fund), str(e)


def get_price_series(fund):
    info = get_fund_info(fund) or {}
    return info.get("price_series") or []


def latest_price(fund):
    info = get_fund_info(fund) or {}
    mp = info.get("manual_price")
    try:
        if mp and not math.isnan(float(mp)):
            return float(mp)
    except (TypeError, ValueError):
        pass
    for row in reversed(info.get("price_series") or []):
        try:
            c = float(row.get("close"))
        except (TypeError, ValueError):
            continue
        if not math.isnan(c) and c > 0:
            return c
    return None


def latest_date(fund):
    s = get_price_series(fund)
    return s[-1]["date"] if s else None


# ============================================================= PORTFOLIO MATH
def _fees(t):
    return t["fees"] or 0.0


def xirr(flows):
    """Annualized internal rate of return for dated cash flows (Excel XIRR).
    flows: list of (date, amount); outflows negative, inflows positive.
    Solved by bisection (robust — never diverges). Returns a rate or None."""
    flows = sorted(flows, key=lambda c: c[0])
    if len(flows) < 2:
        return None
    d0 = flows[0][0]
    ts = [(d - d0).days / 365.0 for d, _ in flows]
    amts = [a for _, a in flows]
    if not (any(a > 0 for a in amts) and any(a < 0 for a in amts)):
        return None  # need at least one inflow and one outflow

    def npv(r):
        return sum(a / (1.0 + r) ** t for a, t in zip(amts, ts))

    lo, hi = -0.9999, 10.0            # -99.99%/yr .. +1000%/yr
    flo, fhi = npv(lo), npv(hi)
    if flo * fhi > 0:                 # widen once for very high short-term returns
        hi, fhi = 100.0, npv(100.0)
        if flo * fhi > 0:
            return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        fm = npv(mid)
        if abs(fm) < 1e-7 or (hi - lo) < 1e-10:
            return mid
        if (flo < 0) != (fm < 0):
            hi = mid
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2.0


def money_weighted_return(transactions, px, as_of):
    """Fair DCA return: annualized money-weighted rate (XIRR). Each buy is a
    dated cash outflow, each sell an inflow, and today's holdings are liquidated
    at `px` on `as_of`. Credits that later contributions had less time invested.
    Returns (rate_fraction, span_days) or (None, 0)."""
    if not transactions or not px or not as_of:
        return None, 0
    flows, shares = [], 0.0
    for t in sorted(transactions, key=lambda t: t["date"]):
        try:
            d = dt.date.fromisoformat(t["date"])
        except Exception:
            continue
        cost = t["shares"] * t["price"]
        if t["type"] == "Buy":
            shares += t["shares"]
            flows.append((d, -(cost + _fees(t))))
        else:
            shares -= t["shares"]
            flows.append((d, cost - _fees(t)))
    try:
        end = dt.date.fromisoformat(as_of)
    except Exception:
        return None, 0
    if not flows:
        return None, 0
    end = max(end, flows[-1][0])          # never value the account before the last purchase
    flows.append((end, shares * px))      # liquidate current holdings as of `end`
    span = (end - flows[0][0]).days
    return xirr(flows), max(span, 0)


def summary(transactions, px):
    shares = invested = 0.0
    for t in transactions:
        sign = 1 if t["type"] == "Buy" else -1
        shares += sign * t["shares"]
        invested += sign * (t["shares"] * t["price"]) + _fees(t)
    val = shares * px if px else 0.0
    pnl = val - invested
    return {"total_shares": shares, "total_invested": invested, "cur_val": val,
            "pnl": pnl, "pnl_pct": (pnl / invested * 100) if invested else 0.0,
            "avg_cost": (invested / shares) if shares else 0.0,
            "n_buys": sum(1 for t in transactions if t["type"] == "Buy")}


def equity_curve(transactions, price_series):
    buys = sorted(transactions, key=lambda t: t["date"])
    if not buys or not price_series:
        return []
    first = buys[0]["date"]
    out = []
    for p in price_series:
        d = p["date"]
        if d < first:
            continue
        csh = cinv = 0.0
        for t in buys:
            if t["date"] <= d:
                sign = 1 if t["type"] == "Buy" else -1
                csh += sign * t["shares"]
                cinv += sign * (t["shares"] * t["price"]) + _fees(t)
        out.append({"date": d, "value": round(csh * p["close"], 2), "invested": round(cinv, 2)})
    return out


def buy_points(transactions):
    return [{"date": t["date"], "price": t["price"], "shares": t["shares"], "type": t["type"]}
            for t in sorted(transactions, key=lambda t: t["date"])]


# ============================================================= SEED / BOOTSTRAP DATA
def seed():
    """Fresh install: create the admin account and register the tracked funds
    (with empty price history). No demo clients or transactions — you populate
    real data from the admin console, then use Prices > Refresh all funds."""
    if not admin_exists():
        set_admin("admin", ADMIN_BOOTSTRAP_PW)
    for fund in FUNDS:
        if get_fund_info(fund) is None:
            set_price_series(fund, [])


# ============================================================= BOOTSTRAP
if not admin_exists():
    seed()


# ============================================================= STYLES
st.markdown(
    """
    <style>
      header[data-testid="stHeader"], .stAppHeader, [data-testid="stToolbar"],
      [data-testid="stDecoration"], [data-testid="stStatusWidget"]{display:none !important;}
      .stApp > header{display:none !important;}
      .block-container{max-width:1120px;padding-top:2.6rem;}
      html, body, .stApp{font-family:system-ui,-apple-system,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC","WenQuanYi Micro Hei",sans-serif;}
      #MainMenu, footer {visibility:hidden;}
      .appbar{display:flex;align-items:baseline;gap:12px;border-bottom:1px solid #ececec;
              padding-bottom:12px;margin-bottom:6px;}
      .appbar .ttl{font-size:22px;font-weight:700;letter-spacing:-0.01em;}
      .appbar .sub{color:#898781;font-size:13px;}
      .appbar .who{margin-left:auto;color:#52514e;font-size:13px;background:#f2f1ec;
              border-radius:999px;padding:5px 12px;}
      .sec{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#898781;
           font-weight:600;margin:26px 0 10px;}
      .tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;}
      .tile{border:1px solid #ececec;border-radius:14px;padding:14px 16px;background:#fff;}
      .tile.accent{background:#f6faff;border-color:#dae7f7;}
      .tile .lab{font-size:12px;color:#898781;margin-bottom:5px;font-weight:500;}
      .tile .tag{font-size:9px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;
                 color:#2a78d6;background:#e8f1fc;padding:1px 5px;border-radius:6px;
                 margin-left:3px;vertical-align:middle;}
      .tile .val{font-size:23px;font-weight:660;letter-spacing:-0.02em;}
      .tile .sub{font-size:12px;color:#6a6862;margin-top:4px;}
      .up{color:#006300;} .down{color:#d03b3b;}
      .pill{display:inline-block;font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;}
      .pill.up{background:rgba(12,163,12,0.12);color:#006300;}
      .perfrow{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;}
      .perf{border:1px solid #ececec;border-radius:12px;padding:11px;text-align:center;background:#fff;}
      .perf .p{font-size:12px;color:#898781;} .perf .v{font-size:17px;font-weight:640;margin-top:2px;}
      .card{border:1px solid #ececec;border-radius:14px;padding:16px 18px;background:#fff;}
      .valrow{display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #f0efec;font-size:14px;}
      .valrow .k{color:#52514e;} .valrow .v{font-weight:600;}
      .bar{display:grid;grid-template-columns:130px 1fr 52px;align-items:center;gap:10px;font-size:13px;margin:7px 0;}
      .bar .n{color:#52514e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
      .bar .track{height:9px;background:#f2f1ec;border:1px solid #ececec;border-radius:6px;overflow:hidden;}
      .bar .fill{display:block;height:100%;background:#2a78d6;border-radius:6px;}
      .bar .pct{text-align:right;font-weight:600;}
    </style>
    """, unsafe_allow_html=True)


# ============================================================= CHARTS
def _layout(fig, height=340, weekend_breaks=True):
    fig.update_layout(
        height=height, margin=dict(l=8, r=14, t=30, b=10),
        plot_bgcolor="#fff", paper_bgcolor="#fff",
        font=dict(family="system-ui,-apple-system,Segoe UI,PingFang SC,Hiragino Sans GB,Microsoft YaHei,Noto Sans CJK SC,sans-serif", size=12.5, color="#52514e"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0,
                    font=dict(size=12), bgcolor="rgba(0,0,0,0)"),
        hovermode="x unified",
        hoverlabel=dict(bgcolor="#ffffff", bordercolor="#e1e0d9",
                        font=dict(family="system-ui,-apple-system,sans-serif", size=12.5, color="#2b2a27")),
    )
    fig.update_xaxes(showgrid=False, showline=False, ticks="", color=MUTED,
                     tickfont=dict(size=11.5), ticklabelmode="period",
                     showspikes=True, spikemode="across", spikethickness=1,
                     spikecolor="#c9c8c1", spikedash="dot", spikesnap="cursor",
                     rangebreaks=[dict(bounds=["sat", "mon"])] if weekend_breaks else [])
    fig.update_yaxes(gridcolor="#eeede8", zeroline=False, color=MUTED,
                     tickfont=dict(size=11.5), nticks=6, tickprefix="$", tickformat=",.0f")
    return fig


def equity_chart(curve, T):
    x = [p["date"] for p in curve]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=[p["invested"] for p in curve], name=T["amount_invested"],
                             mode="lines", line=dict(color=ORANGE, dash="dot", width=2),
                             hovertemplate=T["amount_invested"] + "  $%{y:,.0f}<extra></extra>"))
    fig.add_trace(go.Scatter(x=x, y=[p["value"] for p in curve], name=T["portfolio_value"],
                             mode="lines", line=dict(color=BLUE, width=2.4),
                             fill="tozeroy", fillcolor="rgba(42,120,214,0.10)",
                             hovertemplate=T["portfolio_value"] + "  $%{y:,.0f}<extra></extra>"))
    return _layout(fig)


def price_chart(series, buys, avg_cost, fund, T):
    x = [p["date"] for p in series]
    y = [p["close"] for p in series]
    dfmt = "%{x|%Y-%m-%d}" if T is TR["zh"] else "%{x|%b %-d, %Y}"
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=y, name=T["fund_price"].format(fund=fund), mode="lines",
                             line=dict(color=BLUE, width=2.1),
                             hovertemplate=dfmt + "  ·  $%{y:,.2f}<extra></extra>"))
    if avg_cost:
        fig.add_hline(y=avg_cost, line=dict(color="#a6a49c", dash="dash", width=1.4),
                      annotation_text=T["avg_cost_line"].format(c=money(avg_cost)),
                      annotation_position="top left",
                      annotation_font=dict(color="#8a887f", size=11))
    bx = []
    if x:
        lo, hi = x[0], x[-1]
        bx = [b for b in buys if lo <= b["date"] <= hi]
    if bx:
        bhover = (T["bought"].replace("{sh}", "%{customdata[0]:.4f}").replace("${px}", "$%{y:,.2f}")
                  + "<br>" + dfmt + "<extra></extra>")
        fig.add_trace(go.Scatter(x=[b["date"] for b in bx], y=[b["price"] for b in bx],
                                 name=T["your_buys"], mode="markers",
                                 marker=dict(color=ORANGE, size=10, symbol="circle",
                                             line=dict(color="#fff", width=1.8)),
                                 customdata=[[b["shares"]] for b in bx], hovertemplate=bhover))
    if y:
        lo_y, hi_y = min(y), max(y)
        if avg_cost:
            lo_y, hi_y = min(lo_y, avg_cost), max(hi_y, avg_cost)
        pad = (hi_y - lo_y) * 0.09 or 1
        fig.update_yaxes(range=[lo_y - pad, hi_y + pad])
    return _layout(fig)


def slice_series(series, rng):
    """Return the tail of a daily price series for a named range (date-based)."""
    if not series:
        return series
    last = dt.date.fromisoformat(series[-1]["date"])
    if rng == "YTD":
        cutoff = dt.date(last.year, 1, 1)
    else:
        days = {"1M": 30, "3M": 91, "1Y": 365, "3Y": 365 * 3, "5Y": 365 * 5}
        cutoff = last - dt.timedelta(days=days.get(rng, 365))
    iso = cutoff.isoformat()
    out = [p for p in series if p["date"] >= iso]
    return out if len(out) >= 2 else series[-2:]


def show_confirmation(image, mime, caption=None, width=None, empty_text=None):
    """Render a trade-confirmation attachment (image inline, PDF as download)."""
    if not image:
        st.caption(empty_text or "No trade confirmation attached to this transaction.")
        return
    if mime and "pdf" in mime:
        st.download_button("📄 Download confirmation (PDF)", data=bytes(image),
                           file_name="confirmation.pdf", mime="application/pdf")
    else:
        try:
            st.image(bytes(image), caption=caption, width=width or "stretch")
        except Exception:
            st.download_button("Download confirmation", data=bytes(image), file_name="confirmation")


# ============================================================= DASHBOARD
def render_dashboard(client, lang=None):
    if lang is None:
        lang = lang_selector(client["id"])
    T = TR[lang]
    fund = client["fund"]
    idx = INDEX_NAME.get(fund, "Index")
    txns = list_transactions(client["id"])
    px = latest_price(fund)
    series = get_price_series(fund)
    s = summary(txns, px or 0)

    st.markdown(f"<div class='appbar'><span class='ttl'>{idx} · {fund}</span>"
                f"<span class='sub'>{T['subtitle']}</span>"
                f"<span class='who'>{T['signed_in']} <b>{client['name']}</b></span></div>",
                unsafe_allow_html=True)

    if px is None:
        st.warning(T["no_price"])

    st.markdown(f"<div class='sec'>{T['summary'].format(d=latest_date(fund) or '—')}</div>",
                unsafe_allow_html=True)
    plc = "up" if s["pnl"] >= 0 else "down"
    sign = "+" if s["pnl"] >= 0 else "−"
    buys = [t for t in txns if t["type"] == "Buy"]
    if buys:
        _costs = [round(t["shares"] * t["price"], 2) for t in buys]
        invested_sub = (T["monthly_buys"].format(n=len(buys), amt=money(_costs[0]))
                        if len(set(_costs)) == 1 else T["n_purchases"].format(n=len(buys)))
        _fd = sorted(buys, key=lambda t: t["date"])[0]["date"]
        _mm, _yr = int(_fd[5:7]), _fd[:4]
        _mon = MON_EN[_mm] if lang == "en" else str(_mm)
        return_sub = f"<span class='pill up'>{T['dca_since'].format(mon=_mon, yr=_yr)}</span>"
    else:
        invested_sub, return_sub = T["no_purchases"], T["price_only"]

    mwr, mwr_span = money_weighted_return(txns, px, latest_date(fund))
    if mwr is not None and mwr_span >= 30:
        mwr_cls = "up" if mwr >= 0 else "down"
        _ms = "+" if mwr >= 0 else "−"
        mwr_val = f"{_ms}{abs(mwr) * 100:.2f}%"
        mwr_sub = T["mwr_sub"]
    else:
        mwr_cls, mwr_val, mwr_sub = "", "—", T["mwr_wait"]

    _sh = f"{s['total_shares']:.4f}"
    cv_sub = T["shares_share"].format(sh=_sh, px=money(px or 0))
    avg_sub = T["avg_cost"].format(c=money(s["avg_cost"]))
    pnl_val = f"{sign}{money(abs(s['pnl']))}"
    ret_val = f"{sign}{abs(s['pnl_pct']):.2f}%"

    st.markdown(
        "<div class='tiles'>"
        f"<div class='tile'><div class='lab'>{T['current_value']}</div><div class='val'>${money(s['cur_val'])}</div>"
        f"<div class='sub'>{cv_sub}</div></div>"
        f"<div class='tile'><div class='lab'>{T['total_invested']}</div><div class='val'>${money(s['total_invested'])}</div>"
        f"<div class='sub'>{invested_sub}</div></div>"
        f"<div class='tile'><div class='lab'>{T['unrealized']}</div><div class='val {plc}'>{pnl_val}</div>"
        f"<div class='sub'>{avg_sub}</div></div>"
        f"<div class='tile'><div class='lab'>{T['total_return']}</div><div class='val {plc}'>{ret_val}</div>"
        f"<div class='sub'>{return_sub}</div></div>"
        f"<div class='tile accent'><div class='lab'>{T['mwr']}<span class='tag'>{T['mwr_tag']}</span></div>"
        f"<div class='val {mwr_cls}'>{mwr_val}</div><div class='sub'>{mwr_sub}</div></div>"
        "</div>", unsafe_allow_html=True)

    curve = equity_curve(txns, series)
    if curve:
        st.markdown(f"<div class='sec'>{T['pv_vs_inv']}</div>", unsafe_allow_html=True)
        st.plotly_chart(equity_chart(curve, T), width="stretch", config={"displayModeBar": False})

    st.markdown(f"<div class='sec'>{T['price_buys'].format(fund=fund)}</div>", unsafe_allow_html=True)
    if series:
        rng = st.radio("Range", ["1M", "3M", "YTD", "1Y", "3Y", "5Y"], index=3, horizontal=True,
                       label_visibility="collapsed", key=f"rng_{client['id']}",
                       format_func=lambda k: RANGE_LABELS[lang][k])
        st.plotly_chart(price_chart(slice_series(series, rng), buy_points(txns), s["avg_cost"], fund, T),
                        width="stretch", config={"displayModeBar": False})
        _span = (dt.date.fromisoformat(series[-1]["date"]) - dt.date.fromisoformat(series[0]["date"])).days
        _want = {"1M": 30, "3M": 91, "1Y": 365, "3Y": 1095, "5Y": 1825}.get(rng)
        if _want and _span < _want * 0.9:
            st.caption(T["hist_note"].format(yr=f"{_span / 365:.1f}", fund=fund))
    else:
        st.info(T["price_wait"])

    facts = FUND_FACTS.get(fund, {})
    stats = list(facts.get("stats", []))
    if px:
        stats = stats + [("NAV", f"US${money(px)}")]
    holds = facts.get("holdings", [])
    if stats or holds:
        def _stat(k, v):
            if lang == "zh":
                return STAT_LABEL_ZH.get(k, k), v.replace("(est.)", T["est"])
            return k, v
        holds_disp = [((HOLDING_ZH.get(n, n) if lang == "zh" else n), w) for n, w in holds]
        vc1, vc2 = st.columns([1.1, 1])
        with vc1:
            st.markdown(f"<div class='card'><b>{T['valuation']}</b>" +
                        "".join(f"<div class='valrow'><span class='k'>{kk}</span>"
                                f"<span class='v'>{vv}</span></div>"
                                for kk, vv in (_stat(k, v) for k, v in stats)) +
                        "</div>", unsafe_allow_html=True)
        with vc2:
            st.markdown(f"<div class='card'><b>{T['top10']}</b>"
                        "<div style='margin-top:10px'>" + hbar(holds_disp, T["not_conf"]) + "</div></div>",
                        unsafe_allow_html=True)

    st.markdown(f"<div class='sec'>{T['tx_history']}</div>", unsafe_allow_html=True)
    if not txns:
        st.info(T["no_tx"])
    for t in txns:
        total = t["shares"] * t["price"] + (t["fees"] or 0)
        _tw = T["buy"] if t["type"] == "Buy" else T["sell"]
        with st.expander(f"{t['date']}   ·   {_tw}   ·   {t['shares']:.4f} @ {money(t['price'])}   ·   {money(total)}"):
            a, b = st.columns([1, 2])
            with a:
                show_confirmation(t["image"], t["image_mime"], empty_text=T["no_conf"])
            with b:
                note_html = f"<br><b>{T['note_admin']}</b> {t['note']}" if t["note"] else ""
                st.markdown(
                    "<div style='font-size:14px;line-height:1.9'>"
                    f"<b>{T['order_type']}</b> {_tw} · {T['dca']}<br>"
                    f"<b>{T['executed']}</b> {t['date']} · {t['fund']}<br>"
                    f"<b>{T['shares_lbl']}</b> {t['shares']:.4f} @ ${money(t['price'])}<br>"
                    f"<b>{T['fees']}</b> ${money(t['fees'] or 0)}<br>"
                    f"<b>{T['total_cost']}</b> ${money(total)}<br>"
                    f"<b>{T['value_now']}</b> ${money(t['shares'] * (px or 0))}"
                    f"{note_html}</div>", unsafe_allow_html=True)


# ============================================================= CLIENT ROUTE
def client_route(token):
    client = get_client_by_token(token)
    if not client:
        _c = st.columns([1, 1])
        with _c[1]:
            _p = st.radio("🌐 Language / 语言", ["English", "中文"],
                          horizontal=True, key="lang_gate")
        st.error(TR["zh" if _p == "中文" else "en"]["link_invalid"])
        return
    key = f"unlocked_{token}"
    if client_has_pin(client) and not st.session_state.get(key):
        lang = lang_selector(client["id"])
        T = TR[lang]
        st.markdown(f"<div class='appbar'><span class='ttl'>{INDEX_NAME.get(client['fund'], '')} · {client['fund']}</span>"
                    f"<span class='sub'>{T['pin_prompt']}</span></div>", unsafe_allow_html=True)
        pin = st.text_input(T["pin_label"], type="password", max_chars=6)
        if st.button(T["view_portfolio"], type="primary"):
            if check_client_pin(client, pin):
                st.session_state[key] = True
                st.rerun()
            else:
                st.error(T["pin_wrong"])
        return
    render_dashboard(client)


# ============================================================= ADMIN
def portal_login():
    """Unified sign-in: matches the admin account or a client login."""
    lang = lang_selector("portal")
    A = AUTH_TR[lang]
    st.markdown(f"<div class='appbar'><span class='ttl'>{A['portal_title']}</span>"
                f"<span class='sub'>{A['portal_sub']}</span></div>", unsafe_allow_html=True)
    with st.form("login"):
        u = st.text_input(A["username"])
        p = st.text_input(A["password"], type="password")
        if st.form_submit_button(A["sign_in"], type="primary"):
            if check_admin(u, p):
                st.session_state["admin"] = True
                st.rerun()
            cl = find_client_by_login(u, p)
            if cl:
                st.session_state["client_uid"] = cl["id"]
                st.rerun()
            st.error(A["bad_login"])
    if ADMIN_BOOTSTRAP_PW == "admin123":
        st.caption("Admin first run: admin / admin123 (then change it in Settings).")


def client_portal(cid):
    """A client signed in with their own username + password."""
    client = get_client(cid)
    if not client or not client.get("active", True):
        st.session_state.pop("client_uid", None)
        st.warning(AUTH_TR["en"]["inactive"])
        st.stop()
    lang = lang_selector(cid)
    A = AUTH_TR[lang]
    bar = st.columns([6, 2])
    with bar[1]:
        if st.button(A["sign_out"], key="cp_signout"):
            st.session_state.pop("client_uid", None)
            st.rerun()
    with st.expander("\U0001F511 " + A["change_pw"]):
        with st.form("cp_cpw"):
            oldp = st.text_input(A["current_pw"], type="password")
            newp = st.text_input(A["new_pw"], type="password")
            if st.form_submit_button(A["update_pw"], type="primary"):
                if not _verify(oldp, client.get("login_hash")):
                    st.error(A["pw_wrong"])
                elif len(newp) < 6:
                    st.error(A["pw_short"])
                else:
                    set_client_password(cid, newp)
                    st.success(A["pw_updated"])
    render_dashboard(client, lang=lang)


def admin_base_url():
    return st.session_state.get("base_url") or _default_base_url()


def tab_overview():
    # --- Dashboard 1: clients ---
    st.subheader("Client dashboard")
    clients = list_clients()
    if not clients:
        st.info("No clients yet — add one in the Clients tab.")
    else:
        rows, av, ai, ai_priced, missing = [], 0.0, 0.0, 0.0, False
        for cl in clients:
            txs = list_transactions(cl["id"])
            px = latest_price(cl["fund"])
            s = summary(txs, px or 0)
            ai += s["total_invested"]
            if px is None:
                missing = True
                rows.append({"Client": cl["name"], "Fund": cl["fund"],
                             "Invested": round(s["total_invested"], 2),
                             "Value": None, "P&L": None, "Total %": None, "Ann. % (MWR)": None,
                             "Active": "yes" if cl["active"] else "no"})
            else:
                av += s["cur_val"]; ai_priced += s["total_invested"]
                mwr, _ = money_weighted_return(txs, px, latest_date(cl["fund"]))
                rows.append({"Client": cl["name"], "Fund": cl["fund"],
                             "Invested": round(s["total_invested"], 2),
                             "Value": round(s["cur_val"], 2), "P&L": round(s["pnl"], 2),
                             "Total %": round(s["pnl_pct"], 2),
                             "Ann. % (MWR)": round(mwr * 100, 2) if mwr is not None else None,
                             "Active": "yes" if cl["active"] else "no"})
        agg_pnl = av - ai_priced
        m1, m2, m3 = st.columns(3)
        m1.metric("Total invested", f"${money(ai)}")
        m2.metric("Total value", f"${money(av)}")
        m3.metric("Aggregate P&L", f"${money(agg_pnl)}",
                  f"{(agg_pnl / ai_priced * 100) if ai_priced else 0:.2f}%")
        st.dataframe(rows, width="stretch", hide_index=True)
        if missing:
            st.caption("Some funds have no price loaded yet — those values show blank. Click "
                       "\u201cRefresh all fund prices\u201d below, or set a manual price in the Funds dashboard.")

    # --- Dashboard 2: funds ---
    st.divider()
    st.subheader("Funds dashboard")
    funds_dashboard()


@st.dialog("Delete client?")
def _confirm_delete_client(cid, name):
    st.write(f"Permanently delete **{name}** and all of their transactions? "
             "This cannot be undone.")
    a, b = st.columns(2)
    if a.button("Delete permanently", type="primary", key="cdc_yes"):
        delete_client(cid)
        st.session_state["_client_deleted"] = name
        st.rerun()
    if b.button("Cancel", key="cdc_no"):
        st.rerun()


def tab_clients():
    _dn = st.session_state.pop("_client_deleted", None)
    if _dn:
        st.success(f"Deleted client \u201c{_dn}\u201d.")
    st.subheader("Add a client")
    with st.form("addclient", clear_on_submit=True):
        c1, c2, c3 = st.columns([2, 1, 1])
        name = c1.text_input("Client name")
        fund = c2.selectbox("Fund", FUNDS)
        pin = c3.text_input("PIN (4–6 digits, optional)", max_chars=6)
        lc1, lc2 = st.columns(2)
        uname = lc1.text_input("Login username (optional)",
                               help="Give the client this username + password so they can sign in "
                                    "at the app's main page and change their own password later.")
        upass = lc2.text_input("Login password (optional)", type="password")
        if st.form_submit_button("Create client + generate link", type="primary"):
            if not name.strip():
                st.error("Enter a client name.")
            elif uname.strip() and client_username_taken(uname):
                st.error(f"The username \u201c{uname.strip()}\u201d is already taken.")
            elif uname.strip() and not upass:
                st.error("Set a login password to go with the username (or leave both blank).")
            else:
                res = create_client(name.strip(), fund, pin.strip() or None)
                if uname.strip() and upass:
                    set_client_login(res["id"], uname.strip(), upass)
                st.success(f"Created {name}. Their link:")
                st.code(f"{admin_base_url()}/?c={res['token']}")
                if uname.strip() and upass:
                    st.info(f"Login for this client \u2014 username: **{uname.strip()}**, "
                            f"password: the one you just set. They sign in at {admin_base_url()} "
                            f"and can change their password after logging in.")
                if not pin.strip() and not uname.strip():
                    st.warning("No PIN and no login set — anyone with the link can view this client.")

    st.divider()
    st.subheader("Existing clients")
    st.text_input("App base URL (used to build links)", key="base_url", value=admin_base_url(),
                  help="Set this to your deployed Streamlit URL so generated links are correct.")
    for cl in list_clients():
        _login = f"  ·  login: {cl.get('username')}" if client_has_login(cl) else ""
        with st.expander(f"{cl['name']}  ·  {cl['fund']}  ·  {'active' if cl['active'] else 'inactive'}"
                         f"{'  ·  PIN set' if client_has_pin(cl) else ''}{_login}"):
            st.code(f"{admin_base_url()}/?c={cl['token']}")
            with st.form(f"edit_{cl['id']}"):
                c1, c2 = st.columns([2, 1])
                nm = c1.text_input("Name", value=cl["name"])
                fd = c2.selectbox("Fund", FUNDS, index=FUNDS.index(cl["fund"]))
                lu, lp = st.columns(2)
                uname = lu.text_input("Login username (blank = none)", value=cl.get("username") or "",
                                      key=f"un_{cl['id']}")
                newpw = lp.text_input("Set / reset password (blank = keep)", type="password",
                                      key=f"pw_{cl['id']}",
                                      help="Use this to reset the password if the client forgets it.")
                c3, c4 = st.columns(2)
                npin = c3.text_input("Reset PIN (blank = keep)", max_chars=6)
                act = c4.checkbox("Active", value=bool(cl["active"]))
                s1, s2 = st.columns(2)
                if s1.form_submit_button("Save changes"):
                    u = uname.strip()
                    if u and client_username_taken(u, exclude_cid=cl["id"]):
                        st.error(f"The username \u201c{u}\u201d is already taken.")
                    else:
                        update_client(cl["id"], nm.strip(), fd)
                        set_client_active(cl["id"], act)
                        if npin.strip():
                            set_client_pin(cl["id"], npin.strip())
                        set_client_username(cl["id"], u)
                        if newpw:
                            set_client_password(cl["id"], newpw)
                        st.success("Saved."); st.rerun()
                if s2.form_submit_button("Rotate link (invalidate old)"):
                    rotate_token(cl["id"]); st.success("New link issued."); st.rerun()
            if st.button("Delete client\u2026", key=f"del_{cl['id']}"):
                _confirm_delete_client(cl["id"], cl["name"])


def tab_transactions():
    msg = st.session_state.pop("_tx_msg", None)
    if msg:
        st.success(msg)
    clients = list_clients()
    if not clients:
        st.info("Add a client first.")
        return
    labels = {f"{c['name']} ({c['fund']})": c for c in clients}
    cl = labels[st.selectbox("Client", list(labels.keys()))]

    st.subheader("Add transaction")
    with st.form("addtx", clear_on_submit=True):
        c0, c1, c2, c3 = st.columns([1, 1.2, 1, 1])
        fund = c0.selectbox("Fund", FUNDS, index=FUNDS.index(cl["fund"]),
                            help="Defaults to this client's fund — change it for a one-off in another fund.")
        date = c1.date_input("Date").isoformat()
        ttype = c2.selectbox("Type", ["Buy", "Sell"])
        shares = c3.number_input("Shares", min_value=0.0, step=0.0001, format="%.4f")
        c4, c5 = st.columns(2)
        price = c4.number_input("Price ($)", min_value=0.0, step=0.01, format="%.2f")
        fees = c5.number_input("Fees ($)", min_value=0.0, step=0.01, format="%.2f")
        note = st.text_area("Note (shown to client)")
        img = st.file_uploader("Trade confirmation — screenshot or PDF (optional, shown to client)",
                               type=["png", "jpg", "jpeg", "pdf"])
        if st.form_submit_button("Add transaction", type="primary"):
            if shares <= 0 or price <= 0:
                st.error("Shares and price must be greater than zero.")
            else:
                blob = img.read() if img else None
                add_transaction(cl["id"], fund, date, shares, price, fees, ttype, note,
                                blob, img.type if img else None)
                st.session_state["_tx_msg"] = f"Added {ttype} · {fund} on {date}."
                st.rerun()

    st.divider()
    st.subheader(f"Transactions — {cl['name']}")
    txns = list_transactions(cl["id"])
    if not txns:
        st.caption("None yet.")
    for t in txns:
        with st.expander(f"{t['date']} · {t['type']} · {t['fund']} · {t['shares']:.4f} @ \\${money(t['price'])}"):
            with st.form(f"tx_{t['id']}"):
                c0, c1, c2, c3 = st.columns([1, 1.2, 1, 1])
                efund = c0.selectbox("Fund", FUNDS,
                                     index=FUNDS.index(t["fund"]) if t["fund"] in FUNDS else 0,
                                     key=f"f_{t['id']}")
                date = c1.text_input("Date (YYYY-MM-DD)", value=t["date"])
                ttype = c2.selectbox("Type", ["Buy", "Sell"], index=0 if t["type"] == "Buy" else 1)
                shares = c3.number_input("Shares", value=float(t["shares"]), step=0.0001, format="%.4f")
                c4, c5 = st.columns(2)
                price = c4.number_input("Price ($)", value=float(t["price"]), step=0.01, format="%.2f")
                fees = c5.number_input("Fees ($)", value=float(t["fees"] or 0), step=0.01, format="%.2f")
                note = st.text_area("Note", value=t["note"] or "")
                if t["image"]:
                    st.caption("Current trade confirmation:")
                    show_confirmation(t["image"], t["image_mime"], width=220)
                newimg = st.file_uploader("Replace confirmation", type=["png", "jpg", "jpeg", "pdf"], key=f"u_{t['id']}")
                s1, s2 = st.columns(2)
                if s1.form_submit_button("Save", type="primary"):
                    blob = newimg.read() if newimg else None
                    update_transaction(cl["id"], t["id"], date, shares, price, fees, ttype, note,
                                       fund=efund, image=blob,
                                       image_mime=newimg.type if newimg else None,
                                       replace_image=bool(newimg))
                    st.session_state["_tx_msg"] = "Saved changes to this transaction."
                    st.rerun()
                if s2.form_submit_button("Delete"):
                    delete_transaction(cl["id"], t["id"])
                    st.session_state["_tx_msg"] = "Transaction deleted."
                    st.rerun()


def funds_dashboard():
    st.caption("Prices drive every client's current value, P&L and price chart.")

    # One button refreshes ALL tracked funds. To add a fund later (e.g. QQQI,
    # SOXX), add it to INDEX_NAME at the top of app.py — it is picked up here.
    if st.button("↻ Refresh all fund prices from yfinance", type="primary"):
        results, ok = [], True
        with st.spinner("Fetching latest prices…"):
            for fund in FUNDS:
                data, err = refresh_prices(fund)
                if err:
                    ok = False
                    results.append(f"{fund}: failed — {err}")
                else:
                    results.append(f"{fund}: {len(data)} rows")
        (st.success if ok else st.warning)("  ·  ".join(results))
        if ok:
            st.rerun()
    st.caption(f"Tracking {len(FUNDS)} fund(s): " + ", ".join(FUNDS) + ".")
    st.divider()

    for fund in FUNDS:
        info = get_fund_info(fund) or {}
        series = info.get("price_series") or []
        last = series[-1] if series else None
        with st.container(border=True):
            st.markdown(f"**{fund} — {INDEX_NAME[fund]}**")
            c1, c2 = st.columns([1, 1])
            c1.metric("Latest cached", f"${money(last['close'])}" if last else "—",
                      help=f"as of {last['date']}" if last else "No prices yet — use Refresh above.")
            with c2:
                mp = st.number_input("Manual price ($) — 0 uses the cached price", key=f"mp_{fund}",
                                     value=float(info.get("manual_price") or 0.0), step=0.01, format="%.2f")
                if st.button("Save manual price", key=f"smp_{fund}"):
                    set_manual_price(fund, mp or None)
                    st.success("Saved."); st.rerun()


def tab_backup():
    st.subheader("Back up & restore")
    st.caption("A backup is one JSON file containing every client, transaction, fund price and "
               "login. Download it to your computer regularly \u2014 and always before you "
               "redeploy \u2014 so nothing is lost if the hosted data is wiped.")

    n_clients = len(list_clients())
    blob = json.dumps(export_backup(), indent=1).encode("utf-8")
    st.download_button(
        f"\u2b07\ufe0f  Download full backup  ({n_clients} client(s) \u00b7 {max(len(blob)//1024, 1)} KB)",
        data=blob, file_name=f"portfolio-backup-{dt.date.today().isoformat()}.json",
        mime="application/json", type="primary")

    st.divider()
    st.subheader("Restore from a backup")
    st.warning("Restoring **overwrites** all current data with the contents of the uploaded file.")
    up = st.file_uploader("Choose a backup .json file", type=["json"], key="restore_up")
    if up is not None:
        ok = st.checkbox("I understand this replaces the current data.", key="restore_ok")
        if st.button("Restore now", type="primary", disabled=not ok):
            try:
                count = import_backup(json.loads(up.read().decode("utf-8")))
                st.success(f"Restored {count} file(s). Reloading\u2026")
                st.rerun()
            except Exception as e:
                st.error(f"Could not restore: {e}")

    if not using_github():
        st.divider()
        st.info("For automatic, permanent storage (no manual backups needed), configure a GitHub "
                "data repo \u2014 see the storage banner at the top of the console. Backups are still "
                "worth taking before major changes.")


def tab_settings():
    st.subheader("Change admin password")
    with st.form("pw"):
        u = st.text_input("Username", value="admin")
        p = st.text_input("New password", type="password")
        if st.form_submit_button("Update"):
            if len(p) < 6:
                st.error("Use at least 6 characters.")
            else:
                set_admin(u.strip(), p); st.success("Password updated.")


def admin_route():
    top = st.columns([6, 1])
    top[0].markdown("<div class='appbar'><span class='ttl'>Admin console</span>"
                    "<span class='sub'>Index-fund portfolio manager</span></div>", unsafe_allow_html=True)
    if top[1].button("Sign out"):
        st.session_state["admin"] = False; st.rerun()
    if not using_github():
        st.warning(
            "**Temporary storage** — no data repo is configured, so when this app is hosted on "
            "Streamlit Cloud every client and transaction is erased whenever the app restarts or sleeps. "
            "To keep data permanently, add `github_token` and `github_repo` to the app secrets "
            "(see README). Running locally on your Mac, data is saved to the `data` folder and is safe.")
    t = st.tabs(["Overview", "Clients", "Transactions", "View as client", "Backup", "Settings"])
    with t[0]: tab_overview()
    with t[1]: tab_clients()
    with t[2]: tab_transactions()
    with t[3]:
        clients = list_clients()
        if clients:
            lab = {f"{c['name']} ({c['fund']})": c for c in clients}
            render_dashboard(lab[st.selectbox("Preview a client's page", list(lab.keys()))])
        else:
            st.info("No clients yet.")
    with t[4]: tab_backup()
    with t[5]: tab_settings()


# ============================================================= ROUTER
_token = st.query_params.get("c")
if _token:
    client_route(_token)
elif st.session_state.get("admin"):
    admin_route()
elif st.session_state.get("client_uid"):
    client_portal(st.session_state["client_uid"])
else:
    portal_login()
