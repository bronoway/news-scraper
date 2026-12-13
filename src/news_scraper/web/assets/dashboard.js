import {request, query, ApiError} from './api.js';
import {observeArticles, markArticle, slot, updateArticleView, replaceIfChanged, countdownLabel} from './live.mjs';

const view = document.getElementById('view');
const banner = document.getElementById('banner');
const connection = document.getElementById('connection');
const stamp = document.getElementById('stamp');
const announcement = document.getElementById('live-announcement');
const state = {
  user: null, route: null, controller: null, loaded: null, pending: 0, retrying: false,
  context: null, observation: null,
  filters: {q: '', source: '', status: 'extracted', offset: 0, limit: 10}
};
const adminViews = new Set(['health', 'failures']);
const demoSources = new Map([['demo-wire', 'DEMO WIRE'], ['tech-bulletin', 'TECH BULLETIN'], ['green-journal', 'GREEN JOURNAL']]);
const demoImages = new Set(['ferry.svg', 'library.svg', 'garden.svg', 'workshop.svg', 'transport-app.svg']);
const retryable = new Set(['failed', 'extraction_failed', 'needs_review']);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function group(tag, className, ...children) {
  const node = el(tag, className);
  node.append(...children);
  return node;
}
function button(text, onClick, className = 'button secondary') {
  const node = el('button', className, text);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}
