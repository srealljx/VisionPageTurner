'use strict';

const el = id => document.getElementById(id);
const content = el('training-content');
const status = el('training-status');
const result = el('training-result');
const jobsList = el('jobs');
const releasesList = el('releases');
const refreshButton = el('refresh-training');
const conditions = {yes: '戴眼镜', no: '不戴眼镜'};
const states = {queued: '排队中', running: '训练中', succeeded: '已完成', failed: '失败'};
const beijing = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short'
});
let active = false;
let timer = null;
let request = null;

function text(tag, value, className) {
  const item = document.createElement(tag);
  item.textContent = value;
  if (className) item.className = className;
  return item;
}

function date(value) {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? beijing.format(parsed) + ' 北京时间' : '时间未知';
}

function splitSummary(name, split) {
  if (!split || !split.frames) return name + '：无留出数据';
  const accuracy = Number.isFinite(split.accuracy_including_unknown)
    ? (100 * split.accuracy_including_unknown).toFixed(1) + '%' : '未计算';
  return name + '：' + split.frames + ' 帧 · 正确率 ' + accuracy + ' · UNKNOWN ' + (split.unknown_frames ?? '—') + ' 帧';
}

function render(jobs, models) {
  const expanded = new Set(Array.from(jobsList.children).filter(job => job.open).map(job => job.dataset.id));
  const published = new Set(models.map(model => model.id));
  const releases = Object.entries(conditions).map(([key, label]) => {
    const model = models.find(item => item.glasses === key);
    const card = text('article', '', 'release');
    card.append(text('h3', label), text('p', model ? model.name : '暂无发布模型'));
    if (model) card.append(text('p', date(model.published_at) + ' · ' + model.id.slice(0, 8), 'metadata'));
    return card;
  });
  const cards = jobs.map(job => {
    const details = text('details', '', 'job');
    details.dataset.id = job.id;
    details.open = expanded.has(job.id);
    const heading = text('summary', job.name + ' · ');
    heading.append(text('span', states[job.status] || '状态未知', 'job-state'));
    details.append(heading, text('p', [
      date(job.created_at), conditions[job.result?.glasses] || '',
      job.request?.scheme ? '方案 ' + job.request.scheme : '',
      published.has(job.id) ? '当前已发布' : '',
      job.id.slice(0, 8)
    ].filter(Boolean).join(' · '), 'metadata'));
    if (job.error) details.append(text('p', '失败原因：' + job.error));
    if (job.result) {
      const selection = job.result.selection;
      if (selection) details.append(text('p', '训练帧：读谱 ' + selection.eligible_reading + ' · 目标 ' + selection.eligible_target));
      const splits = job.result.evaluation?.splits;
      details.append(text('p', splitSummary('验证集', splits?.validation)),
        text('p', splitSummary('测试集', splits?.test)));
    }
    return details;
  });
  releasesList.replaceChildren(...releases);
  jobsList.replaceChildren(...cards);
  content.hidden = false;
  status.hidden = true;
  result.textContent = jobs.length
    ? '显示最近 ' + jobs.length + ' 项。' + (active ? '进行中的任务每 3 秒刷新。' : '')
    : '暂无训练任务。';
}

function clearView(message) {
  active = false;
  content.hidden = true;
  jobsList.replaceChildren();
  releasesList.replaceChildren();
  status.hidden = false;
  status.textContent = message;
}

function stopRefresh() {
  clearTimeout(timer);
  timer = null;
  if (request) request.abort();
  request = null;
}

async function refresh() {
  if (request || document.visibilityState === 'hidden') return;
  clearTimeout(timer);
  timer = null;
  const controller = new AbortController();
  request = controller;
  refreshButton.disabled = true;
  try {
    const options = {cache: 'no-store', signal: controller.signal};
    const jobsResponse = await fetch('/api/srtp/training/jobs', options);
    if (request !== controller) return;
    if (jobsResponse.status === 401 || jobsResponse.status === 403) {
      clearView(jobsResponse.status === 401 ? '请在账号中心登录管理员账号。' : '训练与模型仅管理员可查看。');
      return;
    }
    if (!jobsResponse.ok) throw new Error('训练任务查询失败');
    const jobsData = await jobsResponse.json();
    const modelsResponse = await fetch('/api/srtp/models', options);
    if (request !== controller) return;
    if (modelsResponse.status === 401 || modelsResponse.status === 403) {
      clearView('登录已失效或权限已变更，请返回账号中心。');
      return;
    }
    if (!modelsResponse.ok) throw new Error('发布模型查询失败');
    const modelsData = await modelsResponse.json();
    if (request !== controller) return;
    if (!Array.isArray(jobsData.jobs) || !Array.isArray(modelsData.models)) throw new Error('数据格式错误');
    active = jobsData.jobs.some(job => job.status === 'queued' || job.status === 'running');
    render(jobsData.jobs, modelsData.models);
  } catch {
    if (request !== controller) return;
    if (content.hidden) status.textContent = '暂时无法加载，请刷新页面重试。';
    else result.textContent = '刷新失败，下方为上次读取的结果。';
  } finally {
    if (request === controller) {
      request = null;
      refreshButton.disabled = false;
      if (active && document.visibilityState !== 'hidden') timer = setTimeout(refresh, 3000);
    }
  }
}

refreshButton.addEventListener('click', refresh);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') stopRefresh();
  else void refresh();
});
window.addEventListener('pagehide', () => {
  stopRefresh();
  clearView('正在检查管理员权限…');
});
window.addEventListener('pageshow', event => {
  if (event.persisted) void refresh();
});
void refresh();
