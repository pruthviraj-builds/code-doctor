# Code Doctor | Phase 2 (BCA-OJT-519)

A full-stack static and optional AI-assisted code quality analyzer built with **Python Flask**, **SQLAlchemy** (`SQLite` locally, `PostgreSQL`-ready for live deployment), real **Python `ast`** inspection, and optional **Groq API** review.

## Local Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. *(Optional)* Copy `.env.example` to `.env` (or `.env.local`) to configure `SECRET_KEY`, `GROQ_API_KEY`, `GROQ_MODEL`, or `DATABASE_URL`. Both files are gitignored; real host environment variables always take precedence.
3. Run the server:
   ```bash
   python app.py
   ```
4. Open **http://127.0.0.1:5000** in your browser.
   - Click **Sign in → Continue with Demo Account** (or register your own account) to unlock Dashboard analytics, saved Snippets CRUD, permanent History + side-by-side comparison, Custom Rules CRUD, and printable reports.
   - The **Analyzer** also runs static + Python AST checks for guests without saving to the database.
   - Local data is stored in `instance/codedoctor.db` (auto-created and seeded on first start).

## Running Automated Tests

```bash
python -m unittest discover -s tests -v
```

## Live Deployment (Persistent Data)

Free container hosts (such as Render Free) reset their local filesystem on restart/redeploy, so **SQLite data is wiped on free containers**. For permanent live data:

1. Create a free cloud **PostgreSQL** database (e.g., Neon or Supabase) and copy its connection string.
2. Push this `CodeDoctor/` folder to GitHub (`.env` and `*.db` are ignored by `.gitignore`).
3. Create a Web Service on Render (or use the included `render.yaml` Blueprint). Manual settings:
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn --preload app:app --workers 2 --threads 4 --timeout 60`
   - Health Check Path: `/api/health`
   - Python version is pinned in `.python-version` (`3.13.3`).
4. Set environment variables:
   - `SECRET_KEY` — random 64-char hex string
   - `DATABASE_URL` — your PostgreSQL URL
   - `GROQ_API_KEY` — *(optional)* your Groq key
   - `GROQ_MODEL` — e.g., `llama-3.3-70b-versatile`
   - `FLASK_ENV` — `production`
   - `DEMO_ENABLED` — `1` (or `0` to disable demo login)

The app switches from SQLite to PostgreSQL automatically whenever `DATABASE_URL` is present.

## Project Structure

- `app.py` — Flask app factory, authentication, REST APIs, printable report route
- `models.py` — Normalized 3NF SQLAlchemy ORM models (6 tables)
- `analyzer.py` — Python AST analyzer, safe DB regex runner, and Groq AI client
- `seed.py` — Idempotent seed data (languages, built-in rules, optional demo account)
- `templates/index.html` — Main single-page workspace UI
- `templates/report.html` — White-background print/PDF-ready analysis report
- `static/` — CSS, JS client, SVGs, and bundled offline fonts (`DM Sans`, `DM Mono`)
- `tests/test_app.py` — End-to-end API, AST, CRUD, ownership, and AI fallback tests
- `docs/SCHEMA_AND_DOCS.md` — Report-ready ERD, DFD, Normalization (1NF–3NF), and system specs

## Demo Account

- Email: `demo@codedoctor.local`
- Password: `DemoUser#2026`
- Accessible directly via **Continue with Demo Account** (disable in production with `DEMO_ENABLED=0`).
