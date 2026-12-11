# MySivi Facebook Ad Intelligence & Creative Analysis Automation

A reproducible, local-first competitive ad intelligence pipeline that collects active **MySivi** ads from Meta Ad Library (India), classifies media, extracts structured creative components (Hook, Body, CTA, Marketing Angle, Funnel Stage, Proof, Offer), scores creatives deterministically on a transparent 100-point rubric, ranks advertisements, generates hypothesis-driven growth recommendations, and exports a multi-page **PDF report**, **JSON**, and **CSV** alongside an interactive **React dashboard** and **3 modular importable n8n workflows**.

---

## Prerequisites

- **Python 3.12+** (with `pip`)
- **Node.js 20+** (with `npm`, verified with Node v24 / npm 11)
- **Optional:** **Docker Desktop** (for containerized `n8n`, `backend`, and `dashboard` with `ffmpeg` and `tesseract-ocr` preinstalled)

---

## Architecture Overview

1. **Orchestration (`n8n/workflows/`):**
   - `01_data_collection.json`: Manual + optional Weekly Schedule trigger -> Config (`Set`) -> Apify Meta Ad Library Actor API (or Demo Mode) -> Bounded polling loop (`max_polls` + `http_timeout_ms`) -> Schema Normalization & Deduplication -> Persist via `/api/collect/store` or `/api/collect`.
   - `02_creative_analysis.json`: Reads normalized collection via `GET /api/collected/latest?mode=...` (strictly refuses synthetic demo data when `data_mode='live'`) -> 1-by-1 `SplitInBatches` with 2s rate-limit `Wait` -> Media Classification (`video` / `image` / `carousel`) -> `POST /api/analyze-one` -> `POST /api/analysis/store`.
   - `03_reporting.json`: Reads analysed ads via `GET /api/latest` -> Deterministic programmatic ranking -> `POST /api/report` (Growth hypotheses synthesis + multi-page PDF, JSON, CSV exports) -> `Reporting Error Handler` on failures.
2. **Backend Engine (`backend/app/`):**
   - FastAPI REST service + SQLite persistence (`data/intelligence.db`) + raw/normalized JSON snapshots.
   - Safe Media Processor (`media_processor.py`): Local Tesseract OCR fallback (when installed), frame extraction via `ffmpeg` (when installed), strict inline size limits (20 MB), and honest `video_insights.analysis_coverage` labeling (`full_video`, `partial_frames_or_transcript`, `text_and_metadata_only`). Never claims to have watched a video when only text/metadata was analysed.
   - Explainable Scoring Engine (`scoring.py`): Programmatically sums 8 weighted criteria (Hook 20, Value Prop 15, Audience 15, Persuasive Structure 15, CTA 10, Trust/Proof 10, Originality 10, Simplicity 5) and separates factual **Observed Delivery Signals** (longevity/impression ranges) from **Creative Quality Score**.
   - PDF Report Generator (`report_generator.py`): PyMuPDF + Matplotlib generating a standalone cover page and all 15 required report sections.
3. **Interactive Dashboard (`dashboard/`):**
   - Vite + React SPA with Demo/Live mode selector, one-click `Run Analysis`, manual JSON import upload, multi-dimensional filters (Format, Funnel Stage, Score, CTA, Language, Hook Type), distribution charts, ranked table, individual ad rubric inspector, and PDF/JSON/CSV download buttons.

---

## Free-Tier & API Requirements

| Service | Requirement | Free-Tier Limits & Notes |
| :--- | :--- | :--- |
| **Demo Mode** | **No API keys required** | Uses 7 clearly labelled synthetic ads (`data/demo_ads.json`) to run the entire pipeline locally at zero cost. |
| **Apify** | `APIFY_API_TOKEN` + `APIFY_ACTOR_ID` | Apify provides a limited monthly free platform credit ($5/mo). Meta Ad Library scraper actors vary in pricing and may hit rate limits or blocks. If blocked, use **Manual JSON Import** (`POST /api/import` or Dashboard `Import JSON`). |
| **Google Gemini API** | `GEMINI_API_KEY` | Gemini API free tier (`gemini-2.5-flash`) has strict RPM/RPD rate limits and a 20 MB inline media limit. Workflow 02 includes a 2s rate-limit pause and exponential retry logic. |

> **Verification Status Notice:** Live Apify Meta Ad Library scraping and live Google Gemini API calls require valid credentials and have **not** been executed or verified against live external services in this workspace. All verified runs use Demo Mode synthetic data or mocked API fixtures.

---

## Project Structure

