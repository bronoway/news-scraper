# AGENTS.md: News Scraper (portfolio build)

Briefing for any AI agent or human contributor. Read this fully before touching code.
Revision 2 (2026-12-13): verified against the real source, replacing the README-only assumptions of revision 1.

## 1. Vision

News Scraper collects articles from The Guardian (World section) through RSS, extracts and deduplicates them, and stores them in SQLite. It is being turned into a **private portfolio product**: a live-updating, login-protected dashboard that a friend or a hiring manager can open from a link and use right away, with nothing to install and no commands to run. Admins additionally see the health and status area.

Owner: Tharusha Nethman (GitHub: bronoway). Software Engineering undergraduate, strongest in front-end, UI/UX and web design. The owner is designing the UI in Figma and wants to learn while building.

## 2. Verification status

| Item | Result | How |
|---|---|---|
| Tests | **136 passed** | `uv run --no-sync pytest -q` on a clean copy, 2026-12-13 (Python 3.13 in the check environment; CI uses 3.12) |
| Lint | **clean** | `uv run --no-sync ruff check .` |
| Source files read in full | `api.py`, `dashboard.py`, `scheduler.py`, `db/models.py`, `pipeline/health.py`, `settings.py`, `config/sources.yaml` | read |
| Not reviewed yet | `cli.py`, `auth.py`, `pipeline/ingest.py`, `pipeline/retry.py`, `fetching/`, `docs/*.md`, tests | read before changing them |
| Live collection from The Guardian | **not verified** | the review environment cannot reach the Guardian; the owner must run `run-once` locally |

Source config confirmed: `guardian-world`, RSS `https://www.theguardian.com/world/rss`, cron `0 * * * *` (UTC), 5 s minimum delay, concurrency 1, robots.txt respected, min body 300 chars.

## 3. Run locally (Windows PowerShell shown)

```powershell
cd news-scraper
uv sync --locked --extra dev
Copy-Item .env.example .env        # then set NEWS_CONTACT_URL to a real URL (see Hygiene)
uv run --no-sync --env-file .env python -m news_scraper.cli migrate
uv run --no-sync --env-file .env python -m news_scraper.cli create-user --username admin --role admin
uv run --no-sync --env-file .env python -m news_scraper.cli run-once --source guardian-world --limit 5
uv run --no-sync --env-file .env python -m news_scraper.cli serve
# open http://127.0.0.1:8000/login   (use 127.0.0.1, not localhost)
```

Current local `.env` (non-secret values): `NEWS_AUTH_ORIGIN=http://127.0.0.1:8000`, `NEWS_AUTH_COOKIE_SECURE=false`, `NEWS_ENVIRONMENT=development`, **`NEWS_EMBEDDED_SCHEDULER=false`**, `NEWS_ENABLE_API_DOCS=true`. With the embedded scheduler off, nothing collects automatically while the server runs, so a "live" demo needs it set to `true`.

## 4. How the system works (verified)

**Pipeline:** RSS/sitemap discovery -> rate-limited HTTPX fetch -> Trafilatura extraction -> validation -> dedup (URL, canonical URL, content hash) -> SQLite. APScheduler (UTC cron, jitter 60 s, `max_instances=1`, coalesce, 300 s misfire grace) runs one job per endpoint. One `SourceRunner` per source holds a lock, so a run never overlaps another run or a manual retry of the same source. API app version is `0.3.0`.

**Stack:** FastAPI + Uvicorn, SQLModel/SQLAlchemy, Alembic, APScheduler 3, Pydantic, pwdlib (Argon2id), pytest, Ruff, `uv`.

### 4.1 API (all JSON unless noted; "any user" = admin or viewer)

