'use strict';

const el = id => document.getElementById(id);
const form = el('selection-form');
const status = el('catalog-status');
const result = el('submission-result');
const retry = el('retry-catalog');
const submit = el('queue-training');
const submittedLink = el('submitted-link');
const conditionNames = {yes: '戴眼镜', no: '不戴眼镜'};
const labelNames = {READING: '读谱', TARGET: '目标'};
const splits = {train: '训练', validation: '验证', test: '测试'};
const contextFields = ['feature_version', 'min_open', 'model_sha256'];
const pageSize = 50;
const day = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit'
});
const timestamp = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short'
});
let rows = [];
let filtered = [];
let selected = new Map();
let page = 0;
let request = null;
let sending = false;
let submitted = false;

function text(tag, value) {
  const item = document.createElement(tag);
  item.textContent = value;
  return item;
}

function option(value, label) {
  const item = text('option', label);
  item.value = value;
  return item;
}

function addCells(tr, values) {
  for (const value of values) tr.append(text('td', value));
}

function setSplit(row, split) {
  if (split) selected.set(row, split);
  else selected.delete(row);
}

function filterRows() {
  const condition = el('filter-condition').value;
  const collector = el('filter-collector').value.trim().toLowerCase();
  const date = el('filter-date').value;
  const position = el('filter-position').value;
  filtered = rows.filter(row =>
    (!condition || row.profile.glasses === condition) &&
    (!collector || row.collectorSearch.includes(collector)) &&
    (!date || row.day === date) &&
    (!position || row.positions.includes(position.slice(1)))
  );
  page = 0;
  renderRows();
  updateSummary();
}

function renderRows() {
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  el('previous-page').disabled = page === 0;
  el('next-page').disabled = page + 1 >= pages;
  el('page-number').textContent = `第 ${page + 1} / ${pages} 页`;
  const table = el('batch-rows');
  table.replaceChildren();
  for (const row of filtered.slice(page * pageSize, (page + 1) * pageSize)) {
    const tr = document.createElement('tr');
    const cell = document.createElement('td');
    const choice = document.createElement('select');
    choice.setAttribute('aria-label', `划分提交包 ${row.id}`);
    choice.append(option('', '未选'), ...Object.entries(splits).map(([key, label]) => option(key, label)));
    choice.value = selected.get(row) || '';
    choice.addEventListener('change', () => {
      setSplit(row, choice.value);
      selectionChanged();
    });
    cell.append(choice);
    tr.append(cell);
    const partTag = Number.isSafeInteger(row.part_count) && row.part_count > 1 ? `（${row.part_count}分包）` : '';
    addCells(tr, [
      `${row.batch_count} 批${partTag} / 读谱 ${row.reading_frames} / 目标 ${row.target_frames}`,
      row.notes || '无备注', conditionNames[row.profile.glasses] || '未说明',
      row.collector, row.positions.filter(Boolean).join('、') || '未标注', row.displayTime, row.id.slice(0, 8)
    ]);
    tr.lastElementChild.title = row.id;
    table.append(tr);
  }
}

function inspectSelection(policy) {
  const totals = Object.fromEntries(Object.keys(splits).map(key => [key, {batches: 0, READING: 0, TARGET: 0}]));
  const positions = {READING: new Set(), TARGET: new Set()};
  const ids = new Set();
  const units = new Map();
  const problems = new Set();
  const batches = [...selected].flatMap(([group, split]) => group.rows.map(row => [row, split]));
  const first = batches[0]?.[0];
  for (const [row, split] of batches) {
    totals[split].batches += 1;
    totals[split][row.label] += row.count;
    if (split === 'train') positions[row.label].add(row.score_position || '未标注');
    if (ids.has(row.batch_id)) problems.add('同一批次重复出现，请保留其中一项。');
    ids.add(row.batch_id);
    if (!Object.hasOwn(conditionNames, row.profile.glasses)) problems.add('未说明眼镜条件的批次不可加入联合训练。');
    if (first.profile.glasses !== row.profile.glasses) problems.add('戴眼镜和不戴眼镜的批次须分别提交。');
    if (contextFields.some(field => row.context[field] == null || row.context[field] !== first.context[field])) {
      problems.add('所选批次的 MediaPipe 模型、特征版本或睁眼阈值不兼容。');
    }
    const unit = policy === 'participant' ? row.participant
      : row.participant + '|' + (row.session || 'legacy-library:' + row.library_key);
    if (units.has(unit) && units.get(unit) !== split) {
      problems.add(policy === 'participant' ? '同一参与者只能分到一个集合。' : '同一采集会话只能分到一个集合。无会话记录的旧批次按整库隔离。');
    }
    units.set(unit, split);
  }
  if (batches.length > 10000) problems.add('单次最多提交 10000 个批次。');
  if (totals.train.READING < 30 || totals.train.TARGET < 30) problems.add('训练集的读谱帧和目标帧各需至少 30 帧。');
  return {totals, positions, problems};
}

