'use strict';
// Node VM frontend logic test for server/site/srtp-releases-admin.js (no real browser required).
const assert = require('assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const script = fs.readFileSync(path.join(__dirname, 'site', 'srtp-releases-admin.js'), 'utf8');

function makeNode(tag) {
  const n = {
    tagName: tag.toUpperCase(),
    textContent: '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    value: '',
    type: '',
    maxLength: 0,
    files: [],
    attrs: {},
    children: [],
    listeners: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(ev, fn) { this.listeners[ev] = fn; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = [...items]; },
    reset() { this.value = ''; },
  };
  return n;
}

function findNodes(root, predicate, out = []) {
  if (predicate(root)) out.push(root);
  for (const child of root.children || []) findNodes(child, predicate, out);
  return out;
}

async function flush() {
  for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r));
}

function createHarness(fetchImpl, { confirmImpl = () => true } = {}) {
  const ids = {
    'admin-status': makeNode('p'),
    'admin-content': makeNode('div'),
    'publish-form': makeNode('form'),
    'release-file': makeNode('input'),
    'release-version': makeNode('input'),
    'release-min-os': makeNode('input'),
    'file-summary': makeNode('p'),
    'opt-with-exe': makeNode('input'),
    'opt-set-latest': makeNode('input'),
    'release-changelog': makeNode('textarea'),
    'publish-btn': makeNode('button'),
    'cancel-upload-btn': makeNode('button'),
    'upload-progress-wrap': makeNode('div'),
    'upload-progress': makeNode('progress'),
    'publish-msg': makeNode('p'),
    'refresh-btn': makeNode('button'),
    'list-msg': makeNode('p'),
    'releases-list': makeNode('div'),
    'audit-section': makeNode('details'),
    'audit-list': makeNode('ul'),
  };
  ids['admin-content'].hidden = true;
  ids['cancel-upload-btn'].hidden = true;
  ids['upload-progress-wrap'].hidden = true;
  ids['audit-section'].hidden = true;
  ids['release-min-os'].value = 'Windows 10/11 64-bit';
  ids['opt-with-exe'].checked = true;
  ids['opt-set-latest'].checked = true;
  ids['publish-form'].reset = () => {
    ids['release-version'].value = '';
    ids['release-changelog'].value = '';
    ids['release-file'].files = [];
  };

  const windowListeners = {};
  const ctx = {
    document: {
      getElementById: id => ids[id] || null,
      createElement: tag => makeNode(tag),
    },
    window: {
      addEventListener: (ev, fn) => { windowListeners[ev] = fn; },
    },
    fetch: fetchImpl,
    confirm: confirmImpl,
    encodeURIComponent,
    setTimeout,
    Intl, Date, Number, Array, Error, Uint8Array, Math, Promise, JSON,
  };
  vm.runInNewContext(script, ctx);
  return { ids, windowListeners };
}