| Endpoint | Access | Notes |
|---|---|---|
| `GET /healthz` | public | `{"status":"ok"}` or 503. Checks DB, and the scheduler only when embedded. No detail. |
| `GET /login`, `POST /auth/login` | public | login is rate-limited (process-local). POST needs the `Origin` header to equal `NEWS_AUTH_ORIGIN`. |
| `POST /auth/logout`, `GET /auth/me` | any user | `/auth/me` -> `{username, role}` |
| `GET /` | any user (HTML) | the dashboard; redirects to `/login` if not signed in |
| `GET /sources?days=1..90` | **any user** | per source: `slug, name, homepage_url, is_active, articles_by_status{}, health{}` |
| `GET /sources/{slug}/health?days=` | **any user** | same `health` object |
| `GET /articles?source=&status=&limit<=200&offset=` | any user | newest first **by id**. Only `source` and `status` filters. Returns `{total, limit, offset, items[]}` |
| `GET /articles/{id}?include_body=` | **any user, including body** | `include_body=true` returns the full `body_text` to **viewers too** |
| `GET /failures?source=&limit<=200` | **any user** | failed pipeline stage events, newest first |
| `POST /articles/{id}/retry` | admin | 404 unknown, 409 not retryable or source not in config. Response shape not reviewed. |
| `/docs`, `/redoc`, `/openapi.json` | admin | `/docs` only when `NEWS_ENABLE_API_DOCS` is true (default true in development) |

### 4.2 Data available for the UI (field inventory)

- **Source health** (`health`): `status` in `ok | degraded | stale | no_data`; `reasons[]` (strings); `window_days`; rates `discovery_success, fetch_success, extraction_success, validation_pass, duplicate_rate`, each `{num, den, pct}` where **`pct` is null when `den` is 0**; `new_urls`, `retries`, `last_success_at`, `hours_since_success`, `consecutive_discovery_failures`. Thresholds in `pipeline/health.py`: degraded after 3 consecutive failures, stale after 48 h (assumes hourly collection).
- **`articles_by_status`** (all-time counts per source): `extracted | needs_review | extraction_failed | duplicate | failed`.
- **Article list item:** `id, source, title, status, failure_reason, needs_review, published_at, discovered_at, retrieved_at, body_char_count, source_url, canonical_url`. No author, image or excerpt.
- **Article detail adds:** `authors[], language, lead_image_url, content_hash, extraction_confidence (float), extraction_method, published_at_missing, canonical_missing, discovered_via`; `body_text` only with `include_body=true`.
- **Failure item:** `id, source, run_id, stage, url, article_id (nullable), error_class, error_message, duration_ms, created_at`. Rows with `article_id = null` (for example discovery failures) **cannot be retried**.
- **Timestamps** come back as UTC-aware ISO strings (`...+00:00`), so `new Date(iso)` in the browser is safe. Show UTC or the viewer's local time, and say which.
- Text from the API (titles, error messages, URLs) comes from remote sites: untrusted. Render with `textContent`, never `innerHTML`.

### 4.3 The current frontend ("Source ledger")

- One page, `DASHBOARD_HTML` (and `LOGIN_HTML`) as Python strings in `dashboard.py`. Vanilla JS, no build step, no CDN, no fonts.
- Polls `/sources` and `/failures?limit=15` **every 30 s**; shows a banner on error, redirects to `/login` on 401, has Sign out, and a hidden `/docs` link revealed for admins.
- **It does not have:** an article feed, article detail, retry button, counters, next-run info, or a visible live indicator beyond "refreshed hh:mm".
- Its status styling covers `ok`, `degraded`, `stale` only. `no_data` falls back to the default grey, so the design needs all four states.
- `GET /` patches the HTML with a fragile string replace (`'href="/docs" hidden>/docs</a>'`) when API docs are off. Changing that markup silently breaks it.

### 4.4 Security headers and CSP (this decides how the new frontend must be built)

Set in the `security_headers` middleware in `api.py`:

- `default-src 'none'`; `script-src` and `style-src` allow `'self'` plus **SHA-256 hashes of inline `<script>` / `<style>` blocks**, computed by a regex that only matches tags **without attributes** (`<script>`, `<style>`). A `<script type="module">` or `<style media=...>` block will be blocked.
- `font-src 'self' data:`: **no Google Fonts or CDN fonts.** Self-host or embed fonts.
- `img-src 'self' data: https://fastapi.tiangolo.com`: **Guardian `lead_image_url` images are blocked.** Showing them needs a deliberate CSP change (and a terms decision, since it hotlinks publisher images).
- `connect-src 'self'`: same-origin fetch and SSE are fine.
- `frame-ancestors 'none'` + `X-Frame-Options: DENY`: **the dashboard cannot be embedded in an iframe** on the portfolio site. Link out to it.
- `Cache-Control: no-store` on everything. No static-file route exists today.
- Cookies: HttpOnly, `SameSite=Strict`, session TTL default 3600 s (60 to 86400).

