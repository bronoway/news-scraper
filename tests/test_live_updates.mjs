import {test} from 'node:test';
import assert from 'node:assert/strict';
import {observeArticles, markArticle, slot, updateArticleView, replaceIfChanged} from '../src/news_scraper/web/assets/live.mjs';

const items = (...ids) => ids.map(id => ({id}));
const ids = result => [...result.arrivals];
const context = 'viewer/overview';

test('first load establishes a baseline; each higher new ID is announced only once', () => {
  const first = observeArticles(null, context, 5, items(5, 4, 3));
  assert.deepEqual(ids(first), []);
  const next = observeArticles(first.snapshot, context, 7, items(7, 6, 5));
  assert.deepEqual(ids(next), [7, 6]);
  assert.deepEqual(ids(observeArticles(next.snapshot, context, 7, items(7, 6, 5))), []);
});
test('newly visible old IDs from status changes are not new collection events', () => {
  const first = observeArticles(null, context, 10, items(4, 3));
  const later = observeArticles(first.snapshot, context, 10, items(10, 9, 4));
  assert.deepEqual(ids(later), []);
});
test('filtered empty results use the global article watermark', () => {
  const first = observeArticles(null, 'filtered', 9, []);
  const next = observeArticles(first.snapshot, 'filtered', 10, items(8, 10));
  assert.deepEqual(ids(next), [10]);
});
test('first collection after an initially empty database can animate', () => {
  const first = observeArticles(null, context, 0, []);
  assert.deepEqual(ids(observeArticles(first.snapshot, context, 2, items(2, 1))), [2, 1]);
});
test('changing route, role, filter or page resets the baseline', () => {
  const first = observeArticles(null, context, 5, items(5, 4));
  for (const key of ['viewer/articles/q=harbor', 'admin/overview', 'viewer/articles/page=2']) {
    assert.deepEqual(ids(observeArticles(first.snapshot, key, 8, items(8, 7))), []);
  }
});
test('later pages shift without announcing new articles; watermark never goes backwards', () => {
  const first = observeArticles(null, 'page-two', 20, items(10, 9));
  const next = observeArticles(first.snapshot, 'page-two', 25, items(15, 14), false);
  assert.deepEqual(ids(next), []);
  const stale = observeArticles(next.snapshot, 'page-two', 18, []);
  assert.equal(stale.snapshot.highestId, 25);
  assert.deepEqual(ids(observeArticles(stale.snapshot, 'page-two', 25, items(25))), []);
});
test('visible IDs arriving between watermark and feed requests are counted only once', () => {
  const first = observeArticles(null, context, 4, items(5, 4));
  assert.equal(first.snapshot.highestId, 5);
  const next = observeArticles(first.snapshot, context, 5, items(6, 5));
  assert.deepEqual(ids(next), [6]);
  assert.equal(next.snapshot.highestId, 6);
});

class FakeNode {
  constructor(text = '', tag = 'div') {
    this.text = text;
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.parent = null;
    this.classes = new Set();
    this.classList = {add: value => this.classes.add(value), remove: value => this.classes.delete(value)};
    this.events = {};
  }
  append(...nodes) { for (const node of nodes) this.insertBefore(node, null); }
  remove() {
    if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }
  insertBefore(node, before) {
    if (node === before) return;
    node.remove();
    this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, node);
    node.parent = this;
  }
  replaceChildren(...nodes) { for (const child of [...this.children]) child.remove(); this.append(...nodes); }
  isEqualNode(other) {
    return this.text === other.text && this.tag === other.tag &&
      JSON.stringify(this.dataset) === JSON.stringify(other.dataset) &&
      this.children.length === other.children.length && this.children.every((node, i) => node.isEqualNode(other.children[i]));
  }
  addEventListener(name, fn) { this.events[name] = fn; }
}

function row(id, title = 'Story ' + id, layout = 'row') {
  return markArticle(new FakeNode(title, 'article'), {id, title}, layout);
}
function list(...rows) {
  const node = slot(new FakeNode(), 'articles');
  node.append(...rows);
  return node;
}

