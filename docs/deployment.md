# Production deployment

The supported deployment target is a single Docker host. Compose runs one
non-root Python application container, including the API and embedded scheduler,
and a Caddy reverse proxy. Only Caddy publishes ports 80 and 443. The application
requires an HTTPS origin and secure session cookies in production.

For an on-demand synthetic portfolio demonstration without a purchased domain,
see the separate [Windows preview guide](private-preview.md). It uses a local
API and publisher behind Tailscale Funnel, not the Compose deployment.

## Before deployment

- Install Docker Engine and the Docker Compose plugin.
- Point a domain's DNS records to the host and allow incoming TCP 80 and 443.
- Keep the configuration single-worker and single-replica. SQLite and the
  in-memory login limiter are not designed for multiple application replicas.
- Review publisher access and retention policies, set a real crawler contact,
  and follow the [database migration guide](database.md) before using existing production data.
- Make a database backup before deploying changes. Do not remove the named
  data volume unless you intentionally want to delete the database.

Copy `.env.production.example` to `.env.production` (ignored by Git). Set
`NEWS_PUBLIC_HOST` to the domain without a scheme and `NEWS_CONTACT_URL` to a
real contact URL. Compose derives the HTTPS origin from that domain.

## Commands

The following commands are for use on the deployment host after configuration
and database preparation:

```bash
docker compose --env-file .env.production config --quiet
docker compose --env-file .env.production build
docker compose --env-file .env.production run --rm --no-deps app python -m news_scraper.cli migrate
docker compose --env-file .env.production up -d
docker compose --env-file .env.production ps
docker compose --env-file .env.production exec app python -m news_scraper.cli create-user --username admin --role admin
docker compose --env-file .env.production logs -f app
```

For an existing or upgrading database, stop the running services, back up the
database, and follow [database migrations](database.md) before starting the new
image. An unversioned database must be explicitly adopted before migrate.

Visit the configured HTTPS domain. Caddy manages certificates and redirects
HTTP to HTTPS. The application rejects insecure production requests except
for the minimal health probe on its private interface. Login sessions are
revocable and expire according to the authentication configuration.

The persistent volume `news_data` stores SQLite including its WAL and related
files. Caddy stores TLS data in `caddy_data` and configuration in
`caddy_config`. The source configuration is mounted read-only. Restart the
application after editing the source configuration; embedded jobs and retries
share the startup configuration and per-source locks.

Stop gracefully:

```bash
docker compose --env-file .env.production stop
```

The application stops scheduling and waits for active jobs, then closes HTTP
clients and disposes of its database engine. Compose allows up to 15 minutes
before a forced stop; increase `stop_grace_period` for long crawl delays or
large collection limits. Do not run standalone scraping commands against the
same database while the embedded scheduler is active. For an offline manual
run, stop the application first and explicitly disable the embedded scheduler
in the one-off command's environment.

## Configuration

| Variable | Default or deployment value | Purpose |
|---|---|---|
| NEWS_ENVIRONMENT | development; Compose sets production | Select deployment safety checks |
| NEWS_PUBLIC_HOST | required by Compose | Public domain |
| NEWS_AUTH_ORIGIN | required to serve; Compose derives HTTPS origin | CSRF origin and trusted host |
| NEWS_AUTH_COOKIE_SECURE | true | HTTPS cookies; only explicit loopback development may use false |
| NEWS_AUTH_SESSION_TTL_SECONDS | 3600 | Session expiry, seconds |
| NEWS_DATABASE_URL | sqlite:///data/news.db; Compose uses sqlite:////app/data/news.db | Data location |
| NEWS_SOURCES_FILE | config/sources.yaml; Compose uses /app/config/sources.yaml | Source configuration |
| NEWS_CONTACT_URL | placeholder; replace in production | Crawler contact |
| NEWS_EMBEDDED_SCHEDULER | false; Compose sets true | Shared in-process scheduler |
| NEWS_TRUSTED_PROXY_IPS | empty; Compose sets 172.29.247.2 | Comma-separated literal trusted IPs, never a wildcard |
| NEWS_ENABLE_API_DOCS | true in development, false in production | Enable interactive documentation for administrators |
| NEWS_LOG_LEVEL | INFO | JSON logging level |
| NEWS_USER_AGENT_NAME | NewsScraperMVP | Crawler user agent |
| NEWS_CONNECT_TIMEOUT | 10 | HTTP connection timeout, seconds |
| NEWS_READ_TIMEOUT | 30 | HTTP read timeout, seconds |
| NEWS_MAX_RETRIES | 2 | Extra attempts per transient failure |
| NEWS_BACKOFF_BASE_SECONDS | 2 | Retry backoff base |
| NEWS_MAX_RETRY_AFTER_SECONDS | 60 | Maximum accepted Retry-After |
| NEWS_SCHEDULER_RUN_LIMIT | 25 | New articles per job |
| NEWS_SCHEDULER_JITTER_SECONDS | 60 | Schedule offset |

The Compose bridge uses 172.29.247.0/24 with the proxy at 172.29.247.2 and
application at 172.29.247.3. If this conflicts with an existing network, adjust
the subnet, both container addresses, and the trusted proxy IP together.
The proxy ignores unsanitized inbound forwarding headers; do not publish the
application port or trust broad proxy networks. A new CDN or additional proxy
requires an explicit trusted-proxy review.

Interactive Swagger and ReDoc are disabled by default in production because
they load third-party assets. The authenticated administrator OpenAPI JSON
remains available. Keep interactive docs disabled unless those external assets
are acceptable. Same-origin requests do not require CORS.

## Health and CI

GET /healthz reports only ok (HTTP 200) or unhealthy (HTTP 503). It verifies
database connectivity and the expected embedded scheduler. It does not check
every publisher's availability; use the authenticated source-health endpoints
for collection health.

The application writes JSON operational logs to stdout; Uvicorn's conventional
access log is replaced with method, route template, status and duration logs.
Avoid logging credentials and sensitive request bodies.

GitHub Actions installs locked dependencies, lints, tests and builds the Python
package. A separate job validates Compose, builds the container, validates the
Caddy configuration and smoke-tests the application's health endpoint and
non-root user. CI does not deploy a server or validate public DNS/certificates.