Serving separate CSS/JS/font files needs a new static route **and** a CSP update (new code, new tests), or keep a single-file inline page so the hash scheme keeps working.

## 5. Hard constraints (do not violate)

1. **Single worker, single process.** SQLite, the scheduler and login throttling are process-local. No extra workers, replicas or second writers.
2. **Never run `run-once` or `start-scheduler` against the same DB while `NEWS_EMBEDDED_SCHEDULER=true`.**
3. **Be polite to the publisher.** Keep the 5 s delay, concurrency 1, robots.txt handling and a real `NEWS_CONTACT_URL`. Do not raise limits to make the demo look busier.
4. **Do not expose full article text beyond the owner.** Viewers may see title, metadata, source link and a short excerpt. Publisher terms are not reviewed yet.
5. **Do not edit shipped Alembic revisions** (`0001_initial_news`, `0002_authentication`). Schema changes get a new revision plus tests.
6. **No new dependencies without asking the owner first.**
7. **Small fix = fix only that segment.** Do not rewrite whole files.
8. **No invented numbers.** Every figure in the UI comes from the database or the API, or is labelled "Estimate"/"Assumption" with its formula. Label sample data as sample data. Show units and a timestamp with every metric. Rates with `den = 0` show "n/a", never 0%.
9. **Never commit or share** `.env`, `data/news.db`, passwords or session tokens.
10. **Hiding a UI element is not access control.** Any role restriction must be enforced in the API, because viewers can call the JSON endpoints directly.

## 6. Gap analysis: planned UI vs what exists

| Planned in the UI | Exists today? | Needed |
|---|---|---|
| Health and Status for admins only | No. Viewers can read `/sources` and `/failures` | Decide: gate those endpoints to admin (new code + tests), or accept that viewers see health |
| Article feed | API yes, UI no | Build UI. Filters: `source`, `status` only |
| Filter by date / text search | **No** | New query params (tested), or drop from design |
| Article excerpt | **No** (full body or nothing) | Server-side `excerpt` field; restrict `include_body` to admin |
| Article images | Field yes, **CSP blocks them** | Design without images, or loosen `img-src` deliberately |
| Counters (articles today, totals) | Partial (`articles_by_status`, all-time, per source) | New `GET /stats/summary` |
| Retry button | API yes (admin), UI no | Build; show only on rows with `article_id` |
| "Last run" and "next run" | **No.** `last_success_at` = time of last extracted article. `SourceEndpoint.last_attempt_at` exists in the DB but is not exposed. Next run is in APScheduler (`job.next_run_time`) but not exposed | New endpoint; next-run only works when the embedded scheduler is on |
| Live updates | 30 s polling only | Polling first, SSE optional |
| Self-hosted fonts / static assets | No static route | See 4.4 |
| Embedding in the portfolio site | **Blocked** by frame-ancestors | Link out instead |

## 7. Product plan: live dashboard

### 7.1 Roles
- **Viewer** (friends, recruiters): live overview, article feed, article detail (excerpt only), sources. Read-only.
- **Admin** (owner): everything above plus Health and Status, Failures with retry, scheduler state, API docs.

The main screen must be understandable in about 10 seconds and must work on live data, not a mock.

### 7.2 Screens (for the Figma framework)
1. Login (the API returns a generic "Sign-in failed" and a distinct "Too many attempts" for HTTP 429: design both messages)
2. Live Overview: newest articles, last-updated time, counters, live/connected indicator
3. Article feed (source and status filters, pagination)
4. Article detail (title, authors, published time, status, extraction confidence, canonical link, excerpt)
5. Sources
6. Admin: Health and Status (4 states: ok, degraded, stale, no_data; reasons; 5 rates; new URLs; retries; last success)
7. Admin: Failures (stage, error class, message, URL, time, retry button when `article_id` exists)
8. Empty, loading, offline, error and "no data yet" states for every screen. Required, not optional.