test('unchanged rows and controls retain identity; only new rows animate', () => {
  const root = new FakeNode();
  const filters = slot(new FakeNode('draft'), 'filters');
  const first = row(3), second = row(2), previous = list(first, second);
  root.append(filters, previous);
  const newRow = row(4);
  updateArticleView(root, [slot(new FakeNode('server'), 'filters'), list(newRow, row(3), row(2))], new Set([4]), false);
  assert.equal(root.children[0], filters);
  assert.equal(root.children[1], previous);
  assert.deepEqual(previous.children, [newRow, first, second]);
  assert(newRow.classes.has('article-arrival'));
  assert(!first.classes.has('article-arrival'));
  newRow.events.animationend();
  assert(!newRow.classes.has('article-arrival'));
  updateArticleView(root, [slot(new FakeNode(), 'filters'), list(row(4), row(3), row(2))], new Set(), false);
  assert.deepEqual(previous.children, [newRow, first, second]);
  assert(!newRow.classes.has('article-arrival'));
});
test('changed article content replaces its row without entry animation', () => {
  const root = new FakeNode();
  const old = row(3), previous = list(old);
  root.append(previous);
  const revised = row(3, 'Updated headline');
  updateArticleView(root, [list(revised)], new Set(), false);
  assert.equal(previous.children[0], revised);
  assert(!revised.classes.has('article-arrival'));
});
test('feature promotion animates the new feature only, not the moved older article', () => {
  const root = new FakeNode();
  const old = slot(row(5, 'Story 5', 'feature'), 'feature'), remaining = row(4);
  root.append(old, list(remaining));
  const feature = slot(row(6, 'Story 6', 'feature'), 'feature');
  const former = row(5);
  updateArticleView(root, [feature, list(former, row(4))], new Set([6]), false);
  assert.equal(root.children[0], feature);
  assert(feature.classes.has('article-arrival'));
  assert(!former.classes.has('article-arrival'));
  assert.equal(root.children[1].children[1], remaining);
});
test('first list after empty result animates new articles; reduced motion suppresses animation', () => {
  const root = new FakeNode();
  root.append(slot(new FakeNode('empty'), 'empty'));
  const arriving = row(5);
  updateArticleView(root, [list(arriving)], new Set([5]), false);
  assert(arriving.classes.has('article-arrival'));
  const next = row(6);
  updateArticleView(root, [list(next, row(5))], new Set([6]), true);
  assert(!next.classes.has('article-arrival'));
});
test('other views keep unchanged nodes instead of replacing their entire content', () => {
  const root = new FakeNode(), stable = new FakeNode('health');
  root.append(stable);
  replaceIfChanged(root, [new FakeNode('health')]);
  assert.equal(root.children[0], stable);
  replaceIfChanged(root, [new FakeNode('updated health')]);
  assert.notEqual(root.children[0], stable);
});

function descendants(node) {
  return [node, ...node.children.flatMap(descendants)];
}
class PageNode extends FakeNode {
  constructor(tag = 'div') {
    super('', tag);
    this.attributes = {};
    this.className = '';
    this.value = '';
  }
  get textContent() { return this.text; }
  set textContent(value) { this.text = String(value); }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
  contains(node) { return descendants(this).includes(node); }
  querySelectorAll(selector) {
    assert.equal(selector, '[data-article-id]');
    return descendants(this).filter(node => node.dataset.articleId);
  }
  focus() { document.activeElement = this; }
  isEqualNode(other) {
    return this.className === other.className && super.isEqualNode(other) &&
      JSON.stringify(this.attributes) === JSON.stringify(other.attributes);
  }
}
function testArticle(id, title = 'Story ' + id) {
  return {id, title, source: 'demo-wire', status: 'extracted', excerpt: 'An example excerpt.',
    lead_image_url: null, published_at: '2026-12-13T12:00:00Z'};
}

