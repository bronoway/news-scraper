"""The one-page dashboard, served at GET /. Self-contained: no CDN, no fonts, no build step.

All text from the API is written with textContent (never innerHTML): titles and error messages come from
remote sites, so they are untrusted.
"""

DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>News scraper ledger</title>
<style>
  :root {
    --paper: #f3efe6; --ink: #16130e; --mute: #6b655a; --rule: #16130e;
    --ok: #1f6f43; --bad: #b3261e; --warn: #a15c00; --none: #6b655a;
  }
  @media (prefers-color-scheme: dark) {
    :root { --paper: #14120e; --ink: #ece6d6; --mute: #9a9384; --rule: #ece6d6;
            --ok: #5fc88a; --bad: #ff8a80; --warn: #f0b34a; --none: #9a9384; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--paper); color: var(--ink);
         font: 15px/1.45 ui-monospace, "SF Mono", Menlo, Consolas, monospace; }
  main { max-width: 980px; margin: 0 auto; padding: 28px 16px 64px; }
  h1 { font: 700 clamp(30px, 6vw, 54px)/1 Georgia, "Iowan Old Style", serif; letter-spacing: -0.02em;
       margin: 0 0 6px; }
  .sub { color: var(--mute); margin: 0 0 28px; }
  h2 { font: 700 13px/1 ui-monospace, Menlo, Consolas, monospace; letter-spacing: .14em; text-transform: uppercase;
       border-top: 3px solid var(--rule); padding-top: 10px; margin: 36px 0 14px; }
  .source { border-bottom: 1px solid var(--rule); padding: 16px 0; display: grid; gap: 10px 28px;
            grid-template-columns: 1fr; }
  @media (min-width: 720px) { .source { grid-template-columns: 220px 1fr; } }
  .name { font: 700 22px/1.1 Georgia, serif; }
  .status { display: inline-block; margin-top: 8px; padding: 2px 8px; font-weight: 700; letter-spacing: .08em;
            text-transform: uppercase; color: var(--paper); background: var(--none); }
  .status.ok { background: var(--ok); } .status.degraded { background: var(--bad); }
  .status.stale { background: var(--warn); }
  .reasons { color: var(--bad); margin-top: 6px; }
  .last { color: var(--mute); margin-top: 6px; }
  dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px 20px; margin: 0; }
  dt { color: var(--mute); font-size: 12px; text-transform: uppercase; letter-spacing: .06em; }
  dd { margin: 2px 0 0; font-size: 20px; font-weight: 700; }
  dd small { font-size: 12px; font-weight: 400; color: var(--mute); }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; color: var(--mute); font-weight: 400; border-bottom: 1px solid var(--rule); padding: 4px 8px 4px 0; }
  td { padding: 6px 8px 6px 0; border-bottom: 1px dotted var(--mute); vertical-align: top; white-space: nowrap; }
  td:last-child { white-space: normal; overflow-wrap: anywhere; }
  .err { color: var(--bad); }
  .empty { color: var(--mute); padding: 8px 0; }
  .banner { background: var(--bad); color: var(--paper); padding: 8px 12px; margin-bottom: 16px; display: none; }
  footer { margin-top: 40px; color: var(--mute); font-size: 12px; }
  a { color: inherit; }
</style>
</head>
<body>
<main>
  <h1>Source ledger</h1>
  <p class="sub" id="stamp">loading&hellip;</p>
  <button type="button" id="logout">Sign out</button>
  <div class="banner" id="banner"></div>
  <h2 id="sources-heading">Sources</h2>
  <div id="sources"></div>
  <section id="admin-failures" hidden>
    <h2>Recent failures</h2>
    <div id="failures"></div>
  </section>
  <footer>Private access. Refreshes every 30 s. JSON: <a href="/sources">/sources</a>
    <span id="failures-link" hidden>&middot; <a href="/failures">/failures</a></span>
    &middot; <a id="docs-link" href="/docs" hidden>/docs</a></footer>
</main>
<script>
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text; return e; };

function ago(iso) {
  if (!iso) return 'never';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 90) return Math.round(s) + ' s ago';
  if (s < 5400) return Math.round(s / 60) + ' min ago';
  if (s < 172800) return (s / 3600).toFixed(1) + ' h ago';
  return (s / 86400).toFixed(1) + ' days ago';
}
const utc = iso => iso ? new Date(iso).toISOString().replace('T', ' ').slice(0, 16) + ' UTC' : '';

function stat(label, rate) {
  const wrap = el('div');
  wrap.append(el('dt', null, label));
  const dd = el('dd', null, rate.den ? rate.pct + '%' : 'n/a');
  dd.append(' ', el('small', null, rate.den ? rate.num + ' of ' + rate.den : '0 events'));
  wrap.append(dd);
  return wrap;
}
function plain(label, value, note) {
  const wrap = el('div'); wrap.append(el('dt', null, label));
  const dd = el('dd', null, String(value)); if (note) dd.append(' ', el('small', null, note));
  wrap.append(dd); return wrap;
}

