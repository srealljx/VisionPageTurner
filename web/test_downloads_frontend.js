'use strict';
// Node VM frontend logic test for server/site/srtp-downloads.js (no real browser required).
const assert = require('assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const script = fs.readFileSync(path.join(__dirname, 'site', 'srtp-downloads.js'), 'utf8');

function makeNode(tag) {
  return {
    tagName: tag.toUpperCase(),
    textContent: '',
    className: '',
    hidden: false,
    href: '',
    attrs: {},
    children: [],
    setAttribute(k, v) { this.attrs[k] = v; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = [...items]; },
  };
}

async function runCase(fetchImpl) {
  const ids = {
    'downloads-status': makeNode('p'),
    'downloads-content': makeNode('section'),
    'latest-release': makeNode('div'),
    'history-section': makeNode('section'),
    'history-list': makeNode('div'),
    'manage-releases-link': makeNode('a'),
  };
  ids['downloads-content'].hidden = true;
  ids['history-section'].hidden = true;
  ids['manage-releases-link'].hidden = true;
  const listeners = {};
  const ctx = {
    document: {
      getElementById: id => ids[id] || null,
      createElement: tag => makeNode(tag),
    },
    window: {
      addEventListener: (ev, fn) => { listeners[ev] = fn; },
    },
    fetch: fetchImpl,
    Intl, Date, Number, Array, Error,
  };
  vm.runInNewContext(script, ctx);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  return { ids, listeners };
}

async function main() {
  // 1. 401 unauthenticated
  const c401 = await runCase(async () => ({ status: 401, ok: false }));
  assert.match(c401.ids['downloads-status'].textContent, /登录/);
  assert.equal(c401.ids['downloads-content'].hidden, true);

  // 2. 403 insufficient role
  const c403 = await runCase(async () => ({ status: 403, ok: false }));
  assert.match(c403.ids['downloads-status'].textContent, /staff/);

  // 3. Empty releases
  const cEmpty = await runCase(async () => ({
    status: 200, ok: true,
    json: async () => ({ ok: true, app_name: 'SRTPVision', latest_version: null, releases: [] }),
  }));
  assert.match(cEmpty.ids['downloads-status'].textContent, /暂无可用版本/);
  assert.equal(cEmpty.ids['downloads-content'].hidden, true);

  // 4. Latest + history rendered safely with download links, SHA-256 & admin manage link gating
  const cFull = await runCase(async () => ({
    status: 200, ok: true,
    json: async () => ({
      ok: true, app_name: 'SRTPVision', latest_version: '1.1.0', can_manage: true,
      releases: [
        { version: '1.1.0', released_at: '2026-12-12T08:00:00Z', changelog: '新版特性', exe: {bytes: 1024, sha256: 'c'.repeat(64)}, filename: 'SRTPVision-1.1.0-win64.zip', bytes: 50 * 1024 * 1024, sha256: 'a'.repeat(64), platform: 'Windows', arch: 'x64', min_os: 'Windows 10/11' },
        { version: '1.0.2', released_at: '2026-11-27T08:00:00Z', changelog: '旧版记录', filename: 'SRTPVision-1.0.2-win64.zip', bytes: 48 * 1024 * 1024, sha256: 'b'.repeat(64), platform: 'Windows', arch: 'x64', min_os: 'Windows 10/11' },
      ],
    }),
  }));
  assert.equal(cFull.ids['downloads-content'].hidden, false);
  assert.equal(cFull.ids['downloads-status'].hidden, true);
  assert.equal(cFull.ids['latest-release'].children.length, 1);
  assert.equal(cFull.ids['history-section'].hidden, false);
  assert.equal(cFull.ids['history-list'].children.length, 1);
  const card = cFull.ids['latest-release'].children[0];
  const [zip, exe] = card.children[2].children;
  assert.equal(zip.children[0].href, '/api/srtp/releases/1.1.0/download');
  assert.match(zip.children[2].textContent, /使用说明/);
  assert.equal(exe.children[0].href, '/api/srtp/releases/1.1.0/exe');
  assert.equal(card.children[4].textContent, '本版更新说明');
  assert.equal(cFull.ids['history-list'].children[0].children[2].children.length, 1);
  assert.equal(cFull.ids['manage-releases-link'].hidden, false);
  assert.equal(cEmpty.ids['manage-releases-link'].hidden, true);

  // 5. pagehide clears rendered DOM and hides admin link
  cFull.listeners.pagehide();
  assert.equal(cFull.ids['downloads-content'].hidden, true);
  assert.equal(cFull.ids['manage-releases-link'].hidden, true);
  assert.equal(cFull.ids['latest-release'].children.length, 0);

  console.log('PASS: srtp-downloads frontend auth gates, empty state, latest/history rendering & pagehide cleanup');
}

main().catch(err => { console.error(err); process.exitCode = 1; });
