# ClassXP

ClassXP is an auditable classroom experience-point (XP) tracking and gamification application built with **Streamlit**, **SQLAlchemy 2.x**, **Neon Lakebase Postgres (psycopg 3)**, **Plotly**, **OpenPyXL**, and **ReportLab**.

Online and Offline students live in one unified classroom and ledger, while learning mode (`Online` / `Offline`) acts as a filterable attribute without splitting rankings or databases.

---

## Database Setup (Neon Lakebase Postgres)

ClassXP connects to Neon Postgres using `.env.local` (or `.env`) environment variables:
- `DATABASE_URL`: Pooled connection string (used for application traffic with `pool_pre_ping=True`).
- `DATABASE_URL_UNPOOLED`: Direct connection string (used for schema migrations).

```bat
neon init -y --org-id <org-id> --project-id <project-id> --branch production --services postgres
neon deploy
```

## Install & Run (Windows)

### Quick Start (`run.bat`)

1. Ensure **Python 3.11+** (tested on Python `3.14.6`) is installed and on `PATH`.
2. Ensure `.env.local` (or `.env`) contains `DATABASE_URL` (via `neon deploy` or `neon env pull`).
3. Double-click `run.bat` or run it from PowerShell / Command Prompt:

```bat
run.bat
```

`run.bat` automatically:
1. Creates the `venv` virtual environment if missing.
2. Installs pinned dependencies from `requirements.txt`.
3. Launches `streamlit run app.py` (which runs migrations on `DATABASE_URL_UNPOOLED`, seeds defaults, and writes rotating logs to `logs/classxp.log`).

### Manual Setup

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

---

## First Login

On first run, ClassXP seeds a default administrator account:
- **Username:** `admin`
- **Temporary Password:** `ClassXP@2026`

You will be required to set a new password (minimum 8 characters) immediately after your first sign-in. Accounts automatically lock for **5 minutes** after **5 consecutive failed login attempts**.

---

## Using ClassXP

### Adding Students
- Open **Students → ➕ Add Student**.
- Enter `Full Name` (required), `Learning Mode` (`Online` or `Offline`), optional `Email`, `Phone`, `Enrollment Date`, `Status`, `Notes`, and an optional PNG/JPG photo (max 2 MB, saved to `assets/avatars/<student_code>.<ext>`).
- Students without a photo automatically receive a generated initials avatar.
- Student codes (`STU-0001`, `STU-0002`, ...) are assigned automatically.
- Students with transactions cannot be hard-deleted; use **Archive** and **Restore** instead.

### Importing CSV / Excel (`sample_students.csv`)
- Open **Students → 📥 Import CSV / Excel** and upload `.csv` or `.xlsx` (for example [`sample_students.csv`](sample_students.csv)).
- Review the preview counts (**New**, **Duplicate**, **Invalid**). Duplicate matching uses `email` (lowercase) if present, otherwise lowercase-normalized `full_name + phone`.
- Choose **Skip duplicates** or **Update existing students**, then click **Commit Import**. Re-importing the same file creates zero new rows.

### Awarding & Deducting Points
- Open **Award / Deduct Points**.
- Toggle **Award (+)** or **Deduct (-)**, pick an Active student (or multiple), click a 1-click **Quick Reason** category button (or enter custom points/reason/comment), and submit.
- Negative balances are blocked unless **Allow Negative XP Balances** is enabled in **Settings & Admin**.
- Double-submits are ignored via per-render `idempotency_key`, and identical submissions inside `duplicate_window_seconds` trigger a confirmation dialog.

### Bulk Actions
- Use **Select All** (or pick multiple Active students) on **Award / Deduct Points**.
- Review the **Bulk Confirmation Summary** (`Award +10 to N students`), check the confirmation box, and submit. All students in the batch update atomically inside a single database transaction with a shared `batch_id`.

### Reversing a Transaction
- Use the **Recent 10 Transactions** panel on **Award / Deduct Points** and click **↩️ Reverse** next to any eligible transaction, then enter a reason.
- Reversals insert a compensating ledger entry linked via `reversal_of_id`—original rows are never modified or deleted. Double-reversals and reversing a reversal are blocked.
- **Achievement Reversal Policy:** Badges unlocked before a reversal remain permanently unlocked in `student_achievements` to preserve milestone history.

### Leaderboard Rules
- Open **Leaderboard** and switch between **All-time**, **Weekly**, and **Monthly** periods (computed using local calendar bounds in the configured timezone, default `Asia/Kolkata`).
- **Unified Ranking:** All Active students (Online + Offline) are ranked together first using the fixed tie-break order:
  1. `points DESC`
  2. Earliest time reaching current score (`last credit time`) `ASC`
  3. `full_name ASC`
- Filtering by `Online` or `Offline` hides non-matching rows **without** changing any student's rank number.
- Same-score students use strict ordering (`1, 2, 3`) by default, or shared ranks (`1, 1, 3`) if configured in **Settings & Admin**.

