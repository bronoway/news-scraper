# News Scraper

News Scraper is a Python-based news article ingestion service. It discovers
articles through RSS feeds and XML sitemaps, retrieves and extracts their content,
validates and deduplicates records, and stores structured information in SQLite.
It includes automated collection, an authenticated REST API and a browser-based
dashboard for browsing articles and, for administrators, monitoring source health and extraction failures.

## Languages

| Language | Use |
|---|---|
| Python | Scraper, API, authentication, scheduling, database operations and tests |
| JavaScript | Browser dashboard, API integration, live updates and frontend tests |
| HTML | Dashboard and login markup |
| CSS | Styling, responsive layouts and animations |
| SQL | Database queries and schema migrations |
| YAML | Source configuration, Docker Compose and GitHub Actions |

Python and JavaScript are the main programming languages. HTML and CSS are
markup and styling languages; SQL is a database query language and YAML is
a configuration format.

## Features

- RSS/Atom feeds, XML sitemaps, Google News sitemaps and sitemap indexes.
- Configurable publishers, discovery schedules and article validation rules.
- HTTP timeouts, bounded retries, allowed-domain checks and robots.txt-based
  request spacing.
- Article title, body, author, publication date, canonical URL and other metadata
  extraction; compressed raw HTML stored in the database.
- URL normalization and duplicate detection using URLs, canonical URLs and
  normalized title/body content hashes.
- Automatic collection through APScheduler, manual failed-article retry and
  per-source extraction statistics.
- Private dashboard and REST API with administrator and viewer access.
- Versioned database migrations, structured logging and a runtime health endpoint.
- Docker Compose deployment with HTTPS reverse proxy and GitHub Actions CI.

## Architecture

```mermaid
flowchart TD
    A[News publishers] --> B[RSS and sitemap discovery]
    B --> C[Rate-limited HTTP fetching]
    C --> D[Article extraction]
    D --> E[Validation and deduplication]
    E --> F[(SQLite database)]
    F --> G[FastAPI]
    G --> H[Authenticated dashboard]
    I[APScheduler] --> B
```

The production API and scheduler share per-source runners, locks and HTTP
clients in a single process. SQLite stores publisher configuration, articles,
raw HTML, pipeline events, users and authentication sessions.

## Technology stack

| Area | Technology |
|---|---|
| Language | Python 3.11 or newer |
| Discovery and retrieval | feedparser, lxml, HTTPX |
| Content extraction | Trafilatura |
| Configuration | Pydantic, PyYAML |
| Database | SQLite, SQLModel, SQLAlchemy |
| Migrations | Alembic |
| Scheduling | APScheduler 3 |
| API/server | FastAPI, Uvicorn |
| Dashboard | HTML, CSS, JavaScript |
| Authentication | pwdlib with Argon2id, server-side sessions |
| Dependency management/build | uv, Hatchling |
| Testing/linting | Pytest, Ruff |
| Deployment/CI | Docker Compose, Caddy, GitHub Actions |

## Getting started

### Choose an environment

| Environment | Configuration file | Database | Access |
|---|---|---|---|
| Local demo | .env.demo | data/demo.db | Loopback HTTP |
| Portfolio preview | .env.preview | data/preview.db | HTTPS through Tailscale Funnel |
| Production | .env.production | Persistent Docker volume | HTTPS through Caddy |

Start with the local demo. Both demo environments use three fictional
publishers; the Guardian remains disabled. The example files are tracked
in Git, but the actual environment files and databases are not.

### Prerequisites