async function main() {
  // 1. 401 and 403 gates
  const c401 = createHarness(async () => ({ status: 401, ok: false }));
  await flush();
  assert.match(c401.ids['admin-status'].textContent, /登录/);
  assert.equal(c401.ids['admin-content'].hidden, true);

  const c403 = createHarness(async () => ({ status: 403, ok: false }));
  await flush();
  assert.match(c403.ids['admin-status'].textContent, /管理员/);
  assert.equal(c403.ids['admin-content'].hidden, true);

  // 2. Full admin workflow: load -> edit historical changelog -> rollback set-latest -> withdraw -> restore -> chunked publish
  let state = {
    app_name: 'SRTPVision',
    latest_version: '1.1.0',
    chunk_size: 4,
    max_zip_bytes: 1024 * 1024,
    releases: [
      {
        version: '1.1.0', status: 'published', released_at: '2026-12-13T00:00:00Z',
        changelog: '1.1.0 原说明', filename: 'SRTPVision-1.1.0-win64.zip', bytes: 1024, sha256: 'a'.repeat(64),
        exe: { filename: 'SRTPVision-1.1.0-win64.exe', bytes: 512, sha256: 'e'.repeat(64) },
      },
      {
        version: '1.0.2', status: 'published', released_at: '2026-11-27T00:00:00Z',
        changelog: '1.0.2 原说明', filename: 'SRTPVision-1.0.2-win64.zip', bytes: 900, sha256: 'b'.repeat(64),
        exe: null,
      },
    ],
    audit: [{ at: '2026-12-13T00:00:00Z', actor: { nickname: '管理员' }, action: 'publish', version: '1.1.0', detail: 'init' }],
  };
  const calls = [];
  const uploadedChunks = [];

  const h = createHarness(async (url, opts = {}) => {
    calls.push({ url, method: opts.method || 'GET', body: opts.body });
    if (url === '/api/srtp/admin/releases') {
      return { status: 200, ok: true, json: async () => ({ ok: true, ...state }) };
    }
    if (url === '/api/srtp/admin/releases/1.0.2/changelog') {
      const b = JSON.parse(opts.body);
      state.releases[1].changelog = b.changelog;
      return { status: 200, ok: true, json: async () => ({ ok: true, release: state.releases[1] }) };
    }
    if (url === '/api/srtp/admin/releases/1.0.2/set-latest') {
      state.latest_version = '1.0.2';
      return { status: 200, ok: true, json: async () => ({ ok: true, latest_version: '1.0.2' }) };
    }
    if (url === '/api/srtp/admin/releases/1.0.2/withdraw') {
      state.releases[1].status = 'withdrawn';
      state.latest_version = '1.1.0';
      return { status: 200, ok: true, json: async () => ({ ok: true, withdrawn: '1.0.2', latest_version: '1.1.0' }) };
    }
    if (url === '/api/srtp/admin/releases/1.0.2/restore') {
      state.releases[1].status = 'published';
      return { status: 200, ok: true, json: async () => ({ ok: true, release: state.releases[1], latest_version: '1.1.0' }) };
    }
    if (url === '/api/srtp/admin/releases/uploads/init') {
      const b = JSON.parse(opts.body);
      return {
        status: 200, ok: true,
        json: async () => ({ ok: true, upload_id: 'u'.repeat(32), chunk_size: 4, chunk_count: Math.ceil(b.total_bytes / 4) }),
      };
    }
    if (url.startsWith('/api/srtp/admin/releases/uploads/' + 'u'.repeat(32) + '/chunks/')) {
      uploadedChunks.push(url.split('/').pop());
      return { status: 200, ok: true, json: async () => ({ ok: true }) };
    }
    if (url === '/api/srtp/admin/releases/uploads/' + 'u'.repeat(32) + '/commit') {
      const b = JSON.parse(opts.body);
      const added = {
        version: '1.2.0', status: 'published', released_at: '2026-12-13T01:00:00Z',
        changelog: b.changelog, filename: 'SRTPVision-1.2.0-win64.zip', bytes: 10, sha256: 'f'.repeat(64),
        exe: { filename: 'SRTPVision-1.2.0-win64.exe', bytes: 6, sha256: 'd'.repeat(64) },
      };
      state.releases.unshift(added);
      state.latest_version = '1.2.0';
      return { status: 200, ok: true, json: async () => ({ ok: true, release: added, latest_version: '1.2.0' }) };
    }
    return { status: 404, ok: false, json: async () => ({ error: 'not found' }) };
  });

  await flush();
  assert.equal(h.ids['admin-content'].hidden, false);
  assert.equal(h.ids['releases-list'].children.length, 2);
  assert.equal(h.ids['audit-section'].hidden, false);

  // Edit historical version 1.0.2 changelog
  const card102 = h.ids['releases-list'].children[1];
  const editBtn = findNodes(card102, n => n.tagName === 'BUTTON' && n.textContent === '编辑说明')[0];
  editBtn.listeners.click();
  const editTextarea = findNodes(card102, n => n.tagName === 'TEXTAREA')[0];
  editTextarea.value = '1.0.2 在线更新后的说明';
  const saveBtn = findNodes(card102, n => n.tagName === 'BUTTON' && n.textContent === '保存说明')[0];
  await saveBtn.listeners.click();
  await flush();
  assert.equal(state.releases[1].changelog, '1.0.2 在线更新后的说明');
  assert.match(h.ids['list-msg'].textContent, /1\.0\.2/);

  // Rollback (set-latest) to 1.0.2
  const card102AfterEdit = h.ids['releases-list'].children[1];
  const setLatestBtn = findNodes(card102AfterEdit, n => n.tagName === 'BUTTON' && n.textContent === '设为最新稳定版')[0];
  await setLatestBtn.listeners.click();
  await flush();
  assert.equal(state.latest_version, '1.0.2');

  // Withdraw 1.0.2 -> automatically falls back to 1.1.0
  const card102Latest = h.ids['releases-list'].children[1];
  const withdrawBtn = findNodes(card102Latest, n => n.tagName === 'BUTTON' && n.textContent === '撤回版本')[0];
  await withdrawBtn.listeners.click();
  await flush();
  assert.equal(state.releases[1].status, 'withdrawn');
  assert.equal(state.latest_version, '1.1.0');

  // Restore withdrawn 1.0.2
  const card102Withdrawn = h.ids['releases-list'].children[1];
  const restoreBtn = findNodes(card102Withdrawn, n => n.tagName === 'BUTTON' && n.textContent === '重新发布')[0];
  await restoreBtn.listeners.click();
  await flush();
  assert.equal(state.releases[1].status, 'published');

  // File selection auto-fills semver from filename + chunked upload publishes 1.2.0
  const fakeBuf = Buffer.from('0123456789');
  h.ids['release-file'].files = [{
    name: 'SRTPVision-1.2.0-win64.zip',
    size: fakeBuf.length,
    slice: (s, e) => fakeBuf.subarray(s, e),
  }];
  h.ids['release-file'].listeners.change();
  assert.equal(h.ids['release-version'].value, '1.2.0');
  h.ids['release-changelog'].value = '1.2.0 新功能说明';

  await h.ids['publish-form'].listeners.submit({ preventDefault() {} });
  await flush();
  assert.deepEqual(uploadedChunks, ['0', '1', '2']);
  assert.equal(state.latest_version, '1.2.0');
  assert.match(h.ids['publish-msg'].textContent, /1\.2\.0 发布成功/);
  assert.equal(h.ids['releases-list'].children.length, 3);

  // 3. pagehide clears rendered DOM
  h.windowListeners.pagehide();
  assert.equal(h.ids['admin-content'].hidden, true);
  assert.equal(h.ids['releases-list'].children.length, 0);

  console.log('PASS: srtp-releases-admin frontend auth, chunked upload, changelog edit, rollback, withdraw, restore & pagehide cleanup');
}

main().catch(err => { console.error(err); process.exitCode = 1; });
