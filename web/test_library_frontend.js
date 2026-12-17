'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = fs.readFileSync(path.join(__dirname, 'site', 'srtp-library.js'), 'utf8');

function element(tag) {
  return {tag, children: [], events: {}, hidden: false, value: '',
    addEventListener(name, handler) { this.events[name] = handler; },
    setAttribute() {}, append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; }};
}

async function main() {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  el('library-content').hidden = true;
  const row = {id: 'a'.repeat(32), nickname: '<img src=x>', uploader_id: 1,
    archive_id: 'with_glasses', batch_count: 2, frames: 180, bytes: 1024,
    received_at: '2026-11-28T05:00:00Z', notes: '<script>test</script>'};
  let statusCode = 403, calls = [];
  const window = element('window');
  const context = vm.createContext({document: {getElementById: el, createElement: element},
    window, URLSearchParams, fetch: async url => {
      calls.push(url);
      const offset = Number(new URL(url, 'https://example.test').searchParams.get('offset'));
      return {status: statusCode, ok: statusCode === 200,
        json: async () => ({submissions:[row], offset, limit:50, total:51})};
    }});
  vm.runInContext(script, context);
  const settled = () => new Promise(resolve => setImmediate(resolve));
  await settled();
  assert.equal(el('library-content').hidden, true);
  assert.equal(el('library-list').children.length,0);
  assert.match(el('library-status').textContent,/管理员/);
  statusCode = 200;
  await vm.runInContext('loadPage()', context);
  assert.equal(el('library-content').hidden, false);
  const [header, metadata, notes] = el('library-list').children[0].children;
  assert.match(header.children[0].textContent,/<img src=x>/);
  assert.equal(header.children[1].href,'/api/srtp/submissions/'+row.id+'/download');
  assert.match(metadata.textContent,/13:00 北京时间/);
  assert.equal(notes.textContent,'<script>test</script>');
  el('archive').value = 'with_glasses';
  el('collector').value = '测试 A';
  el('library-filter').events.submit({preventDefault(){}});
  await settled();
  el('next').events.click();
  await settled();
  const params = new URL(calls.at(-1), 'https://example.test').searchParams;
  assert.equal(params.get('offset'),'50');
  assert.equal(params.get('archive_id'),'with_glasses');
  assert.equal(params.get('collector'),'测试 A');
  assert.equal(el('next').disabled,true);
  window.events.pagehide();
  assert.equal(el('library-list').children.length,0);
  statusCode = 401;
  window.events.pageshow({persisted:true});
  await settled();
  assert.equal(el('library-content').hidden,true);
  assert.match(el('library-status').textContent,/登录/);
  console.log('PASS: admin gating, safe text rendering, filters and pagination, ZIP link and session recheck');
}
main().catch(error => {console.error(error); process.exitCode = 1;});
