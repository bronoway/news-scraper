# Authentication

The dashboard and inspection API require a valid session. Administrators can retry
articles, request stored full article text, and access source health, statistics,
operational failures and API documentation. Viewers can read basic source metadata
and article excerpts. User accounts are managed by someone with server access,
not through a public registration endpoint.

## Local setup

Install dependencies and initialize the database:

```bash
uv sync --locked --extra dev
uv run --no-sync python -m news_scraper.cli init-db
```

Copy `.env.example` to `.env` (the latter is ignored by Git), then run:

```bash
uv run --no-sync --env-file .env python -m news_scraper.cli create-user --username admin --role admin
uv run --no-sync --env-file .env python -m news_scraper.cli serve
```

Choose a unique password of 15–128 characters at the hidden prompt. Usernames
are case-insensitive and must contain 3–64 letters, digits, dots, underscores
or hyphens, starting with a letter or digit. Open http://127.0.0.1:8000/login.
Use the exact configured origin (do not substitute localhost unless configured).

To create a viewer, use `create-user --username reader --role viewer`.
To recover an account, use `reset-password --username admin` with the same
CLI invocation. Password reset revokes all existing sessions for that user.
There is no default account or password.

## Environment

| Variable | Default | Description |
|---|---|---|
| NEWS_AUTH_ORIGIN | unset (required to serve) | Exact public origin, e.g. https://news.example.org, without a trailing slash |
| NEWS_AUTH_COOKIE_SECURE | true | Require HTTPS cookies. Set false only for loopback HTTP development |
| NEWS_AUTH_SESSION_TTL_SECONDS | 3600 | Absolute session lifetime in seconds, between 60 and 86400 |

The application reads process environment variables; `uv run --env-file .env`
loads the local environment file. No signing key is needed: session tokens are
random and only their SHA-256 digests are stored. Password hashes use Argon2id.

## API access

POST /auth/login with JSON containing username and password to receive an
HttpOnly session cookie. Keep that cookie in your client's cookie jar. GET
/auth/me returns the current account. POST /auth/logout revokes the session.
All POST requests require an Origin header matching NEWS_AUTH_ORIGIN, including
manual API clients. Invalid sessions return 401; unauthorized roles or origins
return 403. Login errors do not reveal whether a username exists.

Sessions expire after the configured lifetime and do not refresh automatically.
Log in again when needed. Successful login replaces the previous session cookie;
expired sessions are removed on successful login. The API does not enable
cross-origin requests.

## Deployment limitations

Do not expose the development HTTP configuration externally. Production requires
HTTPS termination, secure cookies and a trusted HTTPS origin. Login quotas are
in memory per API process: 20 attempts per IP and 5 per account within a five-minute
window; counters reset on process restart. Use one API worker until shared rate
limiting and trusted proxy configuration are in place. Never trust caller-supplied
forwarding headers. Stored publisher text is private; review publisher permissions
and retention before external use.

The users and auth_sessions tables are created by Alembic revision
0002_authentication. Apply database migrations before provisioning accounts or
starting the application; see [database migrations](database.md) for adopting
existing databases without losing data.

For the single-server production configuration, see [deployment configuration](deployment.md).
Compose sets secure cookies and the trusted origin, runs one API worker with
the embedded scheduler, and disables interactive Swagger/ReDoc by default.
The administrator OpenAPI JSON remains available. Login quotas still reset
when the application process restarts; do not scale replicas without
shared throttling and a revised database and scheduling strategy.