test('dashboard polls visible online pages, reconciles new items and preserves filter drafts', async t => {
  const originals = new Map(Object.getOwnPropertyNames(globalThis)
    .filter(k => ['window', 'document', 'location', 'Node', 'navigator', 'fetch', 'setInterval'].includes(k))
    .map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  t.after(() => {
    for (const key of ['window', 'document', 'location', 'Node', 'navigator', 'fetch', 'setInterval']) {
      if (originals.has(key)) Object.defineProperty(globalThis, key, originals.get(key));
      else delete globalThis[key];
    }
  });
  const nodes = new Map(), events = {}, docEvents = {};
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, new PageNode());
    return nodes.get(id);
  };
  const nav = ['overview', 'articles', 'sources', 'health', 'failures']
    .map(value => { const node = new PageNode('a'); node.dataset.view = value; return node; });
  const skip = new PageNode('a');
  let poll, reduced = false;
  let stored = [testArticle(5), testArticle(4), testArticle(3)];
  const calls = [];
  globalThis.Node = PageNode;
  globalThis.document = {
    createElement: tag => new PageNode(tag), getElementById: get,
    querySelectorAll: () => nav, querySelector: () => skip, activeElement: null,
    hidden: false, addEventListener: (event, fn) => { docEvents[event] = fn; }
  };
  globalThis.window = {
    location: {replace: () => { throw Error('unexpected redirect'); }},
    addEventListener: (event, fn) => { events[event] = fn; },
    matchMedia: () => ({matches: reduced}), scrollY: 0
  };
  globalThis.location = {hash: '', replace: () => { throw Error('unexpected redirect'); }};
  Object.defineProperty(globalThis, 'navigator', {value: {onLine: true}, configurable: true});
  globalThis.setInterval = (fn, interval) => { assert.equal(interval, 30000); poll = fn; return 1; };
  globalThis.fetch = async path => {
    calls.push(path);
    const url = new URL(path, 'http://127.0.0.1:8000');
    let data;
    if (url.pathname === '/auth/me') data = {username: 'viewer', role: 'viewer'};
    else if (url.pathname === '/sources') data = [{slug: 'demo-wire', name: 'Demo Wire', is_active: true}];
    else if (url.pathname === '/articles') {
      const q = url.searchParams.get('q') || '';
      const matching = stored.filter(a => a.title.toLowerCase().includes(q.toLowerCase()));
      const offset = Number(url.searchParams.get('offset') || 0);
      const limit = Number(url.searchParams.get('limit') || 50);
      data = {total: matching.length, items: matching.slice(offset, offset + limit)};
    } else throw new Error('Unexpected request: ' + path);
    return {ok: true, status: 200, json: async () => data};
  };
  const waitFor = async predicate => {
    for (let i = 0; i < 100; i++) {
      if (predicate()) return;
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    throw new Error('Dashboard did not finish rendering');
  };
  const rowById = id => descendants(get('view')).find(node => node.dataset.articleId === String(id));
  const currentForm = () => descendants(get('view')).find(node => node.dataset.liveSlot === 'filters');
  const notice = () => get('live-announcement').textContent;
  await import('../src/news_scraper/web/assets/dashboard.js');
  await waitFor(() => get('connection').textContent === 'Connected');
  assert(rowById(5));
  assert(!rowById(5).classes.has('article-arrival'));
  const retained = rowById(4);

  stored.unshift(testArticle(6));
  await poll();
  assert.equal(notice(), '1 new article collected');
  assert(rowById(6).classes.has('article-arrival'));
  assert.equal(rowById(4), retained);
  const newFeature = rowById(6);
  newFeature.events.animationend();
  await poll();
  assert.equal(rowById(6), newFeature);
  assert(!newFeature.classes.has('article-arrival'));
  assert.equal(notice(), '');

  document.hidden = true;
  const before = calls.length;
  stored.unshift(testArticle(7));
  await poll();
  assert.equal(calls.length, before);
  document.hidden = false;
  docEvents.visibilitychange();
  await waitFor(() => rowById(7));
  assert.equal(notice(), '1 new article collected');

  navigator.onLine = false;
  events.offline();
  assert.equal(get('connection').textContent, 'Offline');
  const offlineCount = calls.length;
  stored.unshift(testArticle(8));
  await poll();
  assert.equal(calls.length, offlineCount);
  navigator.onLine = true;
  await events.online();
  assert(rowById(8).classes.has('article-arrival'));
  assert.equal(get('connection').textContent, 'Connected');

  reduced = true;
  stored.unshift(testArticle(9));
  await poll();
  assert(!rowById(9).classes.has('article-arrival'));
  assert.equal(notice(), '1 new article collected');

  location.hash = '#articles';
  await events.hashchange();
  assert.equal(notice(), '');
  const filterForm = currentForm();
  const draft = descendants(filterForm).find(node => node.tag === 'input');
  draft.value = 'Story';
  document.activeElement = draft;
  stored.unshift(testArticle(10));
  const editingCalls = calls.length;
  await poll();
  assert.equal(calls.length, editingCalls);
  document.activeElement = null;
  await poll();
  assert.equal(currentForm(), filterForm);
  assert.equal(draft.value, 'Story');
  assert(rowById(10));
  assert.equal(notice(), '1 new article collected');

  draft.value = 'Story 9';
  filterForm.events.submit({preventDefault() {}});
  await waitFor(() => rowById(9) && !rowById(10) && currentForm() !== filterForm);
  assert.equal(notice(), '');
  assert(!rowById(9).classes.has('article-arrival'));
  assert(!calls.some(path => path.startsWith('/stats/summary') || path.startsWith('/failures')));
});
