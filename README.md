# Flask Library API

A small Flask app demonstrating a JSON API for a library, using [peewee](https://docs.peewee-orm.com/) as the ORM with a PostgreSQL database that runs in Docker. It has three tables — `users`, `books`, and `loans` — and endpoints to create a loan for a user and to fetch loans as JSON.

## Project structure

```
app/
├── __init__.py      # create_app() application factory + init-db CLI command
├── auth.py          # login/logout/dashboard blueprint (session-cookie auth, no extension)
├── docs.py          # /docs (Swagger UI) and /openapi.yaml
├── openapi.yaml     # OpenAPI description of the JSON API
├── database.py      # peewee PostgresqlDatabase instance, configured by DATABASE_URL
├── models.py        # User, Book, Loan, Session models
├── observability.py # metrics, JSON logging and tracing setup
├── routes.py        # /api blueprint with the endpoints, plus /health
└── session.py       # server-side sessions stored via peewee
templates/           # login, dashboard, book catalog and add-book pages
observability/       # Prometheus, Grafana, Loki, Promtail and Tempo stack
compose.yaml         # the flask-app and postgres services; includes observability/ so `docker compose up` works from the root
Dockerfile
docker-entrypoint.sh # seeds the DB when SEED_DB=1, then starts gunicorn
run.py               # entry point for the dev server
requirements.txt
requirements-dev.txt # requirements.txt plus the test tools
tests/               # integration tests against a throwaway Postgres container
```

## Setup

Two ways to run it: a local virtualenv, or Docker. Both need Docker Desktop,
because Postgres always runs in a container. The virtualenv auto-reloads on save; Docker brings up the observability stack alongside the app
(or [just the app](#option-b-without-observability), if you don't need it).

### Option A — local virtualenv

Requires Python 3.10+.

1. Create and activate a virtual environment:

   ```bash
   python3 -m venv venv
   source venv/bin/activate   # on Windows: venv\Scripts\activate
   which pip # should show something like `/Users/logan/repos/flask-project/venv/bin/pip`
   ```

2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Create your `.env`, which holds the PostHog settings the app needs to start:

   ```bash
   cp env.example .env   # then fill in POSTHOG_PROJECT_TOKEN
   ```

4. Start Postgres and wait until it accepts connections:

   ```bash
   docker compose up -d --wait postgres
   ```

5. Create the tables and seed test data (4 users, 4 demo books and 10,000 generated ones — see [Users and roles](#users-and-roles) and [Generated books](#generated-books)):

   ```bash
   flask --app run init-db
   ```

6. Start the dev server:

   ```bash
   python run.py
   ```

   It listens on http://127.0.0.1:5001 and reloads on save. It connects
   to `postgresql://library:library@localhost:5432/library` unless you set
   `DATABASE_URL`. If port 5432 is already taken, change the host port in
   `compose.yaml` and set `DATABASE_URL` in `.env` to match.

### Option B — Docker

Requires Docker Desktop. No Python install, no venv, and no separate `init-db`
step — the container seeds itself on the way up.

1. Create your `.env` — it's gitignored, so a fresh clone won't have one, and
   compose refuses to start without it:

   ```bash
   cp env.example .env   # then fill in POSTHOG_PROJECT_TOKEN
   ```

2. Build and start everything, from the project root:

   ```bash
   docker compose up --build
   ```

   The app comes up on http://localhost:5001 — same as the dev server — plus
   Postgres and the five observability backends. Log in with `ada@example.com` / `password`.

   That terminal now shows live logs, so leave it open and use a new tab for
   the commands below.

3. Apply code changes by rebuilding just the app:

   ```bash
   docker compose up --build -d flask-app
   ```

4. Generate some traffic for the Grafana dashboards (http://localhost:3001) with
   the 30-second k6 smoke test:

   ```bash
   docker compose --profile loadtest run --rm k6
   ```

   Other scripts and heavier loads are in [Load testing with k6](#load-testing-with-k6).

5. Stop everything with `Ctrl+C` in the log terminal, or from another tab:

   ```bash
   docker compose down      # add -v to also wipe the database volume
   ```

To reset or reseed the data, see [Reseeding the database](#reseeding-the-database).
Inspecting the database and the Grafana dashboards are covered in [Running with
the observability stack](#running-with-the-observability-stack). The data lives
in the `postgres-data` named volume, which Option A uses too.

### Option B, without observability

To run the Docker app without the five observability containers, start only
Postgres and the `flask-app` service, and blank out the trace exporter endpoint:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT= docker compose up --build --no-deps postgres flask-app
```

- `--no-deps postgres flask-app` starts just those two — Prometheus, Grafana, Loki,
  Promtail and Tempo stay down, so nothing scrapes `/metrics` and there are
  no dashboards.
- The leading `OTEL_EXPORTER_OTLP_ENDPOINT=` overrides the compose default of
  `http://tempo:4318` with an empty value, so the app still creates spans (log
  lines keep their `trace_id`) but exports them nowhere, instead of endlessly
  retrying against a Tempo that isn't running.

Everything else is identical to the full stack: same URL, same seeded logins,
same `.env` requirement, same `postgres-data` database volume — so your data
carries over if you later bring up the full stack with a plain
`docker compose up`.

Stop it with `docker compose down` as usual (`-v` also wipes the database
volume). After a code change, rerun the same command with `-d` to rebuild and
recreate the app. One caveat: if the full stack is already running, the
command above only recreates `flask-app` (now pointed at nothing) and leaves
the other five containers running — `docker compose down` first if you want
them gone.

## Users and roles

Every user has a `role` field (`app/models.py`) that is either `member` (the default for new users) or `admin`. Authentication is hand-rolled on Flask's `session`/`g` — no auth extension. Logging in stores `user_id` in the session, and a `before_app_request` hook in `app/auth.py` loads the user onto `g.user` for each request. Sessions themselves are server-side: the custom `PeeweeSessionInterface` (`app/session.py`) keeps the session contents in the `session` table and puts only a random session id in the cookie, so a login can be revoked by deleting its row. Logged-in sessions expire after 14 days (`PERMANENT_SESSION_LIFETIME`), and expired rows are purged on startup. The role check itself lives in the `admin_required` decorator in `app/auth.py`, which stacks `@login_required` so anonymous requests get redirected to the login page while a logged-in non-admin gets a `403`.

### Seeded accounts

`flask --app run init-db` creates these four users:

| Name | Email | Password | Role |
|-|-|-|-|
| Admin | `admin@example.com` | `password` | `admin` |
| Ada Lovelace | `ada@example.com` | `password` | `member` |
| Grace Hopper | `grace@example.com` | `password` | `member` |
| Alan Turing | `alan@example.com` | `password` | `member` |

They all share the same password, set by `DEMO_PASSWORD` in `app/__init__.py`. These are throwaway local demo credentials — stored hashed via werkzeug, but obviously not something to carry into a deployed environment.

Seeding is idempotent — re-running `init-db` resets each seeded user's password and role but leaves any users you added yourself alone.

### What each role can do

| Area | Member | Admin |
|-|-|-|
| Log in, view `/dashboard` | ✅ | ✅ |
| Create a loan (dashboard form or `POST /api/loans`) | ❌ | ✅ (if a copy is free) |
| Browse the catalog at `/books` | ❌ | ✅ |
| View a book's loan history at `/books/<id>/loans` | ❌ | ✅ |
| Mark a loan returned | ❌ | ✅ |
| Add a book at `/books/new` | ❌ | ✅ |

Members still see the dashboard's "Create a loan" card, rendered locked with a 🔒 rather than hidden, so the feature is discoverable. The nav bar takes the opposite approach and omits the book links entirely for members, since those routes would only return a `403`.

Note that the read-only loan endpoints — `GET /api/loans` and `GET /api/loans/<id>` — carry no auth decorator at all, so they are reachable without logging in. Only `POST /api/loans` is admin-gated.

## Book quantity and availability

Each book carries a `quantity` — how many copies the library owns. **Available to loan** is `quantity` minus the book's outstanding (unreturned) loans, and the `/books` table shows all three numbers. A book with nothing left is greyed out in the table and appears disabled in the dashboard's book picker.

Both loan-creation paths refuse to over-loan:

| Path | When exhausted |
|-|-|
| Dashboard loan form | Redirects back with an error flash, no loan created |
| `POST /api/loans` | `409 Conflict` with a JSON `error`, no loan created |

The picker's disabled options are only a hint — the server re-checks on every submit, so the rule holds even if the form is bypassed.

### Searching the catalog

`/books` shows 50 books per page (`BOOKS_PER_PAGE` in `app/books.py`), sorted by title. The search box matches any part of a title, author or ISBN, ignoring case, and ISBNs can be typed with or without hyphens. Both live in the URL, so a view can be linked to: `/books?q=smith&page=2`.

The book picker on the dashboard's loan form uses the same matching. It loads up to 20 suggestions at a time from `GET /books/search?q=` (admin only, JSON) as you type.

### Returning a book

Each outstanding loan on `/books/<id>/loans` carries a **Mark as returned** button. Marking a loan returned stamps `returned_at` and frees the copy immediately — the book's availability goes back up and it becomes selectable in the book picker again. The action is admin-only and idempotent: submitting twice (a double-click, or a stale page) reports that the loan was already returned rather than overwriting the original date.

Returned loans stay in the table as history. Any loan returned before this feature existed shows `—` under "Returned on" — the timestamp genuinely wasn't recorded, and it isn't backfilled with a made-up date.

Quantity is set when adding a book at `/books/new` (minimum 1, defaults to 1). There is no UI for changing it afterwards; use the shell, as with roles below. The four demo books get 3 / 2 / 2 / 1 copies, and — like seeded user passwords — `init-db` resets those quantities on every run, so a manual change to a *demo* title won't survive re-seeding. Books you add yourself are never touched.

### A note on schema changes

`create_app()` calls `create_tables(safe=True)`, which only creates *missing tables* — it never adds a column to a table that already exists. After changing a model, either run the matching `ALTER TABLE` in `psql` or, if you don't need the data, reset the database with `docker compose down -v`.

### Promoting a user to admin

There's no UI for changing roles. Do it from a shell:

```bash
flask --app run shell
```

```python
from app.models import User
u = User.get(User.email == "grace@example.com")
u.role = "admin"
u.save()
```

## Running with the observability stack

`compose.yaml` runs the app in Docker alongside the `observability/` backends — Prometheus (metrics), Loki + Promtail (logs), Tempo (traces) and Grafana (dashboards). Requires Docker Desktop.

1. Create your `.env` if you haven't already — it's gitignored, so a fresh clone
   won't have one, and compose refuses to start without it:

   ```bash
   cp env.example .env   # then fill in POSTHOG_PROJECT_TOKEN
   ```

2. Build and start everything, from the project root:

   ```bash
   docker compose up --build
   ```

   That one command brings up the app and all five observability services, and
   seeds the database on the way up — no second terminal needed. Log in with
   `ada@example.com` / `password`.

3. Generate some traffic (creating a loan needs an admin login, so the first command saves a session cookie):

   ```bash
   curl -c /tmp/library-cookies -d 'email=admin@example.com&password=password' http://127.0.0.1:5001/login
   curl -b /tmp/library-cookies -X POST http://127.0.0.1:5001/api/loans
   curl http://127.0.0.1:5001/api/loans
   ```

4. Open Grafana at http://localhost:3001 (`admin` / `secretpassword`) and go to the **Library App** dashboard.

Once running, these are the pieces:

| Service | URL |
|-|-|
| Flask app | http://localhost:5001 |
| Grafana | http://localhost:3001 (`admin` / `secretpassword`) |
| Prometheus | http://localhost:9090 |
| Tempo | http://localhost:3200 |
| Loki | http://localhost:3100 |

The app exposes `/metrics` for Prometheus and `/health` for a dependency-free liveness check.

### Applying code changes

The Dockerfile bakes the source in with `COPY . .`, so there's no live mount — after editing any Python or template file, rebuild and recreate just the app container:

```bash
docker compose up -d --build flask-app
```

The five observability services keep running untouched. The database lives on a named volume, so it survives the rebuild. Follow the logs to confirm gunicorn came back up cleanly:

```bash
docker compose logs -f flask-app
```

For faster iteration on app behavior alone, run the dev server directly — `python run.py` auto-reloads on save — but it runs without the observability backends, so use Docker when you want changes to show up in Grafana.

**Both ways of running the app share one database.** Postgres is published on `127.0.0.1:5432`, and `python run.py` connects to it by default, so data created through the container shows up in the dev server and vice versa.

To query it live, open a `psql` shell in the container:

```bash
docker compose exec postgres psql -U library
```

`user` is a reserved word in Postgres, so quote that table: `SELECT * FROM "user";`. To use a database GUI instead, connect to `postgresql://library:library@localhost:5432/library`.

### Reseeding the database

#### Start over with a clean database

This permanently deletes all loans, chat messages, and any users and books you added:

```bash
docker compose down -v
docker compose up --build
```

The app recreates the tables and seeds them as it starts. `-v` also wipes the stored Grafana, Loki and Tempo data. The provisioned dashboards come back, but your log and trace history, and anything you created in Grafana, won't.

To wipe only the database and keep the observability data, use these instead (requires [`jq`](https://jqlang.org/)):

```bash
docker compose down
docker volume rm "$(docker compose config --format json | jq -r '.volumes["postgres-data"].name')"
docker compose up --build
```

#### Re-run the seed and keep your data

With the stack running:

```bash
docker compose exec flask-app flask --app run init-db
```

This restores any missing demo users and books, and resets the demo users' passwords and the demo books' quantities. Loans, chat messages, and anything you added are left alone. It also runs every time the `flask-app` container starts.

#### Generated books

Besides the four demo books, seeding adds 10,000 books made up by [Faker](https://faker.readthedocs.io/). Their ISBNs all start with `97999`, which no real book uses. Re-seeding only restores missing ones, so it never creates duplicates or overwrites your edits. To change how many there are, set `GENERATED_BOOK_COUNT` in `app/__init__.py`; lowering it doesn't delete books that already exist.

### How the compose files fit together

The root `compose.yaml` defines the `flask-app` service and `include:`s `observability/docker-compose.yml`, which defines the five observability backends. They share one compose project, so the app and the backends land on the same `library-network` — that's how `prometheus.yml` reaches the app by its `flask-app` service name. Seeding runs from `docker-entrypoint.sh` before gunicorn starts, gated on `SEED_DB=1` (set on the `flask-app` service) so the image doesn't create demo users anywhere else. It's idempotent, so it re-runs harmlessly on every restart.

### What's wired up

- **Metrics** — `prometheus-flask-exporter` serves `/metrics` on the app's own port; Prometheus scrapes it every 10s. Alongside the HTTP metrics, the app exports database query metrics (see below).
- **Logs** — the app logs JSON to stdout; Promtail discovers the container over the Docker socket and ships lines to Loki. Query them with `{service_name="flask-app"} | json`.
- **Traces** — OpenTelemetry instruments Flask and psycopg2, exporting spans to Tempo over OTLP. Each log line carries the `trace_id`, so you can jump from a span straight to its logs in Grafana. Every query gets its own span inside the request that ran it, carrying the parameterized SQL but not the values.

### Database metrics

`app/db_metrics.py` wraps peewee's `execute_sql` (which its queries pass through) and exposes these on `/metrics`:

- `db_queries_total{operation,status}` — counter of queries by SQL operation (`SELECT`/`INSERT`/`UPDATE`/`DELETE`/`CREATE`/…) and `ok`/`error`.
- `db_query_duration_seconds{operation}` — histogram of query duration (sub-millisecond buckets).
- `db_size_bytes` and `db_table_rows{table}` — gauges sampled at scrape time by a custom collector, which reads via its own uninstrumented connection so it neither inflates the query counters nor emits spans.

Each query is also logged (logger `app.db`, one JSON line per statement) with its `operation`, `duration_ms`, and `status`. The SQL logged is the parameterized template — placeholders, not values — so parameter values are never written to the logs.

The **PostgreSQL** dashboard in Grafana (provisioned from `observability/grafana/provisioning/dashboards/postgres.json`) charts query rate and latency percentiles by operation, queries per HTTP request, database size, and row counts per table. Its **Recent queries** panel lists every statement executed, newest first, from the `app.db` logs:

```logql
{service_name="flask-app"} | json | logger="app.db" | line_format "{{.operation}}  {{.duration_ms}}ms  {{.msg}}"
```

(The main Library App dashboard's log panel filters these out with `logger!="app.db"` so it isn't flooded by query lines.) To find the slowest individual statements, search the query spans in Tempo.

### Querying logs in Loki

Logs are JSON, one object per line. In Grafana → **Explore** with the Loki data source (or a Loki panel), run these LogQL queries.

All log lines from the app:

```logql
{service_name="flask-app"} | json
```

All "loan created" logs (emitted by the dashboard form):

```logql
{service_name="flask-app"} |= "created a loan"
```

Parse the JSON fields, so you can add columns or filter on them:

```logql
{service_name="flask-app"} | json | msg =~ `.*created a loan.*`
```

Only loans created by a specific user (e.g. user 2):

```logql
{service_name="flask-app"} | json | logger="app.auth" | msg =~ `user 2 has created a loan.*`
```

Count loans created over time (turns it into a graph):

```logql
sum(count_over_time({service_name="flask-app"} |= "created a loan" [5m]))
```

Reach for the `|=` line filter by default — it matches the substring before any JSON parsing, so it's the cheapest option. Add `| json` only when you want individual fields (`trace_id`, `uri`, `logger`) broken out in the table, or need to filter on one.

## Running tests

```bash
pip install -r requirements-dev.txt
pytest
```

Docker has to be running. These are integration tests: requests go through
Flask's test client to a real Postgres, which
[Testcontainers](https://testcontainers-python.readthedocs.io/) starts in its own
container on a random port. The tables are recreated before every test, and the
container is destroyed at the end of the run, so the development database is
never touched. Only PostHog is mocked. The fixtures are in `tests/conftest.py`.

## Load testing with k6

Load tests live in `k6/` and run as an opt-in Docker Compose service (`profiles: [loadtest]`), so a plain `docker compose up` never starts them. k6 streams its metrics into the existing Prometheus via remote write, and Grafana provisions a **k6 Prometheus** dashboard (from `observability/grafana/provisioning/dashboards/k6-prometheus.json`) next to the app dashboards.

With the stack up (`docker compose up --build -d`), run the default smoke test against the public endpoints:

```bash
docker compose --profile loadtest run --rm k6
```

Pick a script and intensity with env vars:

```bash
K6_SCRIPT=browse.js MODE=load docker compose --profile loadtest run --rm k6
K6_SCRIPT=writes.js docker compose --profile loadtest run --rm k6
K6_SCRIPT=chat.js MODE=load docker compose --profile loadtest run --rm k6
```

- **Scripts** — `public.js` (`/health`, `/api/loans`; no auth), `browse.js` (login, then `/dashboard`, `/settings`, `/books` with the session cookie), `writes.js` (`POST /api/loans` then return the loan in the same iteration; 409s are counted in a `loan_conflicts` metric, not failed), `chat.js` (opens WebSockets against `/chat/ws` and loads `/chat`).
- **Modes** — `smoke` (1 VU, 30s — the default), `load` (ramp to 10 VUs over 5m), `stress` (ramp to 50 VUs). Shared scenario presets and the login helper are in `k6/helpers.js`.

Results appear live in Grafana (<http://localhost:3001>) on the **k6 Prometheus** dashboard; filter runs with its `testid` variable. The end-of-run summary also prints to the terminal.

To run against a locally running app instead (requires [k6 installed](https://grafana.com/docs/k6/latest/set-up/install-k6/), e.g. `brew install k6`):

```bash
k6 run -e BASE_URL=http://127.0.0.1:5001 k6/public.js
```

Two caveats: write throughput is limited by design — there is a single gunicorn worker, and loans for the same book wait on a row lock. `writes.js` exists to measure that ceiling, not to pass at high VU counts. And although `writes.js` returns each loan it creates, returned loan rows still accumulate slowly; reset the database with `docker compose down -v`.

### Chat

`chat.js` runs two scenarios at once: `chat_socket` opens a WebSocket per VU, posts a message every 2s for 10s, and `chat_page` loads `/chat` so the cost of rendering the 50-message history is measured separately. Tune the socket session with `-e CHAT_SESSION_MS=…` and `-e CHAT_SEND_INTERVAL_MS=…`.

Beyond the built-in `ws_*` metrics it records two custom ones, both thresholded, because the `ws_*` set only covers the handshake and raw frame counts:

- `chat_echo_latency` — send to seeing your own message arrive back on the broadcast. This is the number that describes chat responsiveness; each message carries a `k6-vu<N>-iter<N>` token so a VU can pick its own echo out of everyone else's fan-out.
- `chat_echo_delivered` — the share of sent messages whose broadcast came back before the socket closed. Anything under 1.0 means dropped fan-out.

The hard ceiling here is threads, not Postgres: gunicorn runs `--workers 1 --threads 32` and flask-sock parks one thread per open socket for its entire lifetime, so sockets are drawn from the same pool that serves HTTP. `chat.js` caps its scenarios at 20 + 5 VUs for that reason — past ~32 concurrent sockets the app stops answering HTTP at all, including k6's own logins, which looks like a hang rather than a clean failure. To probe further, raise `--threads` in the `Dockerfile` `CMD` first. Note also that chat messages are never deleted, so every run grows `chatmessage`; `docker compose down -v` resets it.

## API endpoints

Interactive docs are at http://localhost:5001/docs, where you can also try requests out. Log in as an admin first for the endpoints with a lock. The page loads Swagger UI from a CDN, so it needs an internet connection.

They're generated from `app/openapi.yaml`, which is written by hand. When you add or change a JSON endpoint, update that file too: `tests/test_docs.py` fails if a route is missing or a response no longer matches.

### Create a loan — `POST /api/loans`

Admin only, so log in first and save the session cookie. Without it, you're redirected to the login page and no loan is created:

```bash
curl -c /tmp/library-cookies -d 'email=admin@example.com&password=password' http://127.0.0.1:5001/login
```

With no body, it creates a loan using seeded test data (first user, first book):

```bash
curl -b /tmp/library-cookies -X POST http://127.0.0.1:5001/api/loans
```

Returns `409 Conflict` with `{"error": "No copies of \"…\" are available"}` if every copy of the book is already on loan — see [Book quantity and availability](#book-quantity-and-availability).

Or specify the user and book:

```bash
curl -b /tmp/library-cookies -X POST http://127.0.0.1:5001/api/loans \
  -H "Content-Type: application/json" \
  -d '{"user_id": 2, "book_id": 3}'
```

Response (`201 Created`):

```json
{
  "id": 1,
  "user": {
    "id": 2,
    "name": "Ada Lovelace",
    "email": "ada@example.com",
    "role": "librarian",
    "roles": ["librarian", "member"],
    "timezone": "UTC",
    "time_format": "12"
  },
  "book": {
    "id": 3,
    "title": "Designing Data-Intensive Applications",
    "author": "Martin Kleppmann",
    "isbn": "9781449373320",
    "quantity": 2,
    "copies_available": 1
  },
  "loaned_at": "2026-07-08T12:00:00+00:00",
  "due_date": "2026-07-22",
  "returned": false,
  "returned_at": null
}
```

### Get all loans — `GET /api/loans`

```bash
curl http://127.0.0.1:5001/api/loans
```

Returns a JSON list of all loans, each including its user and book.

### Get a loan by id — `GET /api/loans/<id>`

```bash
curl http://127.0.0.1:5001/api/loans/1
```

Returns the loan as JSON, or a `404` with `{"error": "Loan 1 not found"}` if it doesn't exist.
