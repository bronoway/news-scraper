// Track the highest stored ID, not just the visible page, across accepted updates.
export function observeArticles(previous, context, newestId, items, firstPage = true) {
  const sameContext = previous?.context === context;
  const ids = items.map(item => item.id);
  const priorMaximum = sameContext ? previous.highestId : 0;
  const highestId = Math.max(priorMaximum, newestId ?? 0, ...ids);
  const arrivals = new Set(sameContext && firstPage ? ids.filter(id => id > priorMaximum) : []);
  return {snapshot: {context, highestId}, arrivals};
}

const signatures = new WeakMap();

export function markArticle(node, article, layout) {
  node.dataset.articleId = String(article.id);
  signatures.set(node, JSON.stringify([layout, article.id, article.source, article.title,
    article.excerpt, article.published_at, article.lead_image_url]));
  return node;
}

export function slot(node, name) {
  node.dataset.liveSlot = name;
  return node;
}

function sameArticle(a, b) {
  return a && signatures.has(a) && signatures.get(a) === signatures.get(b);
}

// Move only nodes that are out of order, then remove obsolete nodes.
function reconcileChildren(parent, desired) {
  const keep = new Set(desired);
  for (const child of [...parent.children]) {
    if (!keep.has(child)) child.remove();
  }
  for (let index = 0; index < desired.length; index++) {
    const child = desired[index];
    if (parent.children[index] !== child) parent.insertBefore(child, parent.children[index] ?? null);
  }
}

function animateArticle(node, arrivals, reducedMotion) {
  if (reducedMotion || !arrivals.has(Number(node.dataset.articleId))) return;
  node.classList.add('article-arrival');
  node.addEventListener('animationend', () => node.classList.remove('article-arrival'), {once: true});
}

function reconcileArticles(existing, incoming, arrivals, reducedMotion) {
  const byId = new Map([...existing.children].map(node => [node.dataset.articleId, node]));
  const desired = [...incoming.children].map(node => {
    const old = byId.get(node.dataset.articleId);
    if (sameArticle(old, node)) return old;
    animateArticle(node, arrivals, reducedMotion);
    return node;
  });
  reconcileChildren(existing, desired);
}

export function updateArticleView(root, incoming, arrivals, reducedMotion) {
  const bySlot = new Map([...root.children].map(node => [node.dataset.liveSlot, node]));
  const desired = incoming.map(node => {
    const key = node.dataset.liveSlot;
    const old = bySlot.get(key);
    if (key === 'articles' && old) {
      reconcileArticles(old, node, arrivals, reducedMotion);
      return old;
    }
    if (key === 'feature') {
      if (sameArticle(old, node)) return old;
      animateArticle(node, arrivals, reducedMotion);
      return node;
    }
    if (old && key === 'filters') {
      // Keep drafts and keyboard focus intact on the same filter context.
      // Changing the filters or navigating reloads the form and source options.
      return old;
    }
    return old?.isEqualNode(node) ? old : node;
  });
  // If the initial list was empty, the first new rows still need entry animations.
  for (const node of desired) {
    if (node.dataset.liveSlot === 'articles' && !bySlot.has('articles')) {
      for (const row of node.children) animateArticle(row, arrivals, reducedMotion);
    }
  }
  reconcileChildren(root, desired);
}

export function replaceIfChanged(root, incoming) {
  const old = [...root.children];
  if (old.length !== incoming.length || old.some((node, i) => !node.isEqualNode(incoming[i]))) {
    root.replaceChildren(...incoming);
  }
}

// Measure elapsed time with a monotonic clock relative to the server snapshot.
export function countdownLabel(nextRunAt, generatedAt, elapsedMs) {
  if (!nextRunAt || !generatedAt || !Number.isFinite(elapsedMs)) return 'Not scheduled';
  const next = Date.parse(nextRunAt);
  const generated = Date.parse(generatedAt);
  if (!Number.isFinite(next) || !Number.isFinite(generated)) return 'Not scheduled';
  const remaining = next - generated - Math.max(0, elapsedMs);
  if (remaining <= 0) return 'Due — awaiting scheduler update';
  const seconds = Math.ceil(remaining / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return (hours ? hours + 'h ' : '') + minutes + 'm ' + (seconds % 60) + 's';
}