```text
mysivi-ad-intelligence/
├── .env.example
├── .gitignore
├── docker-compose.yml
├── README.md
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── __init__.py
│       ├── config.py
│       ├── models.py
│       ├── collector.py
│       ├── media_processor.py
│       ├── gemini_analyzer.py
│       ├── scoring.py
│       ├── insights.py
│       ├── report_generator.py
│       ├── storage.py
│       ├── pipeline.py
│       └── main.py
├── dashboard/
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── vite.config.js
│   └── src/
│       ├── main.jsx
│       ├── styles.css
│       └── App.jsx
├── n8n/
│   └── workflows/
│       ├── 01_data_collection.json
│       ├── 02_creative_analysis.json
│       └── 03_reporting.json
├── data/
│   ├── demo_ads.json
│   ├── raw/
│   └── normalized/
├── reports/
├── exports/
├── scripts/
│   ├── run_demo.py
│   └── run_live.py
└── tests/
    └── test_pipeline.py
```

---

## Setup & Local Execution

### 1. Backend & Dashboard Installation
```powershell
# 1) Install Python dependencies
pip install -r backend/requirements.txt

# 2) Install & build the React dashboard
cd dashboard
npm install
npm run build
cd ..
```

### 2. Run End-to-End Demo Script (Zero Paid APIs)
```powershell
python scripts/run_demo.py
```
Outputs are saved to:
- PDF Report: `reports/latest_report.pdf` (and timestamped `reports/mysivi_ad_intelligence_<execution_id>.pdf`)
- JSON Export: `exports/latest_analysis.json`
- CSV Export: `exports/latest_ads.csv`
- SQLite DB: `data/intelligence.db`

### 3. Run Backend + React Dashboard Locally
```powershell
# Terminal 1: Start FastAPI backend
$env:PYTHONPATH="backend"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2: Start Vite dev server (proxies /api -> http://localhost:8000)
cd dashboard
npm run dev
```
- Vite Dashboard: `http://localhost:5173`
- FastAPI Backend & Docs: `http://localhost:8000/docs` *(FastAPI also serves `dashboard/dist` directly at `http://localhost:8000` once built.)*

### 4. Run Live Scrape or Manual JSON Import
> Live scraping and live Gemini analysis require valid API credentials in `.env` and are not verified in the offline demo environment.

1. Copy `.env.example` to `.env` and fill in `APIFY_API_TOKEN` and `GEMINI_API_KEY`.
2. Set `DATA_MODE=live` (or select **Live Mode** in the dashboard).
3. Run via CLI:
```powershell
python scripts/run_live.py
# Or import a manually exported Meta Ad Library JSON file:
python scripts/run_live.py --import-file path\to\exported_ads.json
```

### 5. Docker Compose Setup (Backend + n8n + Dashboard)
```powershell
cp .env.example .env
docker compose up --build
```
- Dashboard: `http://localhost:5173`
- FastAPI Backend & Docs: `http://localhost:8000/docs`
- n8n Editor: `http://localhost:5678`

### 6. Importing & Configuring Workflows in n8n
1. Open n8n (`http://localhost:5678`).
2. Create a new workflow -> Top-right menu (`...`) -> **Import from File**.
3. Import all three files in `n8n/workflows/`:
   - `01_data_collection.json`
   - `02_creative_analysis.json`
   - `03_reporting.json`
4. **Security (`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`):** `docker-compose.yml` sets `N8N_BLOCK_ENV_ACCESS_IN_NODE=true` so Code nodes and expressions cannot read raw container environment variables. Secrets are never placed in n8n env vars:
   - **Gemini Key:** Stored only in `.env` and read server-side by the FastAPI `backend` service.
   - **Apify Token (Live Mode only):** In the n8n UI, create a **Header Auth** credential named **`Apify Bearer Auth`** (`Name`: `Authorization`, `Value`: `Bearer <YOUR_APIFY_API_TOKEN>`) and attach it to the Apify HTTP Request nodes in Workflow 01 (`Start Apify Actor Run`, `Poll Apify Run Status`, `Fetch Apify Dataset`).
5. **Switching Demo / Live Mode & `backend_url`:**
   - Open the Config `Set` node at the start of each workflow (`Configuration` in `01`, `Analysis Config` in `02`, `Reporting Config` in `03`).
   - Set `data_mode` to `"demo"` (default, zero API cost) or `"live"` (requires Apify + Gemini credentials).
   - Keep `backend_url` as `"http://backend:8000"` when running inside Docker Compose, or change it to `"http://localhost:8000"` if running n8n directly on your host outside Docker.

---

## Running the Test Suite
```powershell
pytest -v
```
