'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element(tag) {
  return {
    tag, children: [], dataset: {}, events: {}, hidden: false, textContent: '',
    addEventListener(name, handler) { this.events[name] = handler; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; }
  };
}

async function main() {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  el('training-content').hidden = true;
  const document = {...element('document'), visibilityState: 'visible', getElementById: el, createElement: element};
  const window = element('window');
  const id = 'a'.repeat(32);
  const job = {id, name: '测试 <script>', created_at: '2026-11-29T05:00:00Z',
    status: 'running', request: {scheme:'B'}};
  const published = [{id, glasses:'yes', name:'旧模型', published_at:'2026-11-29T05:02:00Z'}];
  let jobsStatus = 403, scheduled = null, requests = [];
  const context = vm.createContext({document, window, AbortController,
    setTimeout(callback, delay) {
      assert.equal(delay, 3000);
      scheduled = callback;
      return 1;
    },
    clearTimeout() { scheduled = null; },
    fetch: async route => {
      requests.push(route);
      return route.includes('/jobs')
        ? {status:jobsStatus, ok:jobsStatus === 200, json:async () => ({jobs:[job]})}
        : {status:200, ok:true, json:async () => ({models:published})};
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'site', 'srtp-training.js'), 'utf8'), context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(el('training-content').hidden, true);
  assert.match(el('training-status').textContent, /仅管理员/);
  assert.deepEqual(requests, ['/api/srtp/training/jobs']);
  jobsStatus = 200;
  await vm.runInContext('refresh()', context);
  assert.equal(el('training-content').hidden, false);
  assert.ok(scheduled);
  const details = el('jobs').children[0];
  details.open = true;
  assert.match(details.children[0].textContent, /<script>/);
  assert.match(details.children[1].textContent, /13:00 北京时间/);
  assert.equal(el('releases').children[0].children[1].textContent, '旧模型');
  assert.equal(el('releases').children[1].children[1].textContent, '暂无发布模型');
  job.status = 'succeeded';
  job.result = {glasses:'yes', evaluation:{splits:{
    validation:{frames:10, accuracy_including_unknown:.9, unknown_frames:1}, test:{frames:0}
  }}};
  await scheduled();
  assert.equal(scheduled, null);
  assert.equal(el('jobs').children[0].open, true);
  assert.ok(el('jobs').children[0].children.some(item => item.textContent.includes('90.0%')));
  assert.ok(el('jobs').children[0].children.some(item => item.textContent.includes('测试集：无留出数据')));
  window.events.pagehide();
  assert.equal(el('jobs').children.length, 0);
  jobsStatus = 401;
  window.events.pageshow({persisted:true});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(el('training-status').textContent, /登录/);
  console.log('PASS: admin gate, Beijing timestamps, live job refresh, evaluation and published-model status');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