function link(text, href, className) {
  const node = el('a', className, text);
  node.href = href;
  return node;
}
function utc(value, seconds = false) {
  if (!value) return '—';
  // SQLite may return naive timestamps; the pipeline stores all times in UTC.
  const input = /(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? value : value + 'Z';
  const date = new Date(input);
  return Number.isNaN(date.getTime()) ? '—' : date.toISOString().replace('T', ' ').slice(0, seconds ? 19 : 16) + ' UTC';
}
function status(value) {
  const color = ['ok', 'extracted', 'running', 'completed'].includes(value) ? '' :
    ['degraded', 'needs_review', 'paused', 'completed_with_errors'].includes(value) ? ' warning' :
    ['stale', 'failed', 'extraction_failed', 'unavailable'].includes(value) ? ' danger' : ' neutral';
  return el('span', 'badge' + color, value ? value.replaceAll('_', ' ') : 'unknown');
}
function pageHeading(title, sub) {
  return group('header', 'page-heading', el('h1', null, title), el('p', null, sub));
}
function notice(text) {
  return group('p', 'notice', el('strong', 'badge', 'SYNTHETIC DEMO'), el('span', null, text));
}
function empty(title, message, action = null) {
  const node = group('div', 'card empty', el('h2', null, title), el('p', 'muted', message));
  if (action) node.append(action);
  return node;
}
function safeLink(value) {
  if (!value) return el('span', 'muted', '—');
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
        ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
      return el('span', 'muted', value);
    }
    const node = link(value, url.href);
    node.target = '_blank';
    node.rel = 'noopener noreferrer';
    return node;
  } catch {
    return el('span', 'muted', value);
  }
}
function details(entries) {
  const node = el('dl');
  for (const [label, value] of entries) node.append(el('dt', null, label),
    group('dd', null, value instanceof Node ? value : el('span', null, value ?? '—')));
  return node;
}
function setConnection(text, kind) {
  if (connection.textContent !== text) connection.textContent = text;
  connection.dataset.state = kind;
}
function showMessage(message, kind = 'error') {
  document.getElementById('banner-message').textContent = message;
  banner.dataset.kind = kind;
  banner.hidden = false;
}
function showError(message) { showMessage(message); }
function articleImage(article) {
  const node = el('div', 'image-wrap');
  const fallback = el('span', null, 'Image unavailable');
  node.append(fallback);
  // Only translate an allowlisted synthetic publisher image to our own packaged asset.
  if (!demoSources.has(article.source) || !article.lead_image_url) return node;
  try {
    const url = new URL(article.lead_image_url);
    const filename = url.pathname.split('/').pop();
    if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || url.port !== '8765' ||
        url.username || url.password || url.search || url.hash ||
        url.pathname !== '/images/demo/' + filename || !demoImages.has(filename)) return node;
    const image = el('img');
    image.alt = 'Synthetic illustration for ' + (article.title || 'synthetic article');
    image.loading = 'lazy';
    image.addEventListener('error', () => node.replaceChildren(fallback), {once: true});
    image.src = '/assets/demo/' + filename;
    node.replaceChildren(image);
  } catch {
    // Invalid or unavailable metadata leaves the fallback visible.
  }
  return node;
}
function articleMeta(article) {
  const source = demoSources.has(article.source) ? demoSources.get(article.source) + ' · SYNTHETIC' : article.source;
  return el('p', 'eyebrow', source + ' · ' + utc(article.published_at));
}
function articleRow(article) {
  const href = '#article/' + article.id;
  const copy = group('div', 'article-copy', articleMeta(article),
    el('h3', null, article.title || 'Untitled article'),
    el('p', 'muted', article.excerpt || 'No excerpt available.'));
  return markArticle(group('article', 'card article-row', articleImage(article), copy, link('Read excerpt', href)), article, 'row');
}
function articleFeature(article) {
  const copy = group('div', 'feature-copy',
    el('span', 'badge', 'Latest collected article'), articleMeta(article),
    el('h2', null, article.title || 'Untitled article'),
    el('p', 'muted', article.excerpt || 'No excerpt available.'),
    link('Read excerpt', '#article/' + article.id, 'button primary'));
  return slot(markArticle(group('article', 'card feature', articleImage(article), copy), article, 'feature'), 'feature');
}
function route() {
  const hash = location.hash.slice(1) || 'overview';
  const match = /^article\/(\d+)$/.exec(hash);
  if (match) return {key: hash, name: 'article', id: match[1]};
  return {key: hash, name: hash};
}
function updateNavigation(current) {
  const active = current.name === 'article' ? 'articles' : current.name;
  document.querySelectorAll('[data-view]').forEach(node => {
    if (node.dataset.view === active) node.setAttribute('aria-current', 'page');
    else node.removeAttribute('aria-current');
  });
}
function setUser(user) {
  state.user = user;
  const admin = user.role === 'admin';
  document.getElementById('admin-nav').hidden = !admin;
  document.getElementById('account-name').textContent = user.username + ' · ' + (admin ? 'Admin' : 'Viewer');
  document.getElementById('context').textContent = 'News Desk / ' + (admin ? 'Admin' : 'Viewer');
}
async function newestArticleId(signal) {
  const latest = await request('/articles?limit=1', {signal});
  return latest.items[0]?.id ?? 0;
}
async function overview(signal) {
  const newestId = await newestArticleId(signal);
  const result = await request('/articles?status=extracted&limit=5', {signal});
  const items = result.items;
  const content = [slot(pageHeading('Your news overview', 'Browse the latest collected articles.'), 'heading')];
  if (items.some(a => demoSources.has(a.source))) content.push(slot(notice('Synthetic stories and illustrations are fictional.'), 'notice'));
  if (!items.length) {
    content.push(slot(empty('No articles collected yet', 'The feed will appear after the first successful collection.'), 'empty'));
  } else {
    content.push(articleFeature(items[0]),
      slot(group('div', 'section-row', el('h2', null, 'Latest articles'), link('View article feed', '#articles')), 'list-heading'),
      slot(group('div', 'article-list', ...items.slice(1).map(articleRow)), 'articles'),
      slot(el('p', 'small muted', result.total + ' extracted articles · Newest collected first'), 'total'));
  }
  return {content, items, newestId, firstPage: true};
}
function selectField(name, options, value) {
  const field = el('select');
  for (const [key, label] of options) {
    const option = el('option', null, label);
    option.value = key;
    field.append(option);
  }
  field.value = value;
  return {field, label: group('label', null, el('span', null, name), field)};
}
async function feed(signal) {
  const params = {...state.filters};
  const newestId = await newestArticleId(signal);
  const [sources, result] = await Promise.all([
    request('/sources', {signal}), request(query('/articles', params), {signal})
  ]);
  const content = [slot(pageHeading('Article feed', 'Search, filter and browse collected articles.'), 'heading')];
  if (sources.some(s => demoSources.has(s.slug))) content.push(slot(notice('Synthetic stories are labelled and are not real reporting.'), 'notice'));
  const search = el('input');
  search.type = 'search';
  search.maxLength = 200;
  search.placeholder = 'Search headlines';
  search.value = params.q;
  const source = selectField('Source', [['', 'All sources'], ...sources.map(s => [s.slug, s.name])], params.source);
  const filter = selectField('Status', [['extracted', 'Extracted'], ['', 'All statuses'], ['needs_review', 'Needs review'],
    ['failed', 'Failed'], ['extraction_failed', 'Extraction failed'], ['duplicate', 'Duplicate']], params.status);
  const submit = el('button', 'button primary', 'Search');
  submit.type = 'submit';
  const form = group('form', 'card filters', group('label', null, el('span', null, 'Headline search'), search),
    source.label, filter.label, submit);
  form.addEventListener('submit', event => {
    event.preventDefault();
    Object.assign(state.filters, {q: search.value.trim(), source: source.field.value, status: filter.field.value, offset: 0});
    loadView({force: true, reset: true});
  });
  content.push(slot(form, 'filters'));
  if (!result.items.length) {
    content.push(slot(empty('No matching articles', 'Try changing or clearing the filters.',
      button('Clear filters', () => {
        Object.assign(state.filters, {q: '', source: '', status: '', offset: 0});
        loadView({force: true, reset: true});
      })), 'empty'));
  } else {
    content.push(slot(group('div', 'section-row', el('p', 'small muted',
      result.total + ' matching articles · Newest collected first')), 'total'),
      slot(group('div', 'article-list', ...result.items.map(articleRow)), 'articles'));
  }
  const previous = button('Previous', () => {
    state.filters.offset = Math.max(0, params.offset - params.limit);
    loadView({force: true, reset: true});
  });
  previous.disabled = params.offset === 0;
  const next = button('Next', () => { state.filters.offset = params.offset + params.limit; loadView({force: true, reset: true}); });
  next.disabled = params.offset + params.limit >= result.total;
  content.push(slot(group('div', 'pagination', previous,
    el('p', 'small muted', 'Page ' + (Math.floor(params.offset / params.limit) + 1) + ' of ' + Math.max(1, Math.ceil(result.total / params.limit))), next), 'pagination'));
  return {content, items: result.items, newestId, firstPage: params.offset === 0};
}
async function article(id, signal) {
  const a = await request('/articles/' + id, {signal});
  const card = group('article', 'card detail', status(a.status), el('h2', null, a.title || 'Untitled article'),
    articleMeta(a), articleImage(a), el('h3', null, 'Excerpt'),
    el('p', 'excerpt', a.excerpt || 'No excerpt available.'),
    details([['Authors', a.authors?.join(', ') || '—'], ['Language', a.language || '—'],
      ['Published', utc(a.published_at)], ['Collected', utc(a.retrieved_at)], ['Status', status(a.status)],
      ['Extraction completeness', a.extraction_confidence == null ? 'n/a' : Math.round(a.extraction_confidence * 100) + '%'],
      ['Original source', safeLink(a.canonical_url || a.source_url)]]));
  if (demoSources.has(a.source)) card.append(notice('This is fictional demonstration content. The source address belongs to the local publisher.'));
  return [pageHeading('Article detail', 'A short excerpt and available article metadata.'), link('← Back to article feed', '#articles'), card];
}
async function sourceList(signal) {
  const list = await request('/sources', {signal});
  const cards = list.map(s => group('article', 'card source-card', el('h2', null, s.name),
    el('span', 'badge neutral', demoSources.has(s.slug) ? 'Synthetic source' : 'Publisher'),
    details([['Source ID', s.slug], ['Homepage', safeLink(s.homepage_url)], ['Enabled', s.is_active ? 'Yes' : 'No']])));
  return [pageHeading('Sources', 'Publishers stored in this private workspace.'),
    cards.length ? group('div', 'source-list', ...cards) : empty('No sources yet', 'Source records appear after collection.')];
}
function rate(r) {
  return r?.den ? r.num + ' / ' + r.den + ' · ' + r.pct + '%' : 'n/a';
}
function metric(label, value, caption) {
  return group('div', 'card metric', el('p', 'small muted', label),
    el('strong', null, value ?? '—'), el('p', 'small muted', caption));
}
function schedulerPanel(snapshot, receivedAt) {
  const descriptions = {
    running: 'Automatic collection is enabled. Individual jobs may be idle between scheduled runs.',
    paused: 'Automatic execution is paused.',
    disabled: 'The embedded scheduler is disabled; standalone collection history is shown below.',
    unavailable: 'The embedded scheduler is expected but is not running.'
  };
  const panel = group('section', 'card scheduler-panel',
    group('div', 'section-row', el('h2', null, 'Collection scheduler'), status(snapshot.state)),
    el('p', 'muted', descriptions[snapshot.state] || 'Scheduler state is unknown.'),
    el('p', 'small muted', 'Scheduler snapshot: ' + utc(snapshot.generated_at, true)));
  const scheduled = new Set();
  for (const job of snapshot.jobs) {
    scheduled.add(JSON.stringify([job.source, job.endpoint_type, job.endpoint_url]));
    const card = group('article', 'scheduler-job',
      group('div', 'section-row', el('h3', null, job.source + ' · ' + job.endpoint_type),
        status(job.running ? 'running' : 'idle')),
      el('p', 'small muted', job.endpoint_url),
      details([['UTC schedule', job.schedule], ['Last collection started', utc(job.last_started_at, true)],
        ['Last collection finished', utc(job.last_finished_at, true)],
        ['Last finished result', job.last_result ? status(job.last_result) : 'No completed run this session'],
        ['Last discovery attempt', utc(job.last_discovery_attempt_at, true)],
        ['Last successful discovery', utc(job.last_successful_discovery_at, true)],
        ['Next scheduled run', utc(job.next_run_at, true)]]));
    const countdown = el('strong', 'countdown-value', countdownLabel(job.next_run_at, snapshot.generated_at, 0));
    if (job.next_run_at) {
      countdown.dataset.nextRunAt = job.next_run_at;
      countdown.dataset.generatedAt = snapshot.generated_at;
      countdown.dataset.receivedAt = String(receivedAt);
    }
    card.append(group('div', 'scheduler-countdown', el('p', 'small muted', 'Next collection in'), countdown));
    if (job.last_stats) {
      const counts = job.last_stats;
      card.append(details([['Discovered in last run', counts.discovered], ['Extracted', counts.extracted],
        ['Skipped existing', counts.skipped_seen], ['Duplicates', counts.duplicates],
        ['Needs review', counts.needs_review], ['Failed discovery / fetch / extraction',
          counts.discovery_failed + ' / ' + counts.fetch_failed + ' / ' + counts.extraction_failed],
        ['Unhandled errors', counts.unhandled_errors]]));
    }
    if (job.last_error_class) card.append(el('p', 'small muted', 'Last run exception: ' + job.last_error_class));
    if (job.last_skipped_busy_at) card.append(el('p', 'small muted', 'Last skipped (source busy): ' + utc(job.last_skipped_busy_at, true)));
    panel.append(card);
  }
  if (!snapshot.jobs.length) panel.append(el('p', 'small muted', 'No active embedded collection jobs.'));
  const unscheduled = snapshot.discovery_history.filter(row =>
    !scheduled.has(JSON.stringify([row.source, row.endpoint_type, row.endpoint_url])));
  if (unscheduled.length) {
    panel.append(el('h3', null, 'Recorded discovery history'));
    for (const row of unscheduled) {
      panel.append(group('article', 'scheduler-job',
        el('h3', null, row.source + ' · ' + row.endpoint_type),
        el('p', 'small muted', row.endpoint_url),
        details([['Last discovery attempt', utc(row.last_discovery_attempt_at, true)],
          ['Last successful discovery', utc(row.last_successful_discovery_at, true)]])));
    }
  }
  panel.append(el('p', 'small muted', 'Full-run timestamps and results are recorded only during this process session. Discovery history is persisted.'));
  return panel;
}
function updateCountdowns() {
  if (document.hidden) return;
  for (const node of view.querySelectorAll('[data-next-run-at]')) {
    const label = navigator.onLine && connection.dataset.state === 'online' ?
      countdownLabel(node.dataset.nextRunAt, node.dataset.generatedAt, performance.now() - Number(node.dataset.receivedAt)) :
      'Awaiting fresh scheduler data';
    if (node.textContent !== label) node.textContent = label;
  }
}
async function health(signal) {
  const [stats, sources, scheduler] = await Promise.all([
    request('/stats/summary', {signal}), request('/sources', {signal}),
    request('/scheduler/status', {signal}).then(snapshot => ({snapshot, receivedAt: performance.now()}))
  ]);
  const cards = sources.map(s => {
    const h = s.health;
    if (!h) return empty(s.name, 'Health data unavailable.');
    const card = group('article', 'card health-card', group('div', 'section-row', el('h2', null, s.name), status(h.status)),
      el('p', 'small muted', 'Last valid article: ' + utc(h.last_success_at)),
      details([['Discovery success', rate(h.discovery_success)], ['Fetch success', rate(h.fetch_success)],
        ['Extraction success', rate(h.extraction_success)], ['Validation pass', rate(h.validation_pass)],
        ['Duplicate rate', rate(h.duplicate_rate)], ['New URLs', h.new_urls], ['Retries', h.retries],
        ['Window', h.window_days + ' days'], ['Articles by status', Object.entries(s.articles_by_status || {}).map(([k,v]) => k + ': ' + v).join(', ') || 'None']]));
    if (h.reasons?.length) card.append(el('p', 'muted', h.reasons.join('; ')));
    return card;
  });
  return [pageHeading('System health', 'Administrator-only operational data.'),
    el('p', 'small muted', 'Statistics generated ' + utc(stats.generated_at)),
    group('div', 'metrics', metric('Stored articles', stats.articles_total, 'All article statuses'),
      metric('Extracted today', stats.articles_extracted_today, 'Since UTC midnight'),
      metric('Stored sources', stats.sources_total, stats.sources_active + ' active'),
      metric('Failed stage events', stats.failed_stage_events, 'All-time events')),
    schedulerPanel(scheduler.snapshot, scheduler.receivedAt),
    el('h2', null, 'Source health'),
    cards.length ? group('div', 'source-list', ...cards) : empty('No source data yet', 'Run a collection before measuring source health.'),
    group('div', 'section-row', link('View failures', '#failures', 'button secondary'))];
}
async function retryArticle(id, control, result) {
  if (state.retrying) return;
  state.retrying = true;
  control.disabled = true;
  result.textContent = 'Checking article…';
  try {
    const a = await request('/articles/' + id);
    if (!retryable.has(a.status)) {
      result.textContent = 'This article is no longer eligible for retry.';
      return;
    }
    result.textContent = 'Retry in progress…';
    const response = await request('/articles/' + id + '/retry', {method: 'POST'});
    result.textContent = 'Retry result: ' + (response.status || 'Completed');
    const message = result.textContent;
    await loadView({force: true});
    // The refreshed list may replace the original retry row.
    showMessage(message, response.status === 'extracted' ? 'success' : 'error');
  } catch (error) {
    result.textContent = error.message || 'Could not retry. Try again.';
  } finally {
    state.retrying = false;
    control.disabled = false;
  }
}
async function failures(signal) {
  const list = await request('/failures?limit=50', {signal});
  const cards = list.map(f => {
    const card = group('article', 'card failure-card',
      group('div', 'section-row', el('h3', null, f.source + ' · ' + f.stage), status('failed')),
      details([['Time', utc(f.created_at)], ['Error class', f.error_class], ['Message', f.error_message],
        ['URL', safeLink(f.url)], ['Article ID', f.article_id], ['Duration', f.duration_ms == null ? '—' : f.duration_ms + ' ms']]));
    if (f.article_id != null) {
      const result = el('p', 'small muted');
      result.setAttribute('role', 'status');
      const control = button('Check and retry', () => retryArticle(f.article_id, control, result));
      card.append(control, result);
    } else card.append(el('p', 'small muted', 'No linked article; this stage cannot be retried here.'));
    return card;
  });
  return [pageHeading('Failures & retries', 'Inspect the most recent failed pipeline stages (up to 50).'),
    cards.length ? group('div', 'failure-list', ...cards) : empty('No failures recorded', 'No failed stages were returned by the API.'),
    link('Back to system health', '#health', 'button secondary')];
}
function viewContext(current, user) {
  return JSON.stringify([current.key, user.username, user.role,
    current.name === 'articles' ? state.filters : null]);
}
function preserveReadingPosition(update) {
  // Use the first visible retained article as a scroll anchor when items arrive above it.
  const scroll = window.scrollY;
  const visible = scroll > 0 ? [...view.querySelectorAll('[data-article-id]')]
    .map(node => ({node, rect: node.getBoundingClientRect()}))
    .filter(({rect}) => rect.bottom > 0 && rect.top < window.innerHeight) : [];
  update();
  const anchor = visible.find(({node}) => node.isConnected);
  if (anchor) {
    const shift = anchor.node.getBoundingClientRect().top - anchor.rect.top;
    if (Math.abs(shift) > 1) window.scrollBy(0, shift);
  } else if (scroll > 0 && Math.abs(window.scrollY - scroll) > 1) {
    window.scrollTo(0, scroll);
  }
}
async function loadView({force = false, reset = false} = {}) {
  const current = route();
  const changed = current.key !== state.route?.key;
  if (!force && !changed && (document.hidden || !navigator.onLine || state.pending ||
      state.retrying || view.contains(document.activeElement))) return;
  if (changed || reset) {
    state.loaded = state.context = null;
    state.observation = null;
    announcement.textContent = '';
  }
  state.route = current;
  updateNavigation(current);
  state.controller?.abort();
  const controller = new AbortController();
  state.controller = controller;
  const sequence = ++state.pending;
  const timer = setTimeout(() => controller.abort('timeout'), 20000);
  if (changed || !state.loaded) {
    view.replaceChildren(pageHeading('Loading workspace', 'Retrieving data…'),
      group('div', 'skeleton-card', el('span'), el('span'), el('span')));
  }
  try {
    if (!navigator.onLine) throw new Error('Offline');
    const user = await request('/auth/me', {signal: controller.signal});
    if (state.controller !== controller) return;
    // Never retain a previous account's data after an account or role change.
    if (state.user && (user.role !== state.user.role || user.username !== state.user.username)) {
      state.loaded = state.context = null;
      state.observation = null;
      announcement.textContent = '';
      view.replaceChildren(pageHeading('Loading workspace', 'Updating access…'));
    }
    setUser(user);
    const context = viewContext(current, user);
    let result;
    if (adminViews.has(current.name) && user.role !== 'admin') {
      result = [pageHeading('Access denied', 'This page is restricted to administrators.'), link('Return to overview', '#overview')];
    } else {
      const handlers = {overview, articles: feed, sources: sourceList, health, failures};
      const handler = Object.hasOwn(handlers, current.name) ? handlers[current.name] : null;
      result = current.name === 'article' ? await article(current.id, controller.signal) :
        handler ? await handler(controller.signal) : [pageHeading('Page not found', 'Use the workspace navigation.'), link('Return to overview', '#overview')];
    }
    if (state.controller !== controller || controller.signal.aborted) return;
    const sameContext = state.context === context && state.loaded !== null;
    if (Array.isArray(result)) {
      if (sameContext) replaceIfChanged(view, result);
      else view.replaceChildren(...result);
      state.observation = null;
      announcement.textContent = '';
    } else {
      const {snapshot, arrivals} = observeArticles(state.observation, context, result.newestId, result.items, result.firstPage);
      if (sameContext) {
        const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        preserveReadingPosition(() => updateArticleView(view, result.content, arrivals, reducedMotion));
      } else {
        view.replaceChildren(...result.content);
      }
      state.observation = snapshot;
      announcement.textContent = arrivals.size ? arrivals.size + (arrivals.size === 1 ? ' new article collected' : ' new articles collected') : '';
    }
    if (changed) document.getElementById('main-content').focus({preventScroll: true});
    banner.hidden = true;
    state.loaded = current.key;
    state.context = context;
    setConnection('Connected', 'online');
    stamp.textContent = 'Last updated: ' + utc(new Date().toISOString());
  } catch (error) {
    if (state.controller !== controller || error.status === 401 || controller.signal.reason === 'offline') return;
    const message = !navigator.onLine ? 'Offline. Reconnect and try again.' :
      controller.signal.reason === 'timeout' ? 'Request timed out. Try again.' : 'Could not load data: ' + (error.message || 'Request failed');
    setConnection(navigator.onLine ? 'Connection error' : 'Offline', 'error');
    showError(message);
    if (!state.loaded) view.replaceChildren(pageHeading('Unable to load this page', message),
      empty('Data unavailable', 'Retry the request when the connection is restored.', button('Try again', () => loadView({force: true}))));
  } finally {
    clearTimeout(timer);
    if (state.controller === controller && state.pending === sequence) state.pending = 0;
  }
}
document.querySelector('.skip-link').addEventListener('click', event => {
  event.preventDefault();
  document.getElementById('main-content').focus();
});
document.getElementById('reload').addEventListener('click', () => loadView({force: true}));
document.getElementById('logout').addEventListener('click', async () => {
  try {
    await request('/auth/logout', {method: 'POST'});
    location.replace('/login');
  } catch (error) {
    if (error.status !== 401) showError('Sign-out failed. Please try again.');
  }
});
window.addEventListener('hashchange', () => loadView({force: true}));
window.addEventListener('offline', () => {
  state.controller?.abort('offline');
  setConnection('Offline', 'offline');
  showError('Offline. Showing last loaded content if available.');
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && navigator.onLine && !state.pending && !state.retrying) loadView({force: true});
});
window.addEventListener('online', () => loadView({force: true}));
loadView({force: true});
setInterval(() => loadView(), 30000);
setInterval(updateCountdowns, 1000);
