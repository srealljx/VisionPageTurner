'use strict';

const el = id => document.getElementById(id);
const statusEl = el('admin-status');
const contentEl = el('admin-content');
const publishForm = el('publish-form');
const fileInput = el('release-file');
const versionInput = el('release-version');
const minOsInput = el('release-min-os');
const fileSummaryEl = el('file-summary');
const withExeInput = el('opt-with-exe');
const setLatestInput = el('opt-set-latest');
const changelogInput = el('release-changelog');
const publishBtn = el('publish-btn');
const cancelUploadBtn = el('cancel-upload-btn');
const progressWrap = el('upload-progress-wrap');
const progressBar = el('upload-progress');
const publishMsg = el('publish-msg');
const refreshBtn = el('refresh-btn');
const listMsg = el('list-msg');
const releasesListEl = el('releases-list');
const auditSection = el('audit-section');
const auditListEl = el('audit-list');

const SEMVER_RE = /^\d+\.\d+\.\d+$/;
const ZIP_VER_RE = /^SRTPVision-(\d+\.\d+\.\d+)-win64\.zip$/i;
const SAFE_ZIP_RE = /^[A-Za-z0-9._-]+\.zip$/;
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
});

let visible = true;
let requestSeq = 0;
let currentLatest = null;
let serverChunkSize = 8 * 1024 * 1024;
let maxZipBytes = 512 * 1024 * 1024;
let activeUpload = null;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function setMsg(target, text, cls) {
  target.textContent = text || '';
  target.className = 'msg' + (cls ? ' ' + cls : '');
}

function formatSize(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + ' MiB';
  return Math.max(1, Math.ceil(n / 1024)).toLocaleString('zh-CN') + ' KiB';
}

function formatTime(raw) {
  if (!raw) return '时间未知';
  const date = new Date(raw);
  return Number.isFinite(date.getTime()) ? timeFormat.format(date) + ' 北京时间' : '时间未知';
}

async function sha256Hex(blob) {
  if (typeof crypto === 'undefined' || !crypto.subtle || typeof blob.arrayBuffer !== 'function') {
    return null;
  }
  const buf = await blob.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', buf);
  return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
}

async function postJson(url, payload, signal) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(payload || {}),
    signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ('请求失败（HTTP ' + res.status + '）'));
  return data;
}

function renderAudit(entries) {
  auditListEl.replaceChildren();
  if (!Array.isArray(entries) || !entries.length) {
    auditSection.hidden = true;
    return;
  }
  const labels = {
    publish: '发布版本',
    withdraw: '撤回版本',
    restore: '重新发布',
    'set-latest': '切换最新版',
    'edit-changelog': '编辑说明',
  };
  for (const item of entries) {
    const who = item.actor && item.actor.nickname ? item.actor.nickname : 'admin';
    const act = labels[item.action] || item.action || '操作';
    const ver = item.version ? (' v' + item.version) : '';
    const detail = item.detail ? (' · ' + item.detail) : '';
    auditListEl.append(node('li', `${formatTime(item.at)} · ${who} · ${act}${ver}${detail}`));
  }
  auditSection.hidden = false;
}