- Git, Python 3.11+ and [uv](https://docs.astral.sh/uv/).
- Python 3.12 is used in CI and the production image.
- Node.js 22+ is required only for JavaScript tests, not to run the dashboard.
- Tailscale is needed only for the portfolio preview.
- Docker Engine and Docker Compose are needed only for container deployment.

## Start the app locally (Windows PowerShell)

Use the VS Code terminal or PowerShell. Run every command from the repository
root (the directory containing pyproject.toml). No Docker, Tailscale or frontend
build process is required for local access.

### 1. Install or update the project

For a new checkout:

```powershell
git clone https://github.com/bronoway/news-scraper.git
cd news-scraper
uv sync --locked --extra dev
```

If the repository is already cloned, stop the running app and publisher before
updating it; do not clone it again:

```powershell
git pull origin main
uv sync --locked --extra dev
```

If uv is not recognized, install it from the uv documentation and reopen
the terminal before continuing.

### 2. Create the local configuration

```powershell
if (-not (Test-Path .env.demo)) { Copy-Item .env.demo.example .env.demo }
Test-Path .env.demo
notepad .env.demo
```

The template uses data/demo.db, config/sources.demo.yaml and
http://127.0.0.1:8000. Keep NEWS_ENVIRONMENT=development and
NEWS_AUTH_COOKIE_SECURE=false for this loopback-only demo. Set
NEWS_EMBEDDED_SCHEDULER=false during initial manual collection.
Use the preview environment, not this development configuration, for
internet access. Check for conflicting NEWS_* process environment overrides
in each terminal. Set NEWS_CONTACT_URL to a real crawler contact before
collecting from a real publisher.

On Linux/macOS, the equivalent non-overwriting copy command is:

```bash
test -e .env.demo || cp .env.demo.example .env.demo
```

The Python and uv commands below otherwise work on all supported platforms
when run from the repository root.

### 3. Initialize the database and accounts

With the API and any standalone scheduler stopped:

```powershell
uv run --no-sync --env-file .env.demo python -m news_scraper.cli migrate
uv run --no-sync --env-file .env.demo python -m news_scraper.cli db-status
uv run --no-sync --env-file .env.demo python -m news_scraper.cli create-user --username admin --role admin
uv run --no-sync --env-file .env.demo python -m news_scraper.cli create-user --username reader --role viewer
```

Enter a unique 15–128 character password at each hidden prompt. There are
no default accounts or passwords. Create each account only once per database;
if it already exists, sign in with it or use the password reset command in the
CLI reference. Migration is repeatable, but stop all writers and back up
existing data before schema changes. If the database predates Alembic, follow
the [legacy database adoption instructions](docs/database.md) first.

### 4. Terminal 1 — start the synthetic publisher

```powershell
uv run --no-sync python scripts/demo_publisher.py
```

Leave this terminal running. The publisher serves all three local feeds on
port 8765. Open http://127.0.0.1:8765/feed.xml to check the Demo Wire RSS feed.

### 5. Terminal 2 — preload articles

With the API stopped and NEWS_EMBEDDED_SCHEDULER=false in .env.demo, run
these commands sequentially. Each collects up to five new fictional articles;
allow time for the configured five-second request delay.

```powershell
uv run --no-sync --env-file .env.demo python -m news_scraper.cli run-once --source demo-wire --limit 5
uv run --no-sync --env-file .env.demo python -m news_scraper.cli run-once --source tech-bulletin --limit 5
uv run --no-sync --env-file .env.demo python -m news_scraper.cli run-once --source green-journal --limit 5
uv run --no-sync --env-file .env.demo python -m news_scraper.cli health-report --days 1
```

If collection fails, check the publisher and collection logs before proceeding.
Previously seen URLs are skipped; up to 15 articles can be preloaded from a fresh
database. Do not start a standalone scheduler alongside the API.

### 6. Terminal 2 — enable automatic collection and start the API

Open the local configuration:

```powershell
notepad .env.demo
```

Set the following value, save and close the file:

```dotenv
NEWS_EMBEDDED_SCHEDULER=true
```

Then start the API and embedded scheduler:

```powershell
uv run --no-sync --env-file .env.demo python -m news_scraper.cli serve --host 127.0.0.1 --port 8000
```

Leave both terminals running. Open
[http://127.0.0.1:8000/login](http://127.0.0.1:8000/login) in your browser.
Use 127.0.0.1 rather than localhost to match NEWS_AUTH_ORIGIN.
The endpoint [http://127.0.0.1:8000/healthz](http://127.0.0.1:8000/healthz)
checks database and scheduler availability.

### Everyday startup (after initial setup)

Do not recreate accounts, copy over environment files or preload articles on
every launch. Once the database is initialized and the scheduler is enabled
in .env.demo, run these two commands from separate terminals:

| Terminal | Command |
|---|---|
| 1: Publisher | `uv run --no-sync python scripts/demo_publisher.py` |
| 2: API | `uv run --no-sync --env-file .env.demo python -m news_scraper.cli serve --host 127.0.0.1 --port 8000` |

Open http://127.0.0.1:8000/login. The database and accounts persist across
restarts. The scheduler collects each feed hourly at its configured minute,
plus jitter. To shut down, press Ctrl+C in terminal 2, wait for the scheduler
and API to stop, then press Ctrl+C in terminal 1.

### Dashboard behavior

Sign in using the account created above. The authenticated dashboard is at
`/`, and interactive API documentation is available to administrators at
`/docs` in the default development configuration. The viewer can browse the overview,
article feed, detail and sources. Admin accounts additionally see statistics,
source health and failures with eligible retry controls. The UI refreshes every
30 seconds while visible and online, unless a request is pending, a retry is
running, or the user is interacting with the content. Returning to a visible
tab or reconnecting triggers a refresh. Articles are compared against the highest
stored article ID from the previous successful request: only newly collected
articles on the first page receive a 200 ms entry animation. Navigation, filter
changes, and pagination establish a fresh baseline without animations. Unchanged
article rows remain in place and reading position is preserved when possible.
The live announcement reports actual new articles, and reduced-motion preferences
disable entry animations. UTC timestamps are labelled. Administrators can see the
embedded scheduler state, active jobs, recorded collection starts and finishes,
last results, discovery history and upcoming execution times in System health.
The countdown updates locally once a second using the server's timestamp and
elapsed monotonic time; the underlying scheduler snapshot refreshes on the existing
30-second poll. When offline or due, it waits for fresh scheduler information
rather than guessing a new execution time.

### Frontend development

The frontend is packaged in `src/news_scraper/web/`. Edit `index.html` and
`login.html`, shared `assets/styles.css`, or the JavaScript modules under
`assets/`. The backend serves these files from the same origin at `/`,
`/login` and `/assets/`; no Node.js build or CDN is required. CSS uses Inter
when available on the device and system fonts otherwise. The dashboard's
hash navigation does not change the REST API routes. Restart the API after
editing HTML templates; reload the browser after changing static assets.
For a replacement frontend, use the existing authenticated API endpoints
through the same origin rather than exposing session tokens in JavaScript.

The three synthetic publishers share five original SVG illustrations as article image metadata.
The frontend only loads the known local assets, not arbitrary publisher image
URLs. The illustrations are fictional, not photographs of actual events.
Previously collected demo articles without image metadata show an image fallback;
new editions include the metadata automatically. No database reset is needed.

## Collecting synthetic articles

The synthetic publisher server hosts three fictional feeds. Each uses stable
URLs, publication timestamps and article content, even after restarting on
the same port. Each UTC hour adds one new edition to each rolling five-article
feed. Older editions remain accessible on the local server; editions that fall
out of the feed before collection are not backfilled. All stories are fictional.

| Source ID | Category | RSS path | Scheduled minute (UTC) |
|---|---|---|---|
| demo-wire | General and community | /feed.xml | 00 |
| tech-bulletin | Science and technology | /tech-bulletin/feed.xml | 20 |
| green-journal | Environment | /green-journal/feed.xml | 40 |

All three feeds use http://127.0.0.1:8765 and the paths above. Each source
keeps the five-second request delay, one concurrent fetcher and robots.txt checks.

Follow [Start the app locally](#start-the-app-locally-windows-powershell) for
initial collection and the embedded scheduler. To verify deduplication, with the
API stopped and the embedded scheduler disabled, repeat the preload commands
within the same UTC hour. Existing URLs are skipped; if an hour boundary passes
between runs, one new edition per feed may be available. Restart the API after
enabling the embedded scheduler again.

Alternatively, with the API stopped and the embedded scheduler disabled, start
standalone scheduled collection when needed:

```bash
uv run --no-sync --env-file .env.demo python -m news_scraper.cli start-scheduler
```

Use Ctrl+C to stop it. For concurrent dashboard access and scheduled collection
with shared rate-limiting state, set NEWS_EMBEDDED_SCHEDULER=true and restart the
API instead of launching the standalone scheduler. Do not run standalone
collection commands against the same database while the embedded scheduler
is active. Restart the application after modifying source configuration for
embedded collection.

### Source quality

Use the read-only consolidated report with a migrated database:

```bash
uv run --no-sync --env-file .env.demo python -m news_scraper.cli health-report --days 1 --format json
```

The command reports observed pipeline rates, metadata coverage, missing data,
and source freshness. See [quality reporting](docs/quality.md) for rate definitions,
labelled extraction checks and daily Windows Task Scheduler setup.

### Real publishers

The Guardian source (`guardian-world`) is retained in [config/sources.yaml](config/sources.yaml)
but disabled by default. Enable a real source only after confirming permission
to collect, retain and display its content, and configure a real crawler contact.
Use the original `.env.example` template for separate non-demo settings.

### CLI reference

These subcommands are passed to `python -m news_scraper.cli` (run through uv,
with the same environment file).

| Subcommand | Purpose |
|---|---|
| `migrate`, `init-db` | Apply schema revisions |
| `db-status` | Show installed and expected revisions |
| `adopt-db` | Record the revision of a verified legacy database |
| `run-once --source ID [--limit N]` | Run one collection; limit newly fetched articles |
| `show-articles --source ID [--limit N]` | List articles; defaults to 20 |
| `health --source ID [--days N]` | Source health; defaults to 7 days |
| `health-report [--days N] [--format text\|json]` | Consolidated quality report; defaults to 1 day, text |
| `start-scheduler [--run-now]` | Standalone scheduler; optionally start jobs immediately |
| `create-user --username NAME --role admin\|viewer` | Provision an account with a password prompt |
| `reset-password --username NAME` | Reset password and revoke the user's sessions |
| `serve [--host HOST] [--port PORT]` | API/dashboard; defaults to 127.0.0.1:8000 |

## Configuration

| Environment variable | Application default | Purpose |
|---|---|---|
| NEWS_DATABASE_URL | sqlite:///data/news.db | SQLite database location |
| NEWS_SOURCES_FILE | config/sources.yaml | Publisher configuration |
| NEWS_USER_AGENT_NAME | NewsScraperMVP | Crawler user agent name |
| NEWS_CONTACT_URL | https://example.com/contact | Placeholder; replace with a real contact |
| NEWS_CONNECT_TIMEOUT | 10 | HTTP connect timeout (seconds) |
| NEWS_READ_TIMEOUT | 30 | HTTP read timeout (seconds) |
| NEWS_MAX_RETRIES | 2 | Extra attempts after a retryable failure |
| NEWS_BACKOFF_BASE_SECONDS | 2 | Retry backoff base |
| NEWS_MAX_RETRY_AFTER_SECONDS | 60 | Maximum accepted Retry-After |
| NEWS_SCHEDULER_RUN_LIMIT | 25 | New article fetches per scheduled run |
| NEWS_SCHEDULER_JITTER_SECONDS | 60 | Random schedule offset (seconds) |
| NEWS_LOG_LEVEL | INFO | Logging level |
| NEWS_AUTH_ORIGIN | unset | Required exact public origin when serving |
| NEWS_AUTH_COOKIE_SECURE | true | HTTPS session cookies; false only for loopback development |
| NEWS_AUTH_SESSION_TTL_SECONDS | 3600 | Absolute session lifetime (60–86400 seconds) |
| NEWS_ENVIRONMENT | development | Development or production |
| NEWS_EMBEDDED_SCHEDULER | false | Run scheduler within the API process |
| NEWS_TRUSTED_PROXY_IPS | empty | Explicit trusted proxy IP addresses |
| NEWS_ENABLE_API_DOCS | true in dev, false in prod | Administrator interactive documentation |

NEWS_PUBLIC_HOST is additionally required by Compose to construct the public
HTTPS origin. Production uses a persistent SQLite path and sets the embedded
scheduler and secure cookies on; see [deployment configuration](docs/deployment.md)
for the exact Compose overrides and proxy setup.

## Authentication and API

Passwords are hashed with Argon2id. Random session tokens are issued in
HttpOnly, SameSite=Strict cookies (Secure in production); their hashes and
expiry times are stored in SQLite. Logout revokes the session. There is no
public registration. Administrators can inspect source health, statistics and
failures, request full stored article text, retry failed articles and access API
documentation. Viewers can read basic source metadata and article excerpts.

| Method | Endpoint | Access |
|---|---|---|
| GET | /healthz | Public runtime health probe |
| GET | /login | Public login page |
| POST | /auth/login | Public, rate-limited |
| POST | /auth/logout | Authenticated |
| GET | /auth/me | Authenticated |
| GET | / | Authenticated dashboard |
| GET | /sources | Authenticated; health and status counts are admin-only |
| GET | /sources/{slug}/health | Administrator |
| GET | /articles | Authenticated; source, status, q (headline search), limit, offset |
| GET | /articles/{article_id} | Authenticated; include_body=true is administrator-only |
| GET | /stats/summary | Administrator; stored article and source counts, failed stage events |
| GET | /scheduler/status | Administrator; embedded jobs, run state and discovery history |
| GET | /failures | Administrator |
| POST | /articles/{article_id}/retry | Administrator |
| GET | /openapi.json | Administrator |
| GET | /docs, /redoc | Administrator, when enabled |

POST requests must include the configured Origin header (browser requests
provide it automatically). Invalid sessions return 401; unauthorized roles or
origins return 403. See the [authentication guide](docs/authentication.md)
for account provisioning, cookie handling and additional details.

Article list and detail responses include `excerpt` (up to 200 characters,
including any ellipsis; null if no text exists) and `lead_image_url` (nullable,
untrusted stored metadata). The frontend must not load arbitrary publisher images;
the frontend maps only allowlisted synthetic-publisher image URLs to bundled same-origin illustrations. Existing rows without image metadata display a fallback. `q` searches headlines with a
case-insensitive literal substring, combined with existing filters and pagination.
Article failure reasons are only returned to administrators.

`/stats/summary` returns `generated_at` (UTC), `articles_total`,
`articles_by_status`, `articles_extracted_today` (currently extracted rows
retrieved since UTC midnight), `sources_total`, `sources_active` (stored source
rows), and `failed_stage_events` (all-time failed pipeline stage events, not
unique failed articles). Empty databases return zero counts and an empty status map.

`/scheduler/status` returns `generated_at` (UTC), `enabled`, `state`
(`running`, `paused`, `disabled` or `unavailable`), `jobs` and
`discovery_history`. Each registered job reports its source, endpoint, UTC cron
schedule, actual APScheduler `next_run_at` (including configured jitter),
`running`, most recent actual `last_started_at` and `last_finished_at`,
`last_result`, `last_stats`, `last_error_class`, and the most recent runner
busy skip when recorded. A running job can still show the previous finished
result. A result can be `completed`, `completed_with_errors` or `failed`;
it is null before any scheduled run finishes. The endpoint never starts a job.

The SQLite discovery timestamps are persisted for manual and scheduled collections,
but the full scheduled run lifecycle and statistics are held in memory and reset
on process restart. They do not represent manual or standalone scheduler runs.
Disabled or unavailable embedded schedulers have no active job list, and paused
schedulers do not report an upcoming execution time. Server-Sent Events are not
enabled; polling remains the transport for dashboard updates.

## Database migrations

Alembic records the applied revision in the alembic_version table:

- 0001_initial_news: five news ingestion tables.
- 0002_authentication: users and authentication sessions.

Normal runtime commands check the required revision; they do not create
or migrate tables on startup. The migrate command is repeatable. For an
unversioned existing database, explicit adoption checks the original schema
and foreign-key consistency before recording a revision; unknown or partial
schemas are rejected.

Follow the [database guide](docs/database.md) for backup, adoption, schema
updates and rollback. Downgrading the initial revisions can delete tables
and data; use disposable databases for downgrade tests.

## Start the online portfolio preview (Windows)

Use this mode to demonstrate the synthetic dashboard through a public HTTPS
login page protected by individual user accounts. Stop the local demo first;
both use ports 8000 and 8765 but have separate databases.

1. Install and sign in to Tailscale. Enable the required MagicDNS, HTTPS and
   Funnel settings using the [Windows preview guide](docs/private-preview.md).
2. From the repository root, create the preview environment file:

   ```powershell
   if (-not (Test-Path .env.preview)) { Copy-Item .env.preview.example .env.preview }
   Test-Path .env.preview
   (tailscale status --json | ConvertFrom-Json).Self.DNSName.TrimEnd('.')
   notepad .env.preview
   ```

   Set NEWS_AUTH_ORIGIN to the exact HTTPS Funnel origin (no trailing slash)
   and NEWS_CONTACT_URL to a real contact URL. Keep production mode, secure
   cookies, the explicit trusted loopback proxy and the embedded scheduler
   enabled. Do not replace the isolated preview database with real news data.
3. With the API stopped, initialize the preview database and create accounts:

   ```powershell
   uv run --no-sync --env-file .env.preview python -m news_scraper.cli migrate
   uv run --no-sync --env-file .env.preview python -m news_scraper.cli create-user --username admin --role admin
   uv run --no-sync --env-file .env.preview python -m news_scraper.cli create-user --username reviewer1 --role viewer
   ```

   Create accounts only once and share viewer credentials privately.
4. Start the publisher in terminal 1:

   ```powershell
   uv run --no-sync python scripts/demo_publisher.py
   ```

   In terminal 2, preload the three feeds as instructed in the
   [preview guide](docs/private-preview.md#3-preload-articles). That guide
   temporarily disables the embedded scheduler for offline collection
   without weakening the production configuration. Check the quality report
   before serving:

   ```powershell
   uv run --no-sync --env-file .env.preview python -m news_scraper.cli health-report --days 1
   ```
5. Start the API in terminal 2 and check it before exposing it:

   ```powershell
   uv run --no-sync --env-file .env.preview python -m news_scraper.cli serve --host 127.0.0.1 --port 8000
   ```

6. In terminal 3:

   ```powershell
   curl.exe -i http://127.0.0.1:8000/healthz
   tailscale serve status
   tailscale funnel status
   ```

   Confirm the correct preview API is on port 8000, health returns 200 and
   no existing Funnel or Serve route will be replaced. Only then run:

   ```powershell
   tailscale funnel --https=443 http://127.0.0.1:8000
   ```

   Compare the HTTPS URL printed by Funnel to NEWS_AUTH_ORIGIN. Follow the external-browser
   validation checks in the preview guide before sharing that link; do not
   disable security controls if validation fails.

For subsequent preview sessions, reuse the existing database and accounts:
start the publisher, preview API and foreground Funnel in that order.
To shut down, stop Funnel first with Ctrl+C and verify its route is gone,
then stop the API and finally the publisher. The preview is available only
while your PC is awake and all three processes are running.

See [the complete preview guide](docs/private-preview.md) for account revocation,
proxy troubleshooting, secure shutdown and external verification.

## Production deployment

The supported deployment target is one Docker host with one non-root Python
application container (API and embedded scheduler) and a Caddy reverse proxy.
Caddy publishes ports 80 and 443 and manages HTTPS certificates; the app
port is not published. SQLite and certificate data use persistent named
volumes.

The default real-publisher configuration is disabled; production requires at
least one explicitly enabled, approved source. The loopback demo publisher and
its development environment file must not be exposed directly or assumed to
work inside Docker. For an authenticated synthetic preview from a Windows PC,
follow the separate [portfolio preview guide](docs/private-preview.md). It uses
Tailscale Funnel and .env.preview.example with an isolated data/preview.db.
The HTTPS login page is publicly reachable, but dashboard access requires an
account. The preview must be verified through the tunnel before sharing.

On a configured deployment host, copy .env.production.example to
.env.production and replace the domain and crawler-contact placeholders.
Point the domain to the host, allow ports 80 and 443, configure an explicitly
approved source and follow the [deployment guide](docs/deployment.md). The first
startup on a configured host is:

```bash
docker compose --env-file .env.production config --quiet
docker compose --env-file .env.production build
docker compose --env-file .env.production run --rm --no-deps app python -m news_scraper.cli migrate
docker compose --env-file .env.production up -d
docker compose --env-file .env.production exec app python -m news_scraper.cli create-user --username admin --role admin
```

Visit the configured HTTPS domain, and create accounts only once. To stop
the services:

```bash
docker compose --env-file .env.production stop
```

Upgrade existing databases only while services are stopped and after taking a backup.

The [database guide](docs/database.md) describes the migration step for fresh
and existing deployments. Login throttling is process-local; do not scale
to multiple workers or replicas without revisiting database, scheduler and
rate-limiting design.

## Startup troubleshooting

| Symptom | Check |
|---|---|
| uv is not recognized | Install uv and reopen PowerShell; run commands from the repository root. |
| Environment file not found | Copy the corresponding .env.*.example template to .env.demo or .env.preview; check with Test-Path. Never commit the populated file. |
| Database is not initialized or migration is required | Stop writers, back up existing data and run migrate with the same environment file. Check db-status. |
| Empty dashboard | Keep the publisher running, confirm the three feeds, preload while the API is stopped and check health-report. |
| No automatic collection | Ensure NEWS_EMBEDDED_SCHEDULER=true for serving, restart the API and inspect System health as admin. |
| Origin or HTTPS error | Local demo must use http://127.0.0.1:8000; preview must use the exact Funnel HTTPS origin. Never turn off production HTTPS or cookie security. |
| Port already in use | Check which process owns port 8000 or 8765. Stop your existing API or publisher gracefully; do not terminate unrelated processes. |
| Cannot log in | Check the selected environment/database and use the account created for it. If needed, reset the password with the CLI. |

On Windows, inspect listening ports using:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8000,8765 -ErrorAction SilentlyContinue
```

## Testing and linting

```bash
uv sync --locked --extra dev
uv run --no-sync pytest -q
uv run --no-sync ruff check .
node --test tests/test_live_updates.mjs
uv build --no-sources
```

The JavaScript tests use Node.js 22+ (development/CI only; no frontend runtime build is needed).
The Python tests use synthetic publishers, temporary SQLite databases and FastAPI's
test client. GitHub Actions runs lint, tests, package build, container build,
Compose and Caddy validation, migration and runtime smoke checks. CI does not
automatically deploy a live server.

## Project structure

```text
news-scraper/
├── README.md
├── config/
│   ├── sources.yaml
│   └── sources.demo.yaml
├── docs/
│   ├── authentication.md
│   ├── database.md
│   ├── deployment.md
│   ├── private-preview.md
│   └── quality.md
├── src/news_scraper/
│   ├── api.py
│   ├── auth.py
│   ├── cli.py
│   ├── dashboard.py
│   ├── db/
│   │   ├── migrations/
│   │   ├── migration.py
│   │   ├── models.py
│   │   ├── queries.py
│   │   └── session.py
│   ├── discovery/
│   ├── extraction/
│   ├── fetching/
│   ├── pipeline/
│   ├── logging_config.py
│   ├── scheduler.py
│   ├── settings.py
│   └── web/
│       ├── index.html
│       ├── login.html
│       └── assets/
├── scripts/demo_publisher.py
├── tests/
├── .github/workflows/ci.yml
├── .env.example
├── .env.demo.example
├── .env.production.example
├── .env.preview.example
├── alembic.ini
├── Dockerfile
├── compose.yaml
├── Caddyfile
├── pyproject.toml
└── uv.lock
```

## Operational limitations and development

- Collection depends on publisher availability, access policies and page
  structure. Only RSS/Atom and sitemap discovery are implemented; API/category
  discovery and browser-rendered JavaScript extraction are not supported.
- SOCKS proxy support is not installed by default. Configure the crawler's
  network and proxy environment appropriately.
- SQLite, the scheduler and process-local login quotas are intended for a
  single-worker, single-replica deployment.
- Stored article content and raw HTML can grow over time. Review publication
  permissions and establish a retention and backup policy before production use.
- Health checks measure database connectivity and embedded scheduler availability,
  not the availability of every publisher.

For changes, keep schema revisions immutable once deployed, add tests for new
behavior, and run the checks above before opening a pull request. Do not commit
local environment files, databases, passwords or session tokens. No license file
is currently included in the repository.
