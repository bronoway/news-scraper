# Portfolio preview (Windows)

This is an on-demand, authenticated preview using Tailscale Funnel and a
separate synthetic database. No paid hosting or purchased domain is required
for eligible non-commercial personal use. Funnel exposes a public HTTPS
endpoint; it is not a private network access control. Anyone can reach the
login page. Only provisioned users can read the dashboard and its APIs.

The API and embedded scheduler run in one process on the owner's Windows
computer. The synthetic publisher remains on loopback port 8765 and the API
on loopback port 8000. Funnel terminates HTTPS and proxies to the API only.
Do not forward either port at the router, expose the publisher, use a
wildcard trusted proxy, or run more than one API worker.

## 1. Prerequisites and configuration

- Follow the README installation steps with Git, Python and uv. Run the
  commands below from the repository root in PowerShell.
- Install [Tailscale for Windows](https://tailscale.com/docs/install/windows)
  and sign in. Use the personal plan only for eligible non-commercial use;
  see [pricing](https://tailscale.com/pricing).
- Enable MagicDNS, HTTPS certificates and Funnel for your device as described
  in the [Funnel requirements](https://tailscale.com/docs/features/tailscale-funnel).
  The CLI may prompt for approval on the first use. HTTPS certificate names
  are public; choose a device name you are comfortable sharing.
- Stop any existing API, scheduler or demo publisher before starting this
  preview. Check that ports 8000 and 8765 are free. Check existing Serve/Funnel
  configurations before using HTTPS port 443; do not replace another service.

```powershell
uv sync --locked --extra dev
tailscale status
tailscale serve status
tailscale funnel status
Get-NetTCPConnection -State Listen -LocalPort 8000,8765 -ErrorAction SilentlyContinue
(Get-ChildItem Env:NEWS_*).Name
if (-not (Test-Path .env.preview)) { Copy-Item .env.preview.example .env.preview }
notepad .env.preview
```

Resolve any existing NEWS_* overrides in each terminal before continuing:
uv's env-file values may be overridden by process environment variables.
The synthetic publisher needs a direct loopback connection. If the terminal
uses HTTP/HTTPS/ALL_PROXY environment settings, ensure the local publisher
is excluded from proxying. If HTTPX reports missing SOCKS support, use a
clean terminal without the SOCKS proxy for this local-only preview; do not
install extra dependencies just to reach loopback.
Do not overwrite an existing preview configuration blindly. Never commit
the populated file, databases, passwords or session tokens.

Find the device's full DNS name in the Tailscale Machines page or via:

```powershell
(tailscale status --json | ConvertFrom-Json).Self.DNSName.TrimEnd('.')
```

In .env.preview, replace the AUTH_ORIGIN placeholder with the exact HTTPS
origin (for example, https://your-device.your-tailnet.ts.net), without a
trailing slash or path. Replace NEWS_CONTACT_URL with your real contact URL
even though this preview uses synthetic news only. Leave the remaining
template values unchanged.

| Setting | Preview value |
|---|---|
| NEWS_DATABASE_URL | sqlite:///data/preview.db |
| NEWS_SOURCES_FILE | config/sources.demo.yaml |
| NEWS_AUTH_ORIGIN | Exact HTTPS Funnel origin, supplied by owner |
| NEWS_CONTACT_URL | Real crawler contact URL, supplied by owner |
| NEWS_ENVIRONMENT | production |
| NEWS_AUTH_COOKIE_SECURE | true |
| NEWS_AUTH_SESSION_TTL_SECONDS | 3600 |
| NEWS_EMBEDDED_SCHEDULER | true |
| NEWS_TRUSTED_PROXY_IPS | 127.0.0.1 |
| NEWS_ENABLE_API_DOCS | false |
| NEWS_LOG_LEVEL | INFO |

The preview database is separate from both data/demo.db and data/news.db.
Do not repoint it to a database containing real publisher content. Keep
config/sources.demo.yaml restricted to the three synthetic feeds. If preview.db
already exists, stop all writers, back it up and verify its sources and
accounts before reuse.

## 2. Prepare the database and accounts

In a PowerShell terminal, with the API stopped:

```powershell
uv run --no-sync --env-file .env.preview python -m news_scraper.cli migrate
uv run --no-sync --env-file .env.preview python -m news_scraper.cli db-status
uv run --no-sync --env-file .env.preview python -m news_scraper.cli create-user --username admin --role admin
uv run --no-sync --env-file .env.preview python -m news_scraper.cli create-user --username reviewer1 --role viewer
```

Create accounts once per database; choose different usernames for additional
testers. Use unique strong passwords (15–128 characters), entered at the
hidden prompts. Keep the administrator account to yourself. Share individual
viewer credentials privately, not in your portfolio or GitHub.

## 3. Preload articles

In terminal 1, start the publisher and leave it running:

```powershell
uv run --no-sync python scripts/demo_publisher.py
```

In terminal 2, preload up to five articles per synthetic feed (15 total) while the API is stopped.
Temporarily override the scheduler setting only for this offline command;
do not change the preview file to development mode.

```powershell
$env:NEWS_EMBEDDED_SCHEDULER = 'false'
try {
    foreach ($source in @('demo-wire', 'tech-bulletin', 'green-journal')) {
        uv run --no-sync --env-file .env.preview python -m news_scraper.cli run-once --source $source --limit 5
        if ($LASTEXITCODE -ne 0) { throw "Preview collection failed: $source" }
    }
} finally {
    Remove-Item Env:NEWS_EMBEDDED_SCHEDULER
}
uv run --no-sync --env-file .env.preview python -m news_scraper.cli health-report --days 1
```

Check that the report shows extracted synthetic articles from all three sources before serving.
If collection fails, inspect the publisher and collection logs; do not
lower validation thresholds or use real news as a substitute. Do not run
manual collection or a standalone scheduler against the preview database
while the API is running.

To generate a daily report without launching another scraper, see the
[quality guide](quality.md).

## 4. Start the preview

In terminal 2:

```powershell
uv run --no-sync --env-file .env.preview python -m news_scraper.cli serve --host 127.0.0.1 --port 8000
```

In terminal 3, verify the API and then start the foreground Funnel:

```powershell
curl.exe -i http://127.0.0.1:8000/healthz
tailscale funnel --https=443 http://127.0.0.1:8000
```

The local health response should be 200 with {"status":"ok"}. Ordinary
HTTP requests to the production API are rejected; that is intentional.
Only proceed if the service on port 8000 is the preview API. Funnel prints
the public HTTPS address. Compare it to NEWS_AUTH_ORIGIN; if different,
stop Funnel and the API, correct the origin and restart both. Do not use
the background flag; the foreground process is easier to shut down.

The loopback trust setting assumes Tailscale connects from 127.0.0.1 and
sets the HTTPS forwarding header itself. No other local service should
proxy into this port. The repository tests simulate this arrangement; the
installed Funnel version and connection still need live verification.

## 5. Verify from outside the tailnet

Before distributing the URL, use a private browser window on another
device (for example a phone using mobile data without Tailscale). Set the
following PowerShell variable to the actual origin and use curl from an
external network where available:

```powershell
$origin = 'https://YOUR-ACTUAL-FUNNEL-HOST.ts.net'
curl.exe -i "$origin/healthz"
curl.exe -i "$origin/login"
curl.exe -i "$origin/articles"
curl.exe -i -H 'X-Forwarded-Proto: http' "$origin/login"
```

Expect 200 for health and login, 401 for unauthenticated articles, and 200
for login even with a forged forwarding header (Funnel must supply the true
HTTPS scheme). Check that HTTPS uses a valid certificate and the login
response includes Strict-Transport-Security. If these checks fail, stop
Funnel and investigate the proxy; never disable production transport
validation or trust arbitrary IP addresses to fix it.

- Sign in with an intentionally incorrect password once; expect a generic
  error. Then sign in as the viewer.
- In browser developer tools, check the login response cookie has Secure,
  HttpOnly, SameSite=Strict and a 3600-second lifetime. Do not copy the token.
- Confirm the viewer can read articles and sources but requests to
  /failures, /scheduler/status, /stats/summary and
  /openapi.json return 403. Confirm article excerpts and local illustrations
  render and the dashboard polls while visible.
- Sign out; confirm /articles returns 401. Sign in separately as the admin
  and verify scheduler and health panels, countdown, and /docs returning 404.
- Leave the publisher and API running through the next scheduled collection;
  verify a new synthetic edition appears after the next successful poll.
  Do not manufacture activity or speed up the collection schedule.
- Open the URL in an unauthenticated browser again after signing out.

A visitor needs no Tailscale software. Provide the HTTPS URL as an external
link in the portfolio, not an iframe (the dashboard intentionally denies
framing). Keep a short screen recording as a fallback; do not record
credentials or session tokens.

## 6. Stop and revoke access

1. Press Ctrl+C in the Funnel terminal. Check `tailscale funnel status`
   and confirm the preview route is gone. If this specific route remains,
   use `tailscale funnel --https=443 http://127.0.0.1:8000 off`.
   Do not reset other Funnel or Serve configurations.
2. Press Ctrl+C in the API terminal and wait for scheduler shutdown.
3. Press Ctrl+C in the synthetic publisher terminal.
4. Confirm the external URL no longer serves the preview.

When a tester no longer needs access, stop the preview and reset only that
user's password to a new random value that is not shared:

```powershell
uv run --no-sync --env-file .env.preview python -m news_scraper.cli reset-password --username reviewer1
```

The command revokes existing sessions and invalidates the old password.
Accounts do not expire automatically; sessions expire after one hour.
The application login limiter is process-local. Public traffic can still
reach the login page, so use this preview only for controlled demonstrations.

The PC must remain awake, connected to the internet and running all three
processes for the preview to work. The hostname generally stays the same
while the device and tailnet DNS names are unchanged; this is not an uptime
guarantee. Full-time production hosting is a separate deployment.

See also the [production deployment guide](deployment.md) and official
[Tailscale Funnel CLI reference](https://tailscale.com/docs/reference/tailscale-cli/funnel).