### 7.3 How "live" works
| Approach | Verdict |
|---|---|
| Polling existing endpoints (the current page already does this every 30 s) | **Phase 1** |
| Server-Sent Events (`/events`, one-way) | **Phase 2, only if polling feels laggy.** The `@app.middleware("http")` wrapper streams responses, but SSE through it is **untested**; test before committing |
| WebSockets | Not needed |

Collection runs hourly, so "live" means the UI reflects new data within seconds of it landing, plus a visible pipeline status. Design the quiet hours too (last-run time, next-run countdown, status pulse). Do not fake activity.

## 8. Roadmap

**Phase 0: Hygiene (before anything else)**
- Set a real `NEWS_CONTACT_URL` in `.env` (currently unset, so the crawler sends the placeholder `https://example.com/contact`).
- Run `run-once --source guardian-world --limit 5` twice locally and confirm the second run adds no duplicates (needs the owner's network).
- Decide the viewer-access questions in section 6 (health, failures, body).
- Flatten the duplicated `news-scraper/news-scraper` folder nesting (causes the `VIRTUAL_ENV` warning).

**Phase 1: Live UI on the existing API**
- Rebuild the Figma design inside the CSP rules of 4.4.
- Needs small new backend work first, each with tests: `excerpt` field, restrict `include_body`, optional admin gating, `/stats/summary`.
- States: loading, empty, offline, error.

**Phase 2: Real-time (optional):** `/events` (SSE), next-run and last-run info.

**Phase 3: Share privately (free, no domain)**
- Run on the owner's machine and expose it through a tunnel. Candidates: Cloudflare quick tunnel (random URL each run) or Tailscale Funnel (stable `*.ts.net` URL). **Free-tier terms not verified. Check them.**
- Settings facts from `settings.py`: in `development` mode nothing forces proxy or HTTPS settings. Set `NEWS_AUTH_ORIGIN` to the exact tunnel URL, keep `NEWS_AUTH_COOKIE_SECURE=true` (the browser sees HTTPS), and `NEWS_EMBEDDED_SCHEDULER=true`. `production` mode additionally requires an `https://` origin, secure cookies, the embedded scheduler, an explicit `NEWS_TRUSTED_PROXY_IPS`, and a non-`example.com` contact URL. Neither mode has been tested with a tunnel. Read `docs/deployment.md` first and test login through the tunnel before sharing.
- One account per tester: `create-user --username <name> --role viewer`.
- Online only while the owner's machine and tunnel run. Keep a short screen recording as a fallback on the portfolio.
- Pre-load articles so the first view is not empty.

**Phase 4: Quality:** more approved sources via `config/sources.yaml`, source-quality report, extraction checked against a hand-labelled sample, daily health report.

## 9. Design rules (frontend work)

- No generic "AI-looking" design: no default purple gradients, cookie-cutter card grids or template layouts.
- Distinct visual identity: bold typography, intentional color, considered motion and layout. Inspiration: award-style sites (Awwwards). The owner has experimented with neo-brutalism and liquid glass.
- The visual direction is owned by the Figma file. **Do not invent a style; ask for the Figma link or design tokens first.** (The existing ledger look, cream paper, serif headings, monospace body, is a placeholder, not a direction.)
- Match Figma spacing, type and color; report anything that cannot be built as drawn, especially fonts and images (see 4.4).
- Accessibility basics: contrast, focus states, `prefers-reduced-motion`. The current page already honors `prefers-color-scheme`.

## 10. How to work with the owner

- **Vision check first** for any new feature: a few focused questions, then restate the goal in one or two sentences before building.
- Order when writing code: (1) why and what the output will look like, (2) code, (3) short inline comments, (4) brief walkthrough.
- The owner wants to learn while building. Explain new concepts, compare options briefly, show the industry-standard way, and prompt the owner to add their own ideas instead of generating everything.
- Be honest and push back if an idea will not work. Keep answers concise. Prefer the cheapest approach that works.

## 11. Open questions

1. Figma link and design tokens (colors, fonts, spacing)?
2. Should viewers see health and failures, or admins only? (API change if admin only.)
3. Excerpt length, and are article images wanted (needs a CSP and terms decision)?
4. Must "live" animate new entries, or is status plus refresh within seconds enough?
5. Admin Health: separate route, or a panel in the same screen?
6. Which tunnel option, and should viewer accounts expire?
7. Publisher terms review for The Guardian (not done).
