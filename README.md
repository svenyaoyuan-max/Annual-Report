# 📊 China Annual Report Analyser

A Streamlit app that extracts key financial data from Chinese A-share annual
report PDFs (as published on [cninfo.com.cn](https://www.cninfo.com.cn)) and
presents it in a searchable dashboard.

Upload a report PDF and the app pulls out the data points that matter for
governance and valuation work — **auditor opinion, auditor name, audit fees,
net profit, EPS, dividends, payout ratio, board independence** and more — then
lets you validate, edit, and save each record to a running database.

## Features

- **Analyse tab** — upload an annual report PDF, auto-extract structured data
  (audit opinion, auditor, audit & internal-control fees, net profit, basic EPS,
  dividend per share, total dividend, payout ratio, stock bonus / capitalization
  per 10 shares, total assets, board composition and independence ratio).
- **Dashboard tab** — browse every saved record, drill into any company, edit
  fields inline, re-analyse the source PDF, and download the full database as CSV.
- Chinese → English translation of standard audit-opinion terms.
- Tolerant CSV storage that reads both legacy and current column schemas.

## Live demo

Deploy your own copy in a couple of minutes with
[Streamlit Community Cloud](https://streamlit.io/cloud) — see below.

## Run locally

```bash
git clone https://github.com/<your-username>/china-annual-report-analyser.git
cd china-annual-report-analyser/annual-report-analyser

python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

streamlit run app.py
```

The app opens at http://localhost:8501.

## Deploy to Streamlit Cloud

1. Push this repo to GitHub (see steps below).
2. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
3. Click **Create app → Deploy a public app from GitHub**.
4. Select your repo, branch `main`, and set **Main file path** to `annual-report-analyser/app.py`.
5. Click **Deploy**. First build takes a few minutes while dependencies install.

Your app will be live at `https://<your-app-name>.streamlit.app`.

## Project structure

| File / folder            | Purpose                                                        |
| ------------------------ | -------------------------------------------------------------- |
| `app.py`                 | Streamlit UI — Analyse + Dashboard tabs (the deployed app).    |
| `extract.py`             | PDF parsing & data-extraction logic (pdfplumber + PyMuPDF).    |
| `cninfo_downloader.py`   | Standalone script to download reports from CNINFO.             |
| `database.csv`           | Seed dataset shown in the dashboard on first load.             |
| `requirements.txt`       | Python dependencies for the deployed app.                      |
| `.streamlit/config.toml` | Streamlit theme & server config.                               |

## Notes on data persistence

Streamlit Community Cloud uses an **ephemeral filesystem** — records you save
and PDFs you upload persist during a session but are reset when the app
reboots or redeploys. This is fine for a public demo. Use the dashboard's
**⬇️ Download database.csv** button to keep any data you extract. For permanent
storage, wire the app up to an external database or object store.

## License

MIT — see [LICENSE](LICENSE).