function renderSources(list) {
  const root = document.getElementById('sources'); root.replaceChildren();
  if (!list.length) { root.append(el('div', 'empty', 'No sources yet.')); return; }
  for (const s of list) {
    const h = s.health, row = el('div', 'source'), left = el('div');
    if (!h) {
      left.append(el('div', 'name', s.name), el('div', 'last', s.homepage_url));
      row.append(left); root.append(row); continue;
    }
    left.append(el('div', 'name', s.name), el('span', 'status ' + h.status, h.status.replace('_', ' ')));
    if (h.reasons.length) left.append(el('div', 'reasons', h.reasons.join('; ')));
    left.append(el('div', 'last', 'last valid article: ' + ago(h.last_success_at) +
                   (h.last_success_at ? ' (' + utc(h.last_success_at) + ')' : '')));
    const dl = el('dl');
    dl.append(stat('Fetch success', h.fetch_success), stat('Extraction', h.extraction_success),
              stat('Validation pass', h.validation_pass), stat('Duplicates', h.duplicate_rate),
              stat('Discovery', h.discovery_success), plain('New URLs', h.new_urls, 'in ' + h.window_days + ' d'),
              plain('Retries', h.retries));
    row.append(left, dl); root.append(row);
  }
}

function renderFailures(list) {
  const root = document.getElementById('failures'); root.replaceChildren();
  if (!list.length) { root.append(el('div', 'empty', 'No failures recorded.')); return; }
  const t = el('table'), head = el('tr');
  for (const c of ['when', 'source', 'stage', 'error', 'url']) head.append(el('th', null, c));
  t.append(head);
  for (const f of list) {
    const r = el('tr');
    r.append(el('td', null, ago(f.created_at)), el('td', null, f.source), el('td', null, f.stage),
             el('td', 'err', f.error_class || ''), el('td', null, f.url || ''));
    t.append(r);
  }
  root.append(t);
}

async function authenticatedJson(url) {
  const response = await fetch(url);
  if (response.status === 401) { window.location.replace('/login'); throw new Error('Session expired'); }
  if (!response.ok) throw new Error(url + ' ' + response.status);
  return response.json();
}
document.getElementById('logout').addEventListener('click', async () => {
  try {
    const response = await fetch('/auth/logout', {method: 'POST'});
    if (response.ok || response.status === 401) window.location.replace('/login');
    else throw new Error('Sign-out failed');
  } catch (e) {
    const banner = document.getElementById('banner');
    banner.textContent = e.message;
    banner.style.display = 'block';
  }
});
async function refresh() {
  const banner = document.getElementById('banner');
  try {
    const user = await authenticatedJson('/auth/me');
    const admin = user.role === 'admin';
    document.getElementById('docs-link').hidden = !admin;
    document.getElementById('admin-failures').hidden = !admin;
    document.getElementById('failures-link').hidden = !admin;
    document.getElementById('sources-heading').textContent = admin ? 'Sources · last 7 days' : 'Sources';
    const [sources, failures] = await Promise.all([
      authenticatedJson('/sources'),
      admin ? authenticatedJson('/failures?limit=15') : Promise.resolve([])]);
    renderSources(sources); renderFailures(failures);
    banner.style.display = 'none';
    document.getElementById('stamp').textContent = 'refreshed ' + new Date().toLocaleTimeString() + ' (your local time)';
  } catch (e) {
    banner.textContent = 'Could not load data: ' + e.message; banner.style.display = 'block';
  }
}
refresh(); setInterval(refresh, 30000);
</script>
</body>
</html>
"""


LOGIN_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in — Source ledger</title>
<style>
  :root { color-scheme: light dark; --paper: #f3efe6; --ink: #16130e; --mute: #6b655a; }
  @media (prefers-color-scheme: dark) {
    :root { --paper: #14120e; --ink: #ece6d6; --mute: #9a9384; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--paper); color: var(--ink);
         font: 15px/1.45 ui-monospace, Menlo, Consolas, monospace; }
  main { max-width: 440px; margin: 12vh auto; padding: 24px; }
  h1 { font: 700 42px/1 Georgia, serif; margin: 0 0 8px; }
  p { color: var(--mute); }
  form { border-top: 3px solid var(--ink); padding-top: 18px; }
  label { display: block; margin: 12px 0 4px; }
  input, button { width: 100%; padding: 12px; font: inherit; border: 1px solid var(--ink); border-radius: 0; }
  input { background: var(--paper); color: var(--ink); }
  button { margin-top: 18px; background: var(--ink); color: var(--paper); cursor: pointer; }
</style>
</head>
<body>
<main>
  <h1>Source ledger</h1>
  <p>Sign in to access the news scraper.</p>
  <form id="login" method="post">
    <label for="username">Username</label>
    <input id="username" autocomplete="username" required maxlength="64">
    <label for="password">Password</label>
    <input id="password" type="password" autocomplete="current-password" required maxlength="128">
    <button type="submit">Sign in</button>
    <p id="message" role="alert"></p>
    <noscript>JavaScript is required to sign in.</noscript>
  </form>
</main>
<script>
const form = document.getElementById('login');
const message = document.getElementById('message');
form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = form.querySelector('button');
  button.disabled = true;
  message.textContent = '';
  try {
    const response = await fetch('/auth/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: document.getElementById('username').value,
                            password: document.getElementById('password').value})
    });
    if (response.ok) { window.location.replace('/'); return; }
    message.textContent = response.status === 429 ? 'Too many attempts. Try again later.' : 'Sign-in failed.';
  } catch {
    message.textContent = 'Could not connect. Try again.';
  } finally {
    document.getElementById('password').value = '';
    button.disabled = false;
  }
});
</script>
</body>
</html>
"""
