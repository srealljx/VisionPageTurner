'use strict';

const el = id => document.getElementById(id);
const statusEl = el('downloads-status');
const contentEl = el('downloads-content');
const latestEl = el('latest-release');
const historySection = el('history-section');
const historyList = el('history-list');
const manageLink = el('manage-releases-link');
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short'
});
const SEMVER_RE = /^\d+\.\d+\.\d+$/;
let visible = true, requestVersion = 0;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function formatSize(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + ' MiB';
  return Math.max(1, Math.ceil(n / 1024)).toLocaleString('zh-CN') + ' KiB';
}

function formatTime(raw) {
  const date = new Date(raw);
  return Number.isFinite(date.getTime()) ? timeFormat.format(date) + ' 北京时间' : '发布时间未知';
}

function releaseCard(appName, rel, isLatest) {
  const card = node('article', '', isLatest ? 'release-card latest' : 'release-card');
  const head = node('div', '', 'release-head');
  const title = node('h2', `${appName} v${rel.version}`);
  if (isLatest) title.append(node('span', '最新稳定版', 'release-badge'));
  head.append(title);
  const base = '/api/srtp/releases/' + rel.version;
  const meta = node('p', formatTime(rel.released_at) + ' · ' + (rel.min_os || 'Windows 64 位'), 'release-meta');
  const options = node('div', '', 'download-options');
  const hashes = node('details', '', 'hashes');
  hashes.append(node('summary', '查看 SHA-256 校验值'));
  function option(label, description, file, suffix, type) {
    const box = node('div', '', 'download-option');
    const link = node('a', label, 'button-link');
    link.href = base + suffix;
    link.setAttribute('aria-label', label + ' · ' + appName + ' v' + rel.version);
    box.append(link, node('strong', type + ' · ' + formatSize(file.bytes)), node('p', description));
    options.append(box);
    hashes.append(node('p', type + ' · ' + (file.sha256 || '未提供'), 'release-sha'));
  }
  option('下载完整包（推荐）', '含软件本体、使用说明、手机遥控、联合训练与离线回放指南，以及第三方许可。解压后运行。', rel, '/download', 'ZIP');
  if (rel.exe) {
    option('仅下载软件本体', '与完整包内的程序相同，无需解压或安装 Python。不含使用说明等附带文件。', rel.exe, '/exe', 'EXE');
  }
  card.append(head, meta, options, hashes);
  if (rel.changelog) {
    if (isLatest) {
      card.append(node('h3', '本版更新说明'), node('p', rel.changelog, 'release-changelog'));
    } else {
      const details = document.createElement('details');
      details.append(node('summary', '查看更新日志'), node('p', rel.changelog, 'release-changelog'));
      card.append(details);
    }
  }
  return card;
}

async function loadReleases() {
  if (!visible) return;
  const reqId = ++requestVersion;
  statusEl.hidden = false;
  statusEl.textContent = '正在加载软件发布信息…';
  contentEl.hidden = true;
  latestEl.replaceChildren();
  historyList.replaceChildren();
  historySection.hidden = true;
  try {
    const response = await fetch('/api/srtp/releases', { cache: 'no-store' });
    if (reqId !== requestVersion) return;
    if (response.status === 401 || response.status === 403) {
      statusEl.textContent = response.status === 401
        ? '请在账号中心登录 SRTP 账号。'
        : '软件下载仅限 SRTP 成员（staff / admin）访问。';
      return;
    }
    if (!response.ok) throw new Error('加载失败');
    const data = await response.json();
    if (reqId !== requestVersion) return;
    if (manageLink) manageLink.hidden = !data.can_manage;
    if (!Array.isArray(data.releases)) throw new Error('发布列表格式错误');
    const appName = data.app_name || 'SRTPVision';
    const list = data.releases.filter(r => r && SEMVER_RE.test(r.version || ''));
    if (!list.length) {
      statusEl.textContent = '暂无可用版本，请等待管理员发布。';
      return;
    }
    const latestVer = data.latest_version || list[0].version;
    const latest = list.find(r => r.version === latestVer) || list[0];
    const history = list.filter(r => r.version !== latest.version);
    latestEl.replaceChildren(releaseCard(appName, latest, true));
    if (history.length) {
      historyList.replaceChildren(...history.map(r => releaseCard(appName, r, false)));
      historySection.hidden = false;
    }
    statusEl.hidden = true;
    contentEl.hidden = false;
  } catch {
    if (reqId === requestVersion) {
      statusEl.textContent = '暂时无法获取软件发布信息，请稍后刷新重试。';
    }
  }
}

window.addEventListener('pagehide', () => {
  visible = false;
  ++requestVersion;
  latestEl.replaceChildren();
  historyList.replaceChildren();
  contentEl.hidden = true;
  if (manageLink) manageLink.hidden = true;
  statusEl.hidden = false;
  statusEl.textContent = '正在检查 SRTP 访问权限与最新版本…';
});
window.addEventListener('pageshow', event => {
  visible = true;
  if (event.persisted) void loadReleases();
});
void loadReleases();