function buildReleaseCard(appName, rel, isLatest) {
  const isWithdrawn = rel.status !== 'published';
  const cls = 'rel-card' + (isLatest ? ' latest' : '') + (isWithdrawn ? ' withdrawn' : '');
  const card = node('article', '', cls);

  const head = node('div', '', 'rel-card-head');
  const title = node('h3', `${appName} v${rel.version}`);
  if (isLatest) title.append(node('span', '最新稳定版', 'badge badge-latest'));
  else if (isWithdrawn) title.append(node('span', '已撤回', 'badge badge-withdrawn'));
  else title.append(node('span', '已发布', 'badge badge-published'));
  head.append(title);

  const actions = node('div', '', 'rel-actions');
  const editBtn = node('button', '编辑说明', 'btn-secondary');
  editBtn.type = 'button';
  actions.append(editBtn);

  if (!isWithdrawn && !isLatest) {
    const setLatestBtn = node('button', '设为最新稳定版', 'btn-secondary');
    setLatestBtn.type = 'button';
    setLatestBtn.addEventListener('click', () => void handleSetLatest(rel.version, setLatestBtn));
    actions.append(setLatestBtn);
  }
  if (!isWithdrawn) {
    const withdrawBtn = node('button', '撤回版本', 'danger');
    withdrawBtn.type = 'button';
    withdrawBtn.addEventListener('click', () => void handleWithdraw(rel.version, isLatest, withdrawBtn));
    actions.append(withdrawBtn);
  } else {
    const restoreBtn = node('button', '重新发布', 'btn-secondary');
    restoreBtn.type = 'button';
    restoreBtn.addEventListener('click', () => void handleRestore(rel.version, restoreBtn));
    actions.append(restoreBtn);
  }
  head.append(actions);

  const metaParts = [
    '发布时间：' + formatTime(rel.released_at),
    rel.min_os || 'Windows 10/11 64-bit',
  ];
  if (rel.changelog_updated_at) {
    metaParts.push('说明更新：' + formatTime(rel.changelog_updated_at));
  }
  const meta = node('p', metaParts.join(' · '), 'meta');

  const files = node('div', '');
  files.append(node('p', `ZIP · ${rel.filename} · ${formatSize(rel.bytes)} · SHA-256: ${rel.sha256}`, 'sha'));
  if (rel.exe) {
    files.append(node('p', `EXE · ${rel.exe.filename} · ${formatSize(rel.exe.bytes)} · SHA-256: ${rel.exe.sha256}`, 'sha'));
  }

  const changelogView = node('p', rel.changelog || '（暂无更新说明）', 'changelog-view');

  const editBox = node('div', '', 'edit-box');
  editBox.hidden = true;
  const textarea = document.createElement('textarea');
  textarea.value = rel.changelog || '';
  textarea.maxLength = 16384;
  const editActions = node('div', '', 'rel-actions');
  const saveBtn = node('button', '保存说明');
  saveBtn.type = 'button';
  const cancelBtn = node('button', '取消', 'btn-secondary');
  cancelBtn.type = 'button';
  const editMsg = node('p', '', 'msg');
  editMsg.setAttribute('role', 'status');
  editActions.append(saveBtn, cancelBtn);
  editBox.append(textarea, editActions, editMsg);

  editBtn.addEventListener('click', () => {
    editBox.hidden = !editBox.hidden;
    if (!editBox.hidden) {
      textarea.value = rel.changelog || '';
      setMsg(editMsg, '', '');
    }
  });
  cancelBtn.addEventListener('click', () => {
    editBox.hidden = true;
    setMsg(editMsg, '', '');
  });
  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    setMsg(editMsg, '正在保存更新说明…', '');
    try {
      await postJson('/api/srtp/admin/releases/' + encodeURIComponent(rel.version) + '/changelog', {
        changelog: textarea.value,
      });
      setMsg(listMsg, `已更新 v${rel.version} 的版本说明。`, 'ok');
      const reloaded = await loadAdminReleases();
      if (!reloaded) saveBtn.disabled = false;
    } catch (err) {
      setMsg(editMsg, err.message || '保存失败', 'err');
      saveBtn.disabled = false;
    }
  });

  card.append(head, meta, files, changelogView, editBox);
  return card;
}

async function handleSetLatest(version, btn) {
  const tip = currentLatest
    ? `确认将最新稳定版从 v${currentLatest} 切换（回退）为 v${version}？`
    : `确认将 v${version} 设为最新稳定版？`;
  if (!confirm(tip)) return;
  btn.disabled = true;
  setMsg(listMsg, `正在将 v${version} 设为最新稳定版…`, '');
  try {
    const res = await postJson('/api/srtp/admin/releases/' + encodeURIComponent(version) + '/set-latest', {});
    setMsg(listMsg, `已将最新稳定版切换为 v${res.latest_version}。`, 'ok');
    const reloaded = await loadAdminReleases();
    if (!reloaded) btn.disabled = false;
  } catch (err) {
    setMsg(listMsg, err.message || '切换失败', 'err');
    btn.disabled = false;
  }
}