function updateSummary() {
  const {totals, positions, problems} = inspectSelection(el('split-policy').value);
  const visibleSelected = filtered.filter(row => selected.has(row)).length;
  const hidden = selected.size - visibleSelected;
  el('batch-count').textContent = `符合筛选 ${filtered.length} 个提交包，共选中 ${selected.size} 个提交包`
    + (hidden ? `，其中 ${hidden} 个提交包在当前筛选范围外。` : '。');
  el('apply-bulk').disabled = filtered.length === 0;
  el('clear-selection').disabled = selected.size === 0;
  const summary = el('split-summary');
  summary.replaceChildren();
  for (const [key, label] of Object.entries(splits)) {
    const tr = document.createElement('tr');
    const {batches, READING, TARGET} = totals[key];
    addCells(tr, [label, batches, READING, TARGET]);
    summary.append(tr);
  }
  const coverage = el('position-summary');
  coverage.hidden = !totals.train.batches;
  coverage.textContent = '训练集谱面位置　' + Object.keys(labelNames).map(label => {
    const values = [...positions[label]].sort();
    const list = values.slice(0, 6).join('、') || '无';
    return `${labelNames[label]} ${list}${values.length > 6 ? `等 ${values.length} 个` : ''}`;
  }).join('　');
  const check = el('selection-check');
  check.classList.toggle('error', selected.size > 0 && problems.size > 0);
  const missingHoldout = ['validation', 'test'].filter(key => !totals[key].READING || !totals[key].TARGET);
  check.textContent = !selected.size ? '请先选择提交包并分配用途。'
    : problems.size ? [...problems].join(' ')
    : missingHoldout.length ? `${missingHoldout.map(key => splits[key]).join('和')}集未覆盖两类样本，仍可提交。`
    : '已通过提交前检查。';
  submit.disabled = form.hidden || sending || submitted || problems.size > 0 || !el('training-name').value.trim();
}

function selectionChanged() {
  if (!sending) {
    submitted = false;
    result.textContent = '';
    submittedLink.hidden = true;
  }
  updateSummary();
}

function deny(code) {
  form.hidden = true;
  rows = [];
  filtered = [];
  selected.clear();
  el('batch-rows').replaceChildren();
  el('filter-position').replaceChildren(option('', '全部'));
  el('warnings-list').replaceChildren();
  el('catalog-warnings').hidden = true;
  el('training-name').value = '';
  result.textContent = '';
  submittedLink.hidden = true;
  status.textContent = code === 401 ? '请在账号中心登录管理员账号。' : '仅管理员可以选择云端提交包并训练。';
  retry.hidden = true;
}

