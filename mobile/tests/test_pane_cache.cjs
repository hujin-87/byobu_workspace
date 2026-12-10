// The pane cache and the per-pane bookkeeping that outlives a pane.
//
// Two leaks this pins down, both of them only visible on a phone that has
// been used for a while:
//   - _paneCache holds the last-rendered HTML of up to 50 panes, but
//     evicted in insertion order. Re-visiting a pane does not move it, so
//     a working set larger than the cap throws away the entries being
//     used and keeps the ones that are not.
//   - _ttsPrompts is keyed by pane id and only ever added to; the
//     localStorage keys kbd-mode:/keybar:/wrap: are written per pane and
//     never removed. Both grow with every pane ever visited.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(`${__dirname}/../trustmux/static/app.js`, 'utf8');

// The cache block and the helpers around it, lifted out of the file so they
// can run without a DOM. Everything above it that it names is stubbed.
function cacheBlock() {
  const start = source.indexOf('const _paneCache = new Map();');
  const end = source.indexOf('// Pane-switch subscribes are serialized');
  assert.ok(start > 0, 'pane cache block not found');
  assert.ok(end > start, 'pane cache block end not found');
  return source.slice(start, end);
}

function scratchBlock() {
  // The per-pane localStorage helpers: keys are built by the _*Key() pair.
  const start = source.indexOf('function _lastPaneKey()');
  const end = source.indexOf('// ── status ──');
  assert.ok(start > 0, 'per-pane helper block not found');
  assert.ok(end > start, 'per-pane helper block end not found');
  return source.slice(start, end);
}

function client() {
  // A Map-backed Storage with the real interface: length and key(i) are how
  // the sweep enumerates, and they are what a browser actually guarantees.
  const storage = new Map();
  const localStorage = {
    getItem: key => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: key => storage.delete(key),
    clear: () => storage.clear(),
    get length() { return storage.size; },
    key: i => [...storage.keys()][i] ?? null,
  };
  const context = vm.createContext({
    Map, Set, Object, String, Number, parseInt, localStorage,
    location: { hostname: 'phone.example' },
  });
  vm.runInContext(cacheBlock() + scratchBlock(), context);
  return { context, storage, run: code => vm.runInContext(code, context) };
}

test('the pane cache evicts the least recently used pane, not the oldest', () => {
  const app = client();
  app.run(`
    _PANE_CACHE_MAX = 3;
    for (const id of ['%0', '%1', '%2']) _paneCacheSet(id, { html: id, scrollTop: 0 });
  `);
  // Touch %0 by storing a fresh render for it; it must survive the next
  // insertion, and %1 -- now the oldest *used* -- must be the one dropped.
  app.run(`_paneCacheSet('%0', { html: 'revisited', scrollTop: 10 });`);
  app.run(`_paneCacheSet('%3', { html: '%3', scrollTop: 0 });`);
  const keys = app.run(`[..._paneCache.keys()]`);
  assert.deepEqual(keys, ['%2', '%0', '%3']);
});

test('the pane cache never exceeds its cap', () => {
  const app = client();
  app.run(`
    _PANE_CACHE_MAX = 4;
    for (let i = 0; i < 40; i++) _paneCacheSet('%' + i, { html: 'x', scrollTop: 0 });
  `);
  assert.equal(app.run(`_paneCache.size`), 4);
});

test('a cache hit reports the stored scroll position', () => {
  const app = client();
  app.run(`_PANE_CACHE_MAX = 4; _paneCacheSet('%1', { html: 'hi', scrollTop: 42 });`);
  assert.equal(app.run(`_paneCacheGet('%1').scrollTop`), 42);
  assert.equal(app.run(`_paneCacheGet('%nope')`), undefined);
});

test('per-pane keys are swept once their pane is gone', () => {
  const app = client();
  app.run(`
    _saveKbdMode('%0', 1);
    _saveKeybar('%0', true);
    _saveWrap('%0', true);
    _saveKbdMode('%1', 2);
  `);
  assert.equal(app.storage.size, 4);
  // %1 is the only live pane now; everything for %0 must go.
  app.run(`_prunePerPaneState(['%1']);`);
  const left = [...app.storage.keys()].sort();
  assert.deepEqual(left, ['kbd-mode:phone.example:%1']);
});

test('the sweep keeps a live pane\'s settings untouched', () => {
  const app = client();
  app.run(`
    _saveKbdMode('%0', 1); _saveKeybar('%0', true);
    _saveKbdMode('%1', 0); _saveKeybar('%1', false);
    _prunePerPaneState(['%0', '%1']);
  `);
  assert.equal(app.storage.size, 4);
});

test('the sweep leaves unrelated keys alone', () => {
  const app = client();
  app.storage.set('lock-enabled', 'true');
  app.storage.set('theme', 'dark');
  app.run(`_saveKbdMode('%9', 1); _prunePerPaneState(['%0']);`);
  assert.equal(app.storage.get('lock-enabled'), 'true');
  assert.equal(app.storage.get('theme'), 'dark');
});

test('_ttsPrompts forgets panes that no longer exist', () => {
  const app = client();
  app.run(`
    _ttsPrompts.set('%0', { stem: 'a', term: '$' });
    _ttsPrompts.set('%1', { stem: 'b', term: '#' });
    _pruneTtsPrompts(['%1']);
  `);
  assert.deepEqual(app.run(`[..._ttsPrompts.keys()]`), ['%1']);
});
