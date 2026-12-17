'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element() {
  return {
    children: [], events: {}, value: '', hidden: false, textContent: '',
    classList: {toggle() {}},
    get lastElementChild() { return this.children.at(-1); },
    addEventListener(name, handler) { this.events[name] = handler; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; this.value = ''; },
    setAttribute() {}
  };
}

async function main() {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  const base = {
    context: {feature_version: 1, min_open: 0.12, model_sha256: 'mock'},
    count: 35, captured_at: '2026-11-29T18:30:00Z', library_key: 'library',
    fingerprint: 'mock', collector_name: '李同学', participant: 'account6', session: 'session6'
  };
  const rows = [
    {...base, batch_id: 'reading1', label: 'READING', score_position: '<谱面左侧>', profile: {account_id: '6', glasses: 'yes'}},
    {...base, batch_id: 'target01', label: 'TARGET', score_position: '谱面右侧', profile: {account_id: '6', glasses: 'yes'}},
    {...base, batch_id: 'reading2', label: 'READING', profile: {account_id: '7', glasses: 'no'},
      collector_name: '徐同学', participant: 'account7'}
  ];
  const submissions = rows.map((row,i) => ({id: String(i+1).repeat(32), sha256: 'a'.repeat(64),
    received_at: row.captured_at, notes: '提交备注', profile: row.profile,
    collector_name: row.collector_name, batch_count: 1,
    reading_frames: row.label==='READING'?row.count:0, target_frames: row.label==='TARGET'?row.count:0,
    rows: [row]}));
  submissions[0].rows.push({...rows[0],batch_id:'extra-reading',score_position:'包内另一个位置'});
  submissions[0].batch_count=2;submissions[0].reading_frames=70;
  el('selection-form').hidden = true;
  el('split-policy').value = 'session';
  el('feature-scheme').value = 'B';
  el('common-only').checked = false;
  el('bulk-split').value = 'train';
  const window = element();
  let catalogStatus = 403;
  const posts = [];
  const context = vm.createContext({
    document: {getElementById: el, createElement: element}, window, AbortController,
    fetch: async (route, options) => {
      if (route === '/api/srtp/training/catalog') {
        return {status: catalogStatus, ok: catalogStatus === 200, json: async () => ({rows, submissions, warnings: []})};
      }
      assert.equal(route, '/api/srtp/training/jobs');
      posts.push(JSON.parse(options.body));
      return {status: 202};
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'site', 'srtp-selection.js'), 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(el('selection-form').hidden, true);
  assert.match(el('catalog-status').textContent, /仅管理员/);
  catalogStatus = 200;
  await vm.runInContext('loadCatalog()', context);
  assert.equal(el('selection-form').hidden, false);

  const set = (id, value, event = 'input') => { el(id).value = value; el(id).events[event](); };
  set('filter-condition', 'yes');
  set('filter-collector', '李同学');
  set('filter-date', '2026-11-30');
  set('filter-position', ':<谱面左侧>');
  assert.equal(el('batch-rows').children.length, 1);
  assert.equal(el('batch-rows').children[0].children[5].textContent, '<谱面左侧>、包内另一个位置');
  el('apply-bulk').events.click();
  set('filter-position', ':谱面右侧');
  const target = el('batch-rows').children[0].children[0].children[0];
  target.value = 'test';
  target.events.change();
  assert.match(el('selection-check').textContent, /同一采集会话/);
  assert.match(el('batch-count').textContent, /1 个提交包在当前筛选范围外/);
  target.value = 'train';
  target.events.change();
  set('training-name', ' 谱面测试 ');
  assert.equal(el('queue-training').disabled, false);
  const submit = () => el('selection-form').events.submit({preventDefault() {}});
  await submit();
  await submit();
  assert.deepEqual(posts, [{
    name: '谱面测试', scheme: 'B', split_policy: 'session', common_only: false,
    submission_entries: submissions.slice(0,2).map(g => ({submission_id:g.id,sha256:g.sha256,split:'train'}))
  }]);
  assert.match(el('submission-result').textContent, /加入云端训练队列/);
  window.events.pagehide();
  assert.equal(el('batch-rows').children.length, 0);
  console.log('PASS: admin gate, combined filters, retained selections, session isolation and queue submission');
}

main().catch(error => { console.error(error); process.exitCode = 1; });