async function loadCatalog() {
  if (request) return;
  const controller = new AbortController();
  request = controller;
  retry.hidden = true;
  status.textContent = '正在检查权限并加载提交包…';
  try {
    const response = await fetch('/api/srtp/training/catalog', {cache: 'no-store', signal: controller.signal});
    if (request !== controller) return;
    if (response.status === 401 || response.status === 403) return deny(response.status);
    if (!response.ok) {
      throw new Error(response.status === 409 ? '服务器正在处理其他训练请求，请稍后重试。' : '暂时无法加载云端提交包，请重试。');
    }
    const data = await response.json();
    if (request !== controller) return;
    if (!Array.isArray(data.submissions)) throw new Error('服务器尚不支持按提交包选集，请联系管理员更新。');
    rows = data.submissions.map(row => {
      const date = new Date(row.received_at);
      const collector = row.collector_name || row.profile.person || '未记录';
      return {
        ...row, collector,
        positions: [...new Set(row.rows.map(batch => batch.score_position || ''))],
        collectorSearch: `${collector} ${row.profile.account_id ?? ''}`.toLowerCase(),
        day: Number.isNaN(+date) ? '' : day.format(date),
        displayTime: Number.isNaN(+date) ? '未记录' : timestamp.format(date)
      };
    }).sort((a, b) => Date.parse(b.received_at) - Date.parse(a.received_at));
    const positions = [...new Set(rows.flatMap(row => row.positions))].sort();
    el('filter-position').replaceChildren(option('', '全部'), ...positions.map(value => option(':' + value, value || '未标注')));
    const warnings = data.warnings || [];
    el('warnings-list').replaceChildren(...warnings.map(warning => text('li', warning)));
    el('catalog-warnings').hidden = !warnings.length;
    status.textContent = rows.length ? '' : '暂无可用的云端提交包。';
    form.hidden = false;
    filterRows();
  } catch (error) {
    if (request === controller) {
      status.textContent = error.message || '暂时无法加载云端提交包。';
      retry.hidden = false;
    }
  } finally {
    if (request === controller) request = null;
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  updateSummary();
  if (submit.disabled) return;
  const payload = {
    name: el('training-name').value.trim(),
    split_policy: el('split-policy').value,
    scheme: el('feature-scheme').value,
    common_only: el('common-only').checked,
    submission_entries: [...selected].map(([{id, sha256}, split]) => ({submission_id: id, sha256, split}))
  };
  const controller = new AbortController();
  request = controller;
  sending = true;
  result.textContent = '正在提交…';
  updateSummary();
  try {
    const response = await fetch('/api/srtp/training/jobs', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload), signal: controller.signal
    });
    if (request !== controller) return;
    if (response.status === 401 || response.status === 403) return deny(response.status);
    if (response.status === 202) {
      submitted = true;
      result.textContent = '已加入云端训练队列。';
      submittedLink.hidden = false;
    } else if (response.status >= 500) {
      throw new Error('训练提交结果未确认');
    } else {
      const data = await response.json().catch(() => ({}));
      result.textContent = data.error || '提交未成功，请检查选集后重试。';
    }
  } catch {
    if (request !== controller) return;
    submitted = true;
    result.textContent = '未能确认是否提交成功，请先查看训练任务再重试。';
    submittedLink.hidden = false;
  } finally {
    if (request === controller) {
      request = null;
      sending = false;
      updateSummary();
    }
  }
});

for (const id of ['filter-condition', 'filter-collector', 'filter-date', 'filter-position']) {
  el(id).addEventListener('input', filterRows);
}
for (const id of ['training-name', 'split-policy', 'feature-scheme', 'common-only']) {
  el(id).addEventListener('input', selectionChanged);
}
el('apply-bulk').addEventListener('click', () => {
  const split = el('bulk-split').value;
  for (const row of filtered) setSplit(row, split);
  renderRows();
  selectionChanged();
});
el('clear-selection').addEventListener('click', () => {
  selected.clear();
  renderRows();
  selectionChanged();
});
el('previous-page').addEventListener('click', () => { page -= 1; renderRows(); });
el('next-page').addEventListener('click', () => { page += 1; renderRows(); });
retry.addEventListener('click', loadCatalog);
window.addEventListener('pagehide', () => {
  request?.abort();
  request = null;
  sending = false;
  submitted = false;
  deny(401);
});
window.addEventListener('pageshow', event => { if (event.persisted) loadCatalog(); });
loadCatalog();
