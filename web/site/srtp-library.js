'use strict';

const element = id => document.getElementById(id);
const list = element('library-list');
const result = element('library-result');
const content = element('library-content');
const status = element('library-status');
const previous = element('previous');
const next = element('next');
const search = element('search');
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short'
});
const archiveNames = {with_glasses: '戴眼镜', without_glasses: '不戴眼镜'};
let offset = 0, limit = 50, total = 0, busy = false, filter = new URLSearchParams();
let visible = true, requestVersion = 0;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function submissionCard(row) {
  const card = node('article', '', 'submission');
  const header = node('div', '', 'submission-head');
  header.append(node('h2', (row.nickname || '未记录昵称') + ' · 账号 ' + row.uploader_id));
  if (typeof row.id === 'string' && /^[a-f0-9]{32}$/.test(row.id)) {
    const partCount = Number.isSafeInteger(row.part_count) && row.part_count > 1 ? row.part_count : 1;
    if (partCount <= 1) {
      const download = node('a', '下载 ZIP');
      download.href = '/api/srtp/submissions/' + row.id + '/download';
      download.setAttribute('aria-label', '下载 ' + (row.nickname || row.uploader_id) + ' 的提交 ZIP');
      header.append(download);
    } else {
      const links = node('span', '', 'part-links');
      for (let i = 1; i <= partCount; i++) {
        const download = node('a', '分包 ' + i);
        download.href = '/api/srtp/submissions/' + row.id + '/parts/' + i + '/download';
        download.setAttribute('aria-label', '下载 ' + (row.nickname || row.uploader_id) + ' 的第 ' + i + ' 个分包');
        links.append(download);
      }
      header.append(links);
    }
  }
  const date = new Date(row.received_at);
  const received = Number.isFinite(date.getTime()) ? timeFormat.format(date) + ' 北京时间' : '时间未知';
  const size = Math.max(1, Math.ceil(row.bytes / 1024)).toLocaleString('zh-CN') + ' KiB';
  const partMeta = Number.isSafeInteger(row.part_count) && row.part_count > 1 ? [row.part_count + ' 个分包'] : [];
  card.append(header, node('p', [
    archiveNames[row.archive_id] || '其他条件', row.batch_count + ' 批', row.frames + ' 帧', ...partMeta, size, received
  ].join(' · '), 'metadata'));
  if (row.notes) card.append(node('p', row.notes, 'notes'));
  return card;
}

function updateButtons() {
  search.disabled = busy;
  previous.disabled = busy || offset <= 0;
  next.disabled = busy || offset + limit >= total;
}

async function loadPage(target = 0) {
  if (busy || !visible) return;
  const request = ++requestVersion;
  busy = true;
  updateButtons();
  result.textContent = '正在查询…';
  list.replaceChildren();
  const query = new URLSearchParams(filter);
  query.set('offset', target);
  try {
    const response = await fetch('/api/srtp/library?' + query, {cache: 'no-store'});
    if (request !== requestVersion) return;
    if (response.status === 401 || response.status === 403) {
      content.hidden = true;
      status.hidden = false;
      status.textContent = response.status === 401 ? '请在账号中心登录管理员账号。' : '云端资料库仅管理员可用。';
      return;
    }
    if (!response.ok) throw new Error('查询失败');
    const data = await response.json();
    if (request !== requestVersion) return;
    if (!Array.isArray(data.submissions) || !Number.isSafeInteger(data.total)
        || !Number.isSafeInteger(data.offset) || !Number.isSafeInteger(data.limit) || data.limit < 1) {
      throw new Error('查询结果格式错误');
    }
    offset = data.offset;
    limit = data.limit;
    total = data.total;
    content.hidden = false;
    status.hidden = true;
    list.replaceChildren(...data.submissions.map(submissionCard));
    result.textContent = data.submissions.length
      ? '第 ' + (offset + 1) + '–' + (offset + data.submissions.length) + ' 条，共 ' + total + ' 条提交'
      : total > 0 ? '此页暂无提交，请返回上一页。' : '没有符合条件的提交。';
  } catch {
    if (request === requestVersion) {
      if (content.hidden) {
        status.textContent = '暂时无法访问资料库，请刷新页面重试。';
      } else {
        result.textContent = '查询失败，请重试。';
      }
    }
  } finally {
    if (request === requestVersion) {
      busy = false;
      updateButtons();
    }
  }
}

element('library-filter').addEventListener('submit', event => {
  event.preventDefault();
  if (busy) return;
  filter = new URLSearchParams();
  const archive = element('archive').value;
  const collector = element('collector').value.trim();
  if (archive) filter.set('archive_id', archive);
  if (collector) filter.set('collector', collector);
  void loadPage();
});
previous.addEventListener('click', () => void loadPage(Math.max(0, offset - limit)));
next.addEventListener('click', () => void loadPage(offset + limit));
window.addEventListener('pagehide', () => {
  visible = false;
  ++requestVersion;
  busy = false;
  list.replaceChildren();
  content.hidden = true;
  status.hidden = false;
  status.textContent = '正在检查管理员权限…';
});
window.addEventListener('pageshow', event => {
  visible = true;
  if (event.persisted) void loadPage(offset);
});
void loadPage();
