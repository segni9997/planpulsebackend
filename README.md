# Hadaf planning API (Django + PostgreSQL)

REST backend for the 12-week planning workspace: organisation structure, role/permission
scoping, weekly actuals, submission + approval flow, and reporting/CSV export.

Stack: Django 6 · Django REST Framework 3 · PostgreSQL 16 (psycopg 3) · short-lived bearer sessions · CORS for the React app.

---

## 1. Run it with Docker (recommended)

```powershell
cd backend
docker compose up --build
```

That starts Postgres on host port **5433** (5432 is usually taken by a locally
installed PostgreSQL) and the API on `http://localhost:8000`. The `api` service
runs `migrate`, then `seed_demo --reset`, then `runserver` on every start.

Health check: <http://localhost:8000/api/health/>

To run only the database (and keep Django on the host), set `POSTGRES_PORT=5433`
in `.env` so Django talks to the container:

```powershell
docker compose up -d db
```

Stop / remove data:

```powershell
docker compose down          # keeps the hadaf_pgdata volume
docker compose down -v       # wipes it
```

## 2. Run it locally without Docker

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env
# edit .env if your Postgres user/password/host differ

python manage.py migrate
python manage.py seed_demo --reset
python manage.py runserver 8000
```

Create the Postgres database once if it does not exist:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\create-db.ps1
```

The script asks for a superuser password (usually `postgres`), then creates or
updates the `hadaf` role, creates the `hadaf` database, runs migrations and seeds
the demo workspace. It is safe to re-run.

Equivalently, by hand:

```sql
CREATE ROLE hadaf LOGIN PASSWORD '1212' CREATEDB;
CREATE DATABASE hadaf OWNER hadaf;
```

### Troubleshooting: `password authentication failed for user "hadaf"`

This means PostgreSQL is reachable but the role/password does not match `.env`.
It is not a Django problem. On a native Windows install:

1. Confirm which server owns 5432: `Get-Service *postgres*` (a service means a
   local install, so the Docker container is not the one answering).
2. Confirm the auth methods: `Select-String pg_hba.conf -Pattern '^(local|host)'`.
   With `scram-sha-256` everywhere there is no password-less path in.
3. Run `scripts\create-db.ps1` to create the role, or point `.env` at the
   credentials that already exist.

### Without PostgreSQL

Set `DB_ENGINE=sqlite` in `.env` (or the environment) to run against `db.sqlite3`.
The test suite always uses SQLite, so tests never need a database server.

## 3. Environment variables

| Variable | Default | Notes |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | `dev-only-change-me-in-production` | Required in production |
| `DJANGO_DEBUG` | `true` | `false` in production |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,0.0.0.0` | Comma separated |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | `hadaf` / `hadaf` / `1212` | Database credentials |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `localhost` / `5432` | `db:5432` inside compose |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | The Next.js dev origin |
| `DJANGO_LOG_LEVEL` | `INFO` | |
| `DB_ENGINE` | unset | Set to `sqlite` to skip Postgres |
| `SESSION_WORKDAY_HOURS` | `10` | Absolute session limit, clamped to 8–12 hours |

## 4. Tests

```powershell
python manage.py test          # 35 tests, SQLite
python manage.py test planning.tests.ActualWriteTests -v 2
```

Covered: read scoping per role, cross-office write rejection, closed-week locking,
frozen submitted/approved rows, submit → approve → read-only, reject-with-note → reopen,
overview aggregates, and the BOM-prefixed 12-week CSV export (English + Amharic).

## 5. Demo accounts

`seed_demo` creates one tenant (*Regional Planning Bureau*), 4 clusters, 6 offices,
6 goals, 12 actions and a 12-week Quarter 2 cycle with W1 closed.

| Username | Password | Role | Sees |
| --- | --- | --- | --- |
| `hana` | `hadaf-demo` | Central coordinator | All clusters, full approval rights |
| `dawit` | `hadaf-demo` | Cluster coordinator | Social Development (Education, Health) |
| `abebe` | `hadaf-demo` | Office focal person | Revenue Office only |
| `mekdes` | `hadaf-demo` | Office focal person | Education Office only |
| `admin` | `hadaf-demo` | System administrator | Django admin |

Seed state: 12 approved, 4 submitted, 12 draft weekly records.

## 6. Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health/` | Liveness probe |
| `POST` | `/api/auth/login/` | `{username, password}` → 15-minute access token, session metadata, user; sets an HttpOnly refresh cookie |
| `POST` | `/api/auth/refresh/` | Renews access token from the refresh cookie; rejects idle or absolute expiry |
| `POST` | `/api/auth/activity/` | Records user-driven activity for the idle timeout |
| `POST` | `/api/auth/logout/` | Revokes the refresh session and clears its cookie |
| `GET` | `/api/auth/me/` | Current user |
| `GET` | `/api/bootstrap/` | Tenant, fiscal year, quarter, weeks, months, clusters, offices, units, roles, permission catalog, session scope |
| `GET` | `/api/actions/` | 12-week action rows; filters `?office=&cluster=&search=` |
| `POST` | `/api/actuals/bulk/` | `{items: [{action_id, week_id, actual_value, variance_remark}]}` — validates everything, then writes |
| `POST` | `/api/weeks/<week_id>/submit/` | `{office_id}` → submits that office's drafts for the week |
| `GET` | `/api/weeks/<week_id>/submit-options/` | Which offices have drafts to submit |
| `GET` | `/api/approvals/?status=PENDING\|ALL` | Review queue, scoped to the caller |
| `POST` | `/api/approvals/<id>/decision/` | `{decision: "APPROVE"\|"REJECT", note}` — reject requires a note |
| `GET` | `/api/reports/overview/` | Completion, pace, cluster progress with a status band, weekly trend, goal states, active thresholds |
| `GET` | `/api/reports/thresholds/` | The two colour cut-offs (`green_min`, `amber_min`) and the three band colours (`on_track_color`, `at_risk_color`, `lagging_color`) |
| `PUT` | `/api/reports/thresholds/` | `{green_min, amber_min, on_track_color, at_risk_color, lagging_color}` — colours are `#RRGGBB`; needs summary-report export plus plan update rights, audited |
| `GET` | `/api/reports/export/?type=xlsx\|csv&start=&end=&subcity=&office=&cluster=&status=&search=&lang=` | Excel (frozen header, sized columns, coloured status) or UTF-8 BOM CSV; weeks outside `start`/`end` are dropped |
| `GET` | `/api/roles/` · `/api/roles/<id>/permissions/` | Role list and permission rules |
| `GET` | `/api/assignments/` · `/api/org/structure/` | Role assignments and org tree |