### Reports & Exports
- Open **Reports & Backups** to generate **Daily**, **Weekly**, **Monthly**, **Student-wise**, **Category-wise**, **Credit / Debit**, **Online vs Offline Comparison**, or **Complete History** reports with date-range and student/mode/category filters.
- Export any report to **CSV**, **Excel (.xlsx)** (formatted headers, auto-sized columns, totals row), or **PDF** (ReportLab with date range, local generation timestamp, table, and totals).

### Backup & Restore
- Open **Settings & Admin → 💾 Backup & Restore**.
- **Manual Backup:** Creates a ZIP archive (`backups/classxp_backup_YYYYMMDD_HHMMSS.zip`) containing a hot `sqlite3.Connection.backup()` snapshot verified with `PRAGMA integrity_check` plus all `assets/avatars/` files.
- **Restore:** Select an existing backup or upload a `.zip`/`.db` file. ClassXP validates the SQLite header, integrity, and schema tables first, creates an automatic `classxp_prerestore_*.zip` backup, disposes DB connections, swaps atomically, and rolls back to the pre-restore backup if anything fails.
- **Auto-Backup:** Set **Auto-Backup Interval on Startup (days)** in **Settings & Admin** (`0` disables; `> 0` runs an automatic backup at app startup if the latest backup is older than `N` days).

---

## Optional Demo Seeding & Running Tests

Populate sample demo students and XP history idempotently:

```powershell
.\venv\Scripts\python.exe -m scripts.seed_demo
```

Run the full automated pytest suite:

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

---

## Troubleshooting

- **Locked Account:** Wait 5 minutes after 5 failed login attempts, after which the account unlocks automatically.
- **Forgot Admin Password:** If locked out permanently in local dev, reset `must_change_password` or recreate a fresh `data/classxp.db` after backing up first.
- **Database Integrity / Logs:** Inspect `logs/classxp.log` (rotating log, max 5 MB × 5 files). Do not manually edit `data/classxp.db` while the app is running; use **Backup & Restore** instead.
- **Port Already in Use:** Run `run.bat --server.port 8502`.

---

## Project Structure

```text
points/
├── app.py                  # Entrypoint: CSS theme, auth guard, safe error wrapper, 9-page nav
├── config.py               # Paths, timezone (Asia/Kolkata), auth & upload limits, defaults
├── requirements.txt        # Pinned Python dependencies
├── run.bat                 # Windows launcher (creates venv, installs deps, runs Streamlit)
├── sample_students.csv     # Sample CSV import (5 Online, 5 Offline, 2 duplicates)
├── .streamlit/
│   └── config.toml         # Dark navy/charcoal theme + showErrorDetails="none"
├── assets/
│   ├── styles.css          # Dark theme CSS, KPI cards, responsive layout, tap targets
│   └── avatars/            # Uploaded student photos (<student_code>.<ext>)
├── components/
│   ├── cards.py            # Metric KPI card components
│   ├── sidebar.py          # Brand header, navigation, user card, logout button
│   └── tables.py           # Styled dataframe helper
├── db/
│   ├── database.py         # Engine, SQLite PRAGMAs (FK + WAL), migrations, sessions
│   ├── models.py           # SQLAlchemy 2.x ORM models (7 core tables + schema_version)
│   ├── seed.py             # Idempotent default settings, categories, achievements, admin
│   └── migrations/
│       └── 001_initial.py  # Initial versioned schema migration
├── scripts/
│   └── seed_demo.py        # Optional idempotent demo data seeder
├── services/
│   ├── achievement_service.py # Badge CRUD, auto-unlock, bonus XP, progress, history
│   ├── auth_service.py        # Argon2 hashing, 5-attempt lockout, acting-admin guard
│   ├── backup_service.py      # Hot SQLite+avatar ZIP backup, validation, atomic restore
│   ├── category_service.py    # Activity category CRUD + soft deactivation
│   ├── dashboard_service.py   # Teacher Dashboard KPIs, rankings, and Plotly datasets
│   ├── leaderboard_service.py # Unified ranking, tie-breaks, period bounds, mode filter
│   ├── points_service.py      # Immutable XP ledger (award, deduct, bulk, reverse, reconcile)
│   ├── profile_service.py     # Individual student profile stats, chart series, badges
│   ├── report_service.py      # 8 timezone-aware, filterable reports
│   ├── settings_service.py    # Typed persistent application_settings
│   └── student_service.py     # Student CRUD, avatars, archiving, CSV/XLSX import-export
├── utils/
│   ├── exporters.py        # CSV, formatted OpenPyXL Excel, and ReportLab PDF exporters
│   ├── logging_config.py   # Rotating file logger (logs/classxp.log)
│   └── timezone.py         # UTC & local calendar day/week/month bound helpers
├── views/                  # 9 Streamlit navigation pages + individual student profile
├── tests/                  # Automated pytest suite (43+ tests covering TEST 1..TEST 10)
├── data/                   # SQLite database directory (data/classxp.db)
├── backups/                # Backup ZIP archives
└── logs/                   # Rotating application logs
```