async function handleWithdraw(version, isLatest, btn) {
  const tip = isLatest
    ? `确认撤回当前最新稳定版 v${version}？撤回后将自动回退到上一个已发布版本（若无则暂无可用版），包文件仍保留在服务器以便恢复。`
    : `确认撤回 v${version}？撤回后下载页将隐藏该版本，包文件仍保留在服务器以便恢复。`;
  if (!confirm(tip)) return;
  btn.disabled = true;
  setMsg(listMsg, `正在撤回 v${version}…`, '');
  try {
    const res = await postJson('/api/srtp/admin/releases/' + encodeURIComponent(version) + '/withdraw', {});
    const suffix = res.latest_version ? `当前最新稳定版为 v${res.latest_version}。` : '当前暂无已发布版本。';
    setMsg(listMsg, `已撤回 v${version}。${suffix}`, 'ok');
    const reloaded = await loadAdminReleases();
    if (!reloaded) btn.disabled = false;
  } catch (err) {
    setMsg(listMsg, err.message || '撤回失败', 'err');
    btn.disabled = false;
  }
}

async function handleRestore(version, btn) {
  if (!confirm(`确认重新发布已撤回的版本 v${version}？服务端将先复核文件哈希完整性。`)) return;
  btn.disabled = true;
  setMsg(listMsg, `正在校验文件并重新发布 v${version}…`, '');
  try {
    const res = await postJson('/api/srtp/admin/releases/' + encodeURIComponent(version) + '/restore', { set_latest: false });
    const suffix = res.latest_version ? `当前最新稳定版仍为 v${res.latest_version}。` : '';
    setMsg(listMsg, `已重新发布 v${version}。${suffix}`, 'ok');
    const reloaded = await loadAdminReleases();
    if (!reloaded) btn.disabled = false;
  } catch (err) {
    setMsg(listMsg, err.message || '重新发布失败', 'err');
    btn.disabled = false;
  }
}

async function loadAdminReleases() {
  if (!visible) return false;
  const reqId = ++requestSeq;
  try {
    const res = await fetch('/api/srtp/admin/releases', { cache: 'no-store' });
    if (reqId !== requestSeq) return false;
    if (res.status === 401 || res.status === 403) {
      contentEl.hidden = true;
      statusEl.hidden = false;
      statusEl.textContent = res.status === 401
        ? '请在账号中心登录管理员账号。'
        : '软件版本管理仅限管理员（admin）访问。';
      return false;
    }
    if (!res.ok) throw new Error('加载失败');
    const data = await res.json();
    if (reqId !== requestSeq) return false;
    if (!Array.isArray(data.releases)) throw new Error('返回数据格式无效');
    serverChunkSize = Number(data.chunk_size) || serverChunkSize;
    maxZipBytes = Number(data.max_zip_bytes) || maxZipBytes;
    currentLatest = data.latest_version || null;
    const appName = data.app_name || 'SRTPVision';

    releasesListEl.replaceChildren();
    if (!data.releases.length) {
      releasesListEl.append(node('p', '暂无版本记录，可在上方上传第一个发布包。', 'meta'));
    } else {
      for (const rel of data.releases) {
        const isLatest = rel.status === 'published' && rel.version === currentLatest;
        releasesListEl.append(buildReleaseCard(appName, rel, isLatest));
      }
    }
    renderAudit(data.audit);
    statusEl.hidden = true;
    contentEl.hidden = false;
    return true;
  } catch {
    if (reqId === requestSeq) {
      statusEl.hidden = false;
      statusEl.textContent = '暂时无法获取软件版本管理信息，请刷新重试。';
    }
    return false;
  }
}