Send the access token as `Authorization: Bearer <token>`. Access tokens last 15 minutes;
refresh cookies are HttpOnly. Sessions expire after 30 minutes idle (15 minutes for
administrators) or at the 10-hour absolute workday limit. Requests and refreshes do
not count as user activity; the React client records actual interactions. The client
warns two minutes before expiry and preserves unsaved weekly grid drafts in tab
storage for restoration after signing in again.

### Write rules enforced server-side

- Every item in a bulk save is validated before anything is written; one bad row rejects the batch.
- Closed weeks reject writes.
- `SUBMITTED` / `APPROVED` rows are frozen until rejected.
- Re-saving a `REJECTED` row returns it to `DRAFT`.
- Rejections must carry a reason; every decision is written to the audit log.
- Requests cannot read or write outside the caller's office/cluster scope.

## 7. Layout

```
backend/
  config/       settings, root urls, wsgi/asgi
  organization/ Tenant, Cluster, Office
  accounts/     User, Role, PermissionRule, RoleAssignment, AuditLog, scoping.py
  planning/     FiscalYear, Quarter, Month, Week, Goal, ActionItem,
                PeriodAllocation, WeeklyActual, Approval, services.py
  reporting/    overview + CSV export views
```

`planning/services.py` holds the business rules (scope-aware queries, bulk upsert,
submission, approval decisions, aggregates) so the views stay thin.

## 8. Connecting the frontend

In `planfe/`, copy `.env.local.example` to `.env.local`:

```
NEXT_PUBLIC_API_URL=http://localhost:8000
```

Without a saved token the UI runs in offline demo mode. Sign in under **Roles & access**
with one of the demo accounts above to switch to the live API.

## 9. Adding a quarter or a fiscal year

Every quarter needs three months and twelve weekly rows, so it is written by a command
rather than by hand in the admin. Start by reading what exists:

```powershell
python manage.py create_quarter --list
```

That prints one line per fiscal year and one line per quarter, marking the active year
and the quarter the dashboard currently reads:

```
2018  Fiscal year 2018  (2025-09-11 → 2026-09-10)  ← active year
    Q1  Quarter 1  (2025-09-11 → 2025-12-03)  12 weeks
    Q2  Quarter 2  (2025-12-04 → 2026-02-25)  12 weeks  ← dashboard
```

**The next quarter in the same year** — the sequence and start date follow the newest
quarter, so `--dry-run` first, then drop it:

```powershell
python manage.py create_quarter --dry-run
python manage.py create_quarter --activate
```

**A specific quarter** (repeat `--dry-run` to see the dates before writing):

```powershell
python manage.py create_quarter --sequence 3 --start 2026-03-01 --activate
```

**A quarter in a new fiscal year** — passing an unknown `--year` creates the year and its
first quarter in the same transaction, deriving the year's start and end dates:

```powershell
python manage.py create_quarter --year 2019 --sequence 1 --start 2026-09-11 --activate
```

Useful flags: `--end` (defaults to start + 83 days), `--label`, `--cycle-label`,
`--months "Meskerem,Tikimt,Hidar"`, `--tenant <slug>`. Only one quarter per fiscal year
can be active; `--activate` closes the previous one's write windows in the same move.
