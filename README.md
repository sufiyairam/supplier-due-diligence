# SupplierGuard — Intelligent Supplier Due Diligence & Risk Assessment

FastAPI + Jinja2 + SQLAlchemy web app with an explainable AI-style risk-scoring engine.

## Features (mapped to the problem statement)

| Requirement | Where |
|---|---|
| Secure login, separate Manager / Admin access | `/login`, role checks in `app/main.py` (PBKDF2 hashed passwords, signed session cookie) |
| Supplier registration | `/suppliers/new` |
| Document verification (GST, licence, certifications) | checkboxes on the registration / edit form |
| Supplier assessment | `/suppliers/{id}/assess` |
| Risk assessment engine (Low / Medium / High) | `app/risk_engine.py` |
| Approval workflow (approve / reject / request documents) | supplier detail page (managers only) |
| Dashboard | `/dashboard` |
| Search & filter by category, risk, status | `/suppliers` |
| Explanation of every risk classification | "Why this rating?" + factor table on the supplier page |

**Roles**
- **Procurement manager** — register, edit, assess and make approval decisions.
- **Administrator** — register, edit, assess, delete suppliers and manage users. (Cannot approve/reject — segregation of duties.)

**Risk rules** (base score 20; Low < 30, Medium 30–59, High ≥ 60)
- Missing mandatory certification → critical flag → forced **High Risk**
- Business registration not valid / non-compliant → critical flag → forced **High Risk**
- Repeated quality complaints, low quality rating, poor on-time delivery, weak finances → score goes up
- Complete documentation, good delivery/quality, strong finances, full compliance → score goes down

Rules and weights live in one place: `app/risk_engine.py`.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000

Demo logins (created automatically, together with 7 sample suppliers):

| Role | Username | Password |
|---|---|---|
| Procurement manager | `manager` | `manager123` |
| Administrator | `admin` | `admin123` |

Locally the data is stored in `supplier_risk.db` (SQLite). Delete the file to reset.
Set `SEED_DEMO=0` to start without sample suppliers.

## Deploy to Vercel

Vercel's filesystem is temporary, so on Vercel the app falls back to a throw-away SQLite file in `/tmp`
(data resets). For a real deployment use a free hosted Postgres (Neon or Supabase).

1. **Create a Postgres database** (e.g. https://neon.tech) and copy its connection string.
2. **Push the project to GitHub** (`git init && git add . && git commit -m "init"`, then push).
3. On https://vercel.com → **Add New → Project** → import the repo. Framework preset: **Other**.
4. Add **Environment Variables**:
   - `DATABASE_URL` = your Postgres connection string
   - `SECRET_KEY` = any long random string (e.g. `python -c "import secrets; print(secrets.token_hex(32))"`)
   - optional: `ADMIN_PASSWORD`, `MANAGER_PASSWORD` to change the default demo passwords
5. Click **Deploy**. Tables and demo users are created automatically on first request.

Or with the CLI: `npm i -g vercel && vercel` then `vercel --prod` (add the env vars in the dashboard or with `vercel env add`).

## Project structure

```
app/
  main.py          routes, auth, workflow, DB bootstrap
  models.py        User, Supplier, ActivityLog
  risk_engine.py   explainable risk scoring
  security.py      password hashing
  database.py      SQLAlchemy engine (SQLite locally, Postgres via DATABASE_URL)
  templates/       Jinja2 pages
  static/style.css
api/index.py       Vercel entrypoint
vercel.json        Vercel routing
requirements.txt
```

## Excel import / export

- **Excel** link in the top bar (or the buttons on the Dashboard and Suppliers pages).
- **Upload `.xlsx`** → new suppliers are created, existing ones (same registration number) are updated, and the
  risk engine re-runs automatically when all five assessment columns are filled. The dashboard updates immediately.
- Invalid rows are skipped and listed with the reason; valid rows are still imported.
- **Download template** gives the exact column layout with dropdowns. **Export** gives all suppliers
  (or the current filter) plus a Dashboard summary sheet.
- Risk level and approval status are never read from the file.

## Automatic Excel saving

When running locally, the app keeps `data/suppliers_live.xlsx` up to date by itself: every time a supplier or
user is registered, edited, assessed, approved/rejected, imported or deleted, the file is rewritten
(sheets: Suppliers, Dashboard, Activity Log, Users — never passwords).

- Change the location with `EXCEL_AUTOSAVE_PATH`, or turn it off with `EXCEL_AUTOSAVE=0`.
- If the file is open in Excel (Windows locks it), the save is skipped and the file catches up on the next change.
  Open a **copy** if you want to look at it while the app is running.
- Not available on Vercel (temporary, read-only disk) — use the Export button there, or a Google Sheets sync.