function setUploadingUi(busy) {
  publishBtn.disabled = busy;
  fileInput.disabled = busy;
  versionInput.disabled = busy;
  minOsInput.disabled = busy;
  withExeInput.disabled = busy;
  setLatestInput.disabled = busy;
  changelogInput.disabled = busy;
  cancelUploadBtn.hidden = !busy;
  progressWrap.hidden = !busy;
}

fileInput.addEventListener('change', () => {
  const file = fileInput.files && fileInput.files[0];
  if (!file) {
    fileSummaryEl.textContent = '请选择通过打包脚本生成的版本化 ZIP（如 SRTPVision-1.2.0-win64.zip）。';
    return;
  }
  fileSummaryEl.textContent = `已选文件：${file.name}（${formatSize(file.size)}）`;
  const match = ZIP_VER_RE.exec(file.name);
  if (match && !versionInput.value.trim()) {
    versionInput.value = match[1];
  }
});

cancelUploadBtn.addEventListener('click', async () => {
  if (!activeUpload || activeUpload.committing) return;
  activeUpload.cancelled = true;
  if (activeUpload.controller) activeUpload.controller.abort();
  cancelUploadBtn.disabled = true;
  setMsg(publishMsg, '正在取消上传并清理临时分片…', '');
  if (activeUpload.uploadId) {
    await postJson('/api/srtp/admin/releases/uploads/' + encodeURIComponent(activeUpload.uploadId) + '/cancel', {}).catch(() => {});
  }
});

publishForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (activeUpload) return;

  const file = fileInput.files && fileInput.files[0];
  const version = versionInput.value.trim();
  const minOs = minOsInput.value.trim() || 'Windows 10/11 64-bit';
  const changelog = changelogInput.value;

  if (!file) {
    setMsg(publishMsg, '请先选择要上传的 ZIP 发布包。', 'err');
    return;
  }
  if (!SAFE_ZIP_RE.test(file.name)) {
    setMsg(publishMsg, '文件名仅允许字母、数字、点、横线和下划线，且必须以 .zip 结尾。', 'err');
    return;
  }
  if (!SEMVER_RE.test(version)) {
    setMsg(publishMsg, '版本号必须为 MAJOR.MINOR.PATCH 格式（例如 1.2.0）。', 'err');
    return;
  }
  if (file.size <= 0 || file.size > maxZipBytes) {
    setMsg(publishMsg, `文件大小超出允许范围（最大 ${formatSize(maxZipBytes)}）。`, 'err');
    return;
  }
  const confirmMsg = `确认上传并发布 v${version}（${file.name}，${formatSize(file.size)}）？`
    + (withExeInput.checked ? ' 将自动提取独立 EXE 并计算哈希。' : '')
    + (setLatestInput.checked ? ' 发布后将设为最新稳定版。' : '');
  if (!confirm(confirmMsg)) return;

  const job = { cancelled: false, committing: false, uploadId: null, controller: null };
  activeUpload = job;
  cancelUploadBtn.disabled = false;
  progressBar.value = 0;
  setUploadingUi(true);
  setMsg(publishMsg, '正在初始化上传会话并检查版本冲突…', '');

  try {
    job.controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const initRes = await postJson('/api/srtp/admin/releases/uploads/init', {
      version,
      filename: file.name,
      total_bytes: file.size,
      with_exe: withExeInput.checked,
      set_latest: setLatestInput.checked,
      changelog,
      min_os: minOs,
    }, job.controller ? job.controller.signal : undefined);
    job.uploadId = initRes.upload_id;
    if (job.cancelled) throw new Error('已取消上传');
    const chunkSize = Number(initRes.chunk_size) || serverChunkSize;
    const chunkCount = Number(initRes.chunk_count) || Math.ceil(file.size / chunkSize);

    for (let idx = 0; idx < chunkCount; idx++) {
      if (job.cancelled) throw new Error('已取消上传');
      const start = idx * chunkSize;
      const end = Math.min(file.size, start + chunkSize);
      const slice = file.slice(start, end);
      const chunkHash = await sha256Hex(slice);

      let uploaded = false;
      let lastError = null;
      for (let attempt = 1; attempt <= 3; attempt++) {
        if (job.cancelled) throw new Error('已取消上传');
        const pct = Math.round((idx / chunkCount) * 85);
        progressBar.value = pct;
        setMsg(
          publishMsg,
          `正在上传分片 ${idx + 1} / ${chunkCount}（${pct}%）` + (attempt > 1 ? ` · 第 ${attempt} 次重试…` : '…'),
          ''
        );
        try {
          job.controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
          const headers = { 'Content-Type': 'application/octet-stream', Accept: 'application/json' };
          if (chunkHash) headers['X-Chunk-SHA256'] = chunkHash;
          const resp = await fetch(
            `/api/srtp/admin/releases/uploads/${encodeURIComponent(job.uploadId)}/chunks/${idx}`,
            { method: 'POST', headers, body: slice, signal: job.controller ? job.controller.signal : undefined }
          );
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok) throw new Error(data.error || ('分片上传失败（HTTP ' + resp.status + '）'));
          uploaded = true;
          break;
        } catch (err) {
          lastError = err;
          if (job.cancelled) throw new Error('已取消上传');
          if (attempt < 3) await new Promise(r => setTimeout(r, 400 * attempt));
        }
      }
      if (!uploaded) throw lastError || new Error('分片上传失败');
    }

    if (job.cancelled) throw new Error('已取消上传');
    job.committing = true;
    cancelUploadBtn.disabled = true;
    progressBar.value = 90;
    setMsg(
      publishMsg,
      withExeInput.checked
        ? '所有分片上传完成，服务器正在校验 ZIP、提取 EXE 并计算 SHA-256…'
        : '所有分片上传完成，服务器正在校验 ZIP 并计算 SHA-256…',
      ''
    );

    const commitRes = await postJson(
      `/api/srtp/admin/releases/uploads/${encodeURIComponent(job.uploadId)}/commit`,
      { changelog: changelogInput.value, with_exe: withExeInput.checked, set_latest: setLatestInput.checked }
    );
    progressBar.value = 100;
    const rel = commitRes.release;
    const exeInfo = rel && rel.exe ? `；已提取 EXE（${formatSize(rel.exe.bytes)}）` : '';
    setMsg(publishMsg, `v${rel.version} 发布成功！ZIP SHA-256：${rel.sha256}${exeInfo}`, 'ok');
    publishForm.reset();
    minOsInput.value = 'Windows 10/11 64-bit';
    withExeInput.checked = true;
    setLatestInput.checked = true;
    fileSummaryEl.textContent = '请选择通过打包脚本生成的版本化 ZIP（如 SRTPVision-1.2.0-win64.zip）。';
    await loadAdminReleases();
  } catch (err) {
    if (job.uploadId && job.cancelled) {
      await postJson('/api/srtp/admin/releases/uploads/' + encodeURIComponent(job.uploadId) + '/cancel', {}).catch(() => {});
    }
    setMsg(publishMsg, job.cancelled ? '上传已取消，临时分片已清理。' : (err.message || '发布失败'), job.cancelled ? '' : 'err');
  } finally {
    activeUpload = null;
    cancelUploadBtn.disabled = false;
    setUploadingUi(false);
  }
});

refreshBtn.addEventListener('click', () => {
  setMsg(listMsg, '', '');
  void loadAdminReleases();
});

window.addEventListener('pagehide', () => {
  visible = false;
  ++requestSeq;
  if (activeUpload && !activeUpload.committing) {
    activeUpload.cancelled = true;
    if (activeUpload.controller) activeUpload.controller.abort();
  }
  releasesListEl.replaceChildren();
  auditListEl.replaceChildren();
  auditSection.hidden = true;
  contentEl.hidden = true;
  statusEl.hidden = false;
  statusEl.textContent = '正在检查管理员权限…';
});
window.addEventListener('pageshow', event => {
  visible = true;
  if (event.persisted) void loadAdminReleases();
});
void loadAdminReleases();
