'use strict';
// Shared release manifest, package storage, async EXE extraction, chunked upload staging, and audit helpers.
// Used by both HTTP endpoints (server/releases.js) and CLI tool (server/publish_release.js).
const fs = require('fs');
const fsp = fs.promises;
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { execFile } = require('child_process');

const SEMVER = /^(\d+)\.(\d+)\.(\d+)$/;
const SAFE_ZIP = /^[A-Za-z0-9._-]+\.zip$/;
const SHA256_RE = /^[a-f0-9]{64}$/;
const UPLOAD_ID_RE = /^[a-f0-9]{32}$/;

const MAX_ZIP_BYTES = 512 * 1024 * 1024;
const MAX_EXE_BYTES = 512 * 1024 * 1024;
const DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024;
const MAX_CHUNK_BYTES = 16 * 1024 * 1024;
const MAX_CHANGELOG_LENGTH = 16 * 1024;
const UPLOAD_TTL_MS = 24 * 60 * 60 * 1000;

const writeQueues = new Map();
const activeLockHeartbeats = new Map();
const FILE_LOCK_TIMEOUT_MS = 15000;
const FILE_LOCK_STALE_MS = 5 * 60 * 1000;
const FILE_LOCK_HEARTBEAT_MS = 30 * 1000;
const FILE_LOCK_POLL_MS = 60;

function makeError(statusCode, message) {
  const err = new Error(message);
  err.statusCode = statusCode;
  return err;
}

function parseLockPayload(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  try {
    const obj = JSON.parse(raw);
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    return obj;
  } catch {
    return null;
  }
}

function checkProcessLiveness(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return 'unknown';
  try {
    process.kill(pid, 0);
    return 'alive';
  } catch (err) {
    if (err && err.code === 'EPERM') return 'alive';
    if (err && err.code === 'ESRCH') return 'dead';
    return 'unknown';
  }
}

function snapshotsMatch(a, b) {
  if (!a || !b) return false;
  if (a.raw !== b.raw) return false;
  if (a.size !== b.size) return false;
  if (a.mtimeMs !== b.mtimeMs) return false;
  if (a.ino && b.ino && a.ino !== b.ino) return false;
  return true;
}

async function inspectExistingLock(lockPath, staleMs) {
  let st;
  try {
    st = await fsp.stat(lockPath);
  } catch (err) {
    if (err && err.code === 'ENOENT') return { state: 'missing' };
    return { state: 'busy', reason: 'stat-error' };
  }
  let raw = null;
  let readErr = null;
  try {
    raw = await fsp.readFile(lockPath, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') return { state: 'missing' };
    readErr = err;
  }
  const ageMs = Date.now() - st.mtimeMs;
  const isStale = ageMs > staleMs;
  const snapshot = {
    raw,
    ino: st.ino,
    size: st.size,
    mtimeMs: st.mtimeMs,
  };

  if (readErr) {
    return isStale
      ? { state: 'reclaimable', reason: 'unreadable-stale', snapshot }
      : { state: 'busy', reason: 'unreadable-fresh', snapshot };
  }

  const info = parseLockPayload(raw);
  if (!info) {
    return isStale
      ? { state: 'reclaimable', reason: 'corrupted-stale', snapshot }
      : { state: 'busy', reason: 'corrupted-fresh', snapshot };
  }

  const sameHost = typeof info.hostname === 'string' && info.hostname === os.hostname();
  const hasValidPid = Number.isInteger(info.pid) && info.pid > 0;
  if (sameHost && hasValidPid) {
    const liveness = checkProcessLiveness(info.pid);
    if (liveness === 'alive') {
      // Never steal a lock owned by a live same-host process regardless of age.
      return { state: 'busy', reason: 'live-pid', snapshot, info };
    }
    if (liveness === 'dead') {
      return { state: 'reclaimable', reason: 'dead-pid', snapshot, info };
    }
    return isStale
      ? { state: 'reclaimable', reason: 'unknown-pid-stale', snapshot, info }
      : { state: 'busy', reason: 'unknown-pid-fresh', snapshot, info };
  }

  // Different host, or incomplete/legacy lock metadata: only reclaim once stale.
  return isStale
    ? { state: 'reclaimable', reason: sameHost ? 'invalid-meta-stale' : 'remote-or-legacy-stale', snapshot, info }
    : { state: 'busy', reason: sameHost ? 'invalid-meta-fresh' : 'remote-or-legacy-fresh', snapshot, info };
}

function startLockHeartbeat(lockPath, token, heartbeatMs) {
  let stopped = false;
  let inFlight = null;

  function stopTimer() {
    if (!stopped) {
      stopped = true;
      clearInterval(timer);
      activeLockHeartbeats.delete(token);
    }
  }

  const tick = () => {
    if (stopped || inFlight) return;
    inFlight = (async () => {
      try {
        const raw = await fsp.readFile(lockPath, 'utf8');
        if (stopped) return;
        const info = parseLockPayload(raw);
        if (!info || info.token !== token) {
          stopTimer();
          return;
        }
        const now = new Date();
        await fsp.utimes(lockPath, now, now);
      } catch (err) {
        if (err && err.code === 'ENOENT') {
          stopTimer();
        }
      } finally {
        inFlight = null;
      }
    })();
  };

  const timer = setInterval(tick, heartbeatMs);
  if (typeof timer.unref === 'function') timer.unref();

  async function stopHeartbeat() {
    stopTimer();
    const pending = inFlight;
    if (pending) {
      await pending.catch(() => {});
    }
  }

  activeLockHeartbeats.set(token, stopHeartbeat);
  return stopHeartbeat;
}

async function releaseFileLock(lockOrPath, tokenArg) {
  let lockPath;
  let token;
  let stopHeartbeat = null;
  if (lockOrPath && typeof lockOrPath === 'object') {
    lockPath = lockOrPath.lockPath;
    token = lockOrPath.token;
    if (typeof lockOrPath.stopHeartbeat === 'function') {
      stopHeartbeat = lockOrPath.stopHeartbeat;
    }
  } else {
    lockPath = lockOrPath;
    token = tokenArg;
  }
  if (!stopHeartbeat && token) {
    stopHeartbeat = activeLockHeartbeats.get(token) || null;
  }
  if (stopHeartbeat) {
    await stopHeartbeat();
  }
  if (!lockPath || !token) return false;

  let raw;
  try {
    raw = await fsp.readFile(lockPath, 'utf8');
  } catch (err) {
    if (err && err.code === 'ENOENT') return false;
    throw err;
  }
  const info = parseLockPayload(raw);
  if (!info || info.token !== token) {
    return false;
  }
  try {
    await fsp.unlink(lockPath);
    return true;
  } catch (err) {
    if (err && err.code === 'ENOENT') return false;
    throw err;
  }
}

async function tryReclaimLock(lockPath, expectedSnapshot, staleMs) {
  const reclaimLockPath = `${lockPath}.reclaim`;
  const reclaimToken = crypto.randomUUID();
  let acquiredReclaim = false;
  try {
    let handle = await fsp.open(reclaimLockPath, 'wx', 0o640);
    acquiredReclaim = true;
    try {
      const nowIso = new Date().toISOString();
      await handle.writeFile(JSON.stringify({
        token: reclaimToken,
        pid: process.pid,
        hostname: os.hostname(),
        acquired_at: nowIso,
        updated_at: nowIso,
      }) + '\n', 'utf8');
      await handle.close();
      handle = null;
    } catch (writeErr) {
      if (handle) await handle.close().catch(() => {});
      await fsp.unlink(reclaimLockPath).catch(() => {});
      acquiredReclaim = false;
      throw writeErr;
    }
  } catch (err) {
    if (err && err.code === 'EEXIST') {
      const rStaleMs = Math.max(50, Math.min(staleMs, 5000));
      const rInspected = await inspectExistingLock(reclaimLockPath, rStaleMs);
      if (rInspected.state === 'reclaimable') {
        const moved = `${reclaimLockPath}.stale.${crypto.randomUUID()}`;
        try {
          await fsp.rename(reclaimLockPath, moved);
          await fsp.unlink(moved).catch(() => {});
        } catch {}
      }
      return false;
    }
    throw err;
  }

  try {
    // Re-inspect under the reclaim lock to prevent TOCTOU races with concurrent reclaimers or new holders.
    const current = await inspectExistingLock(lockPath, staleMs);
    if (current.state !== 'reclaimable') return false;
    if (!snapshotsMatch(expectedSnapshot, current.snapshot)) return false;

    const movedPath = `${lockPath}.stale.${crypto.randomUUID()}`;
    try {
      await fsp.rename(lockPath, movedPath);
    } catch (err) {
      if (err && err.code === 'ENOENT') return true;
      if (err && (err.code === 'EBUSY' || err.code === 'EPERM' || err.code === 'EACCES')) return false;
      throw err;
    }
    await fsp.unlink(movedPath).catch(() => {});
    return true;
  } finally {
    if (acquiredReclaim) {
      await releaseFileLock(reclaimLockPath, reclaimToken).catch(() => {});
    }
  }
}

async function acquireFileLock(dir, options = {}) {
  await fsp.mkdir(dir, { recursive: true, mode: 0o750 });
  const lockPath = path.join(dir, '.release-store.lock');
  const timeoutMs = Number.isFinite(options.timeoutMs) && options.timeoutMs >= 0
    ? options.timeoutMs
    : FILE_LOCK_TIMEOUT_MS;
  const staleMs = Number.isFinite(options.staleMs) && options.staleMs >= 0
    ? options.staleMs
    : FILE_LOCK_STALE_MS;
  const pollMs = Number.isFinite(options.pollMs) && options.pollMs > 0
    ? options.pollMs
    : FILE_LOCK_POLL_MS;
  const defaultHeartbeatMs = Math.max(
    10,
    Math.min(FILE_LOCK_HEARTBEAT_MS, Math.floor(staleMs / 3) || FILE_LOCK_HEARTBEAT_MS),
  );
  const heartbeatMs = Number.isFinite(options.heartbeatMs) && options.heartbeatMs > 0
    ? options.heartbeatMs
    : defaultHeartbeatMs;

  const deadline = Date.now() + timeoutMs;
  let reclaimAttempts = 0;
  while (true) {
    const token = crypto.randomUUID();
    const nowIso = new Date().toISOString();
    const payload = {
      token,
      pid: process.pid,
      hostname: os.hostname(),
      acquired_at: nowIso,
      updated_at: nowIso,
    };
    try {
      let handle = await fsp.open(lockPath, 'wx', 0o640);
      try {
        await handle.writeFile(JSON.stringify(payload) + '\n', 'utf8');
        await handle.close();
        handle = null;
      } catch (writeErr) {
        if (handle) await handle.close().catch(() => {});
        await fsp.unlink(lockPath).catch(() => {});
        throw writeErr;
      }
      const stopHeartbeat = startLockHeartbeat(lockPath, token, heartbeatMs);
      return {
        lockPath,
        token,
        pid: payload.pid,
        hostname: payload.hostname,
        acquired_at: payload.acquired_at,
        updated_at: payload.updated_at,
        stopHeartbeat,
      };
    } catch (err) {
      if (!err || err.code !== 'EEXIST') throw err;
      const inspected = await inspectExistingLock(lockPath, staleMs);
      if (inspected.state === 'missing') {
        continue;
      }
      if (inspected.state === 'reclaimable') {
        const reclaimed = await tryReclaimLock(lockPath, inspected.snapshot, staleMs);
        reclaimAttempts += 1;
        if (reclaimed && (Date.now() < deadline || reclaimAttempts <= 2)) {
          continue;
        }
      }
      if (Date.now() >= deadline) {
        throw makeError(409, '版本发布存储正被另一进程占用，请稍后重试');
      }
      const remaining = deadline - Date.now();
      await new Promise(resolve => setTimeout(resolve, Math.max(1, Math.min(pollMs, remaining))));
    }
  }
}

function withWriteLock(root, fn, lockOptions) {
  const key = path.resolve(root || path.resolve(__dirname,'../tmp/sample-releases'));
  const prev = writeQueues.get(key) || Promise.resolve();
  const next = prev.catch(() => {}).then(async () => {
    const lock = await acquireFileLock(key, lockOptions);
    try {
      return await fn(lock);
    } finally {
      await releaseFileLock(lock).catch(() => {});
    }
  });
  const tail = next.catch(() => {});
  writeQueues.set(key, tail);
  tail.finally(() => {
    if (writeQueues.get(key) === tail) writeQueues.delete(key);
  });
  return next;
}

function parseSemver(version) {
  const m = typeof version === 'string' ? SEMVER.exec(version.trim()) : null;
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}

function compareSemver(a, b) {
  const pa = parseSemver(a), pb = parseSemver(b);
  if (!pa || !pb) throw makeError(400, '无效的语义化版本号');
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) return pa[i] - pb[i];
  }
  return 0;
}

function normalizeChangelog(raw) {
  if (raw === undefined || raw === null) return '';
  if (typeof raw !== 'string') throw makeError(400, '更新说明必须为文本');
  const normalized = raw.replace(/\r\n?/g, '\n').trim();
  if (normalized.length > MAX_CHANGELOG_LENGTH) {
    throw makeError(400, `更新说明不能超过 ${MAX_CHANGELOG_LENGTH} 字`);
  }
  return normalized;
}

function defaultManifest() {
  return { schema_version: 1, app_name: 'SRTPVision', latest_version: null, releases: [] };
}

function readManifest(manifestPath) {
  let raw;
  try {
    raw = fs.readFileSync(manifestPath, 'utf8');
  } catch (err) {
    if (err.code === 'ENOENT') return defaultManifest();
    throw err;
  }
  const doc = JSON.parse(raw);
  if (!doc || typeof doc !== 'object' || doc.schema_version !== 1 || !Array.isArray(doc.releases)) {
    throw new Error('软件版本清单格式无效');
  }
  return {
    schema_version: 1,
    app_name: typeof doc.app_name === 'string' && doc.app_name.trim() ? doc.app_name.trim() : 'SRTPVision',
    latest_version: typeof doc.latest_version === 'string' && parseSemver(doc.latest_version) ? doc.latest_version : null,
    releases: doc.releases.filter(r => r && typeof r === 'object' && parseSemver(r.version)),
  };
}

function publicRelease(rel) {
  return {
    version: rel.version,
    released_at: rel.released_at || '',
    changelog: typeof rel.changelog === 'string' ? rel.changelog : '',
    changelog_updated_at: rel.changelog_updated_at || null,
    filename: rel.filename,
    bytes: Number(rel.bytes),
    sha256: rel.sha256,
    status: rel.status,
    platform: rel.platform || 'Windows',
    arch: rel.arch || 'x64',
    min_os: rel.min_os || 'Windows 10/11 64-bit',
    exe: rel.exe ? { ...rel.exe, download_url: '/api/srtp/releases/' + rel.version + '/exe' } : null,
    signature: rel.signature || null,
    download_url: `/api/srtp/releases/${rel.version}/download`,
  };
}

function resolvePackagePath(packagesDir, filename) {
  if (typeof filename !== 'string' || !SAFE_ZIP.test(filename)) return null;
  const safeBase = path.resolve(packagesDir);
  const full = path.resolve(safeBase, filename);
  if (!full.startsWith(safeBase + path.sep)) return null;
  return full;
}

function resolveExePath(packagesDir, version, filename) {
  if (!parseSemver(version)) return null;
  const expected = `SRTPVision-${version}-win64.exe`;
  if (filename !== expected) return null;
  const safeBase = path.resolve(packagesDir);
  const full = path.resolve(safeBase, expected);
  if (!full.startsWith(safeBase + path.sep)) return null;
  return full;
}

function selectLatestPublished(doc) {
  const published = doc.releases.filter(r => r.status === 'published');
  if (!published.length) return null;
  if (doc.latest_version) {
    const exact = published.find(r => r.version === doc.latest_version);
    if (exact) return exact;
  }
  return [...published].sort((a, b) => compareSemver(b.version, a.version))[0];
}

function hashFileStreaming(filePath) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash('sha256');
    let bytes = 0;
    const stream = fs.createReadStream(filePath);
    stream.on('data', chunk => { bytes += chunk.length; hash.update(chunk); });
    stream.on('error', reject);
    stream.on('end', () => resolve({ bytes, sha256: hash.digest('hex') }));
  });
}

async function atomicWriteJson(targetPath, obj) {
  const dir = path.dirname(targetPath);
  await fsp.mkdir(dir, { recursive: true, mode: 0o750 });
  const tmp = path.join(dir, `.tmp-json-${crypto.randomUUID()}.json`);
  const content = JSON.stringify(obj, null, 2) + '\n';
  try {
    const handle = await fsp.open(tmp, 'wx', 0o640);
    try {
      await handle.writeFile(content, 'utf8');
      await handle.sync();
    } finally {
      await handle.close();
    }
    await fsp.rename(tmp, targetPath);
  } catch (err) {
    await fsp.unlink(tmp).catch(() => {});
    throw err;
  }
}

async function copyPackageAtomic(srcFile, dstFile) {
  const dir = path.dirname(dstFile);
  await fsp.mkdir(dir, { recursive: true, mode: 0o750 });
  const tmp = path.join(dir, `.tmp-pkg-${crypto.randomUUID()}.part`);
  try {
    await fsp.copyFile(srcFile, tmp);
    await fsp.chmod(tmp, 0o640).catch(() => {});
    const h = await fsp.open(tmp, 'r+');
    try { await h.sync(); } finally { await h.close(); }
    await fsp.rename(tmp, dstFile);
  } catch (err) {
    await fsp.unlink(tmp).catch(() => {});
    throw err;
  }
}

async function moveOrCopyPackageAtomic(srcFile, dstFile) {
  const dir = path.dirname(dstFile);
  await fsp.mkdir(dir, { recursive: true, mode: 0o750 });
  try {
    await fsp.chmod(srcFile, 0o640).catch(() => {});
    await fsp.rename(srcFile, dstFile);
  } catch (err) {
    if (err && err.code === 'EXDEV') {
      await copyPackageAtomic(srcFile, dstFile);
      await fsp.unlink(srcFile).catch(() => {});
      return;
    }
    throw err;
  }
}

function getPythonCommand() {
  return process.env.SRTP_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
}

function execPythonAsync(script, args, timeoutMs = 120000) {
  return new Promise((resolve, reject) => {
    execFile(getPythonCommand(), ['-I', '-c', script, ...args], {
      timeout: timeoutMs,
      maxBuffer: 256 * 1024,
    }, (err, stdout, stderr) => {
      if (err) {
        if (err.killed || err.signal === 'SIGTERM' || err.signal === 'SIGKILL') {
          return reject(makeError(504, '服务端处理发布包超时，请稍后重试'));
        }
        if (err.code === 'ENOENT' || err.code === 'EACCES') {
          return reject(makeError(503, '服务端 Python 校验环境不可用'));
        }
        const text = (stderr || stdout || '').trim();
        const lastLine = text.split('\n').pop() || '';
        const valMatch = /^ValueError:\s*(.+)$/.exec(lastLine);
        if (valMatch) {
          return reject(makeError(400, valMatch[1].trim()));
        }
        if (/BadZipFile|LargeZipFile/i.test(text)) {
          return reject(makeError(400, '发布包不是有效的 ZIP 文件'));
        }
        return reject(makeError(500, '服务端校验或提取发布包失败'));
      }
      resolve({ stdout, stderr });
    });
  });
}

async function validateZipArchiveAsync(archive, { timeoutMs = 60000 } = {}) {
  const script = [
    'import sys, zipfile, posixpath',
    'src = sys.argv[1]',
    'with zipfile.ZipFile(src, "r") as z:',
    '    infos = z.infolist()',
    '    if not infos:',
    '        raise ValueError("ZIP 归档为空")',
    '    for info in infos:',
    '        name = info.filename.replace("\\\\", "/")',
    '        if name.startswith("/") or ".." in name.split("/"):',
    '            raise ValueError("ZIP 包含非法路径条目")',
  ].join('\n');
  await execPythonAsync(script, [archive], timeoutMs);
}

async function extractExeAsync(archive, packagesDir, version, { timeoutMs = 120000, maxExeBytes = MAX_EXE_BYTES } = {}) {
  const stem = 'SRTPVision-' + version + '-win64';
  const filename = stem + '.exe';
  const tmp = path.join(packagesDir, '.tmp-exe-' + crypto.randomUUID());
  const script = [
    'import sys, zipfile',
    'src, dst, stem, max_bytes = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])',
    'entry = stem + "/SRTPVision.exe"',
    'with zipfile.ZipFile(src, "r") as z:',
    '    names = z.namelist()',
    '    for name in names:',
    '        norm = name.replace("\\\\", "/")',
    '        if norm.startswith("/") or ".." in norm.split("/"):',
    '            raise ValueError("ZIP 包含非法路径条目")',
    '    if names.count(entry) != 1:',
    '        raise ValueError("ZIP 中未找到唯一的 " + entry)',
    '    info = z.getinfo(entry)',
    '    mode = (info.external_attr >> 16) & 0o170000',
    '    if mode == 0o120000:',
    '        raise ValueError("不允许符号链接可执行文件")',
    '    if info.file_size < 2 or info.file_size > max_bytes:',
    '        raise ValueError("提取的 EXE 大小超出允许范围")',
    '    written = 0',
    '    with z.open(info, "r") as stream, open(dst, "xb") as out:',
    '        head = stream.read(2)',
    '        if head != b"MZ":',
    '            raise ValueError("提取的文件不是有效的 Windows EXE（缺少 MZ 头）")',
    '        out.write(head)',
    '        written = 2',
    '        while True:',
    '            chunk = stream.read(1024 * 1024)',
    '            if not chunk:',
    '                break',
    '            written += len(chunk)',
    '            if written > max_bytes:',
    '                raise ValueError("解压后的 EXE 大小超出允许范围")',
    '            out.write(chunk)',
  ].join('\n');
  try {
    await fsp.mkdir(packagesDir, { recursive: true, mode: 0o750 });
    await execPythonAsync(script, [archive, tmp, stem, String(maxExeBytes)], timeoutMs);
    await fsp.chmod(tmp, 0o640).catch(() => {});
    const meta = await hashFileStreaming(tmp);
    const dst = path.join(packagesDir, filename);
    await fsp.rename(tmp, dst);
    return { filename, ...meta };
  } finally {
    await fsp.unlink(tmp).catch(() => {});
  }
}

function formatActor(actor) {
  if (!actor) return { id: null, nickname: 'cli' };
  if (typeof actor === 'string') return { id: null, nickname: actor };
  return { id: actor.id ?? null, nickname: actor.nickname || actor.email || 'admin' };
}

async function appendAudit(root, entry) {
  const auditPath = path.join(root, 'audit.jsonl');
  await fsp.mkdir(root, { recursive: true, mode: 0o750 });
  const line = JSON.stringify({
    at: new Date().toISOString(),
    actor: formatActor(entry.actor),
    action: entry.action,
    version: entry.version || null,
    detail: entry.detail || '',
  }) + '\n';
  await fsp.appendFile(auditPath, line, { encoding: 'utf8', mode: 0o640 });
}

function readRecentAudit(root, limit = 30) {
  const auditPath = path.join(root, 'audit.jsonl');
  let raw;
  try {
    raw = fs.readFileSync(auditPath, 'utf8');
  } catch (err) {
    if (err.code === 'ENOENT') return [];
    throw err;
  }
  const lines = raw.trim().split('\n').filter(Boolean);
  const out = [];
  for (let i = lines.length - 1; i >= 0 && out.length < limit; i--) {
    try { out.push(JSON.parse(lines[i])); } catch {}
  }
  return out;
}

async function publishRelease(options) {
  const root = options.root || path.resolve(__dirname,'../tmp/sample-releases');
  return withWriteLock(root, async () => {
    const version = (options.version || '').trim();
    if (!parseSemver(version)) throw makeError(400, '版本号必须为 MAJOR.MINOR.PATCH 格式，例如 1.1.0');
    const srcFile = path.resolve(options.file || '');
    const stat = await fsp.stat(srcFile).catch(() => null);
    if (!stat || !stat.isFile() || stat.size <= 0) throw makeError(400, '发布包文件不存在或为空');
    if (stat.size > MAX_ZIP_BYTES) throw makeError(413, '发布包体积超过允许上限');
    const filename = (options.filename || path.basename(srcFile)).trim();
    if (!SAFE_ZIP.test(filename)) throw makeError(400, '发布包文件名仅允许字母、数字、点、横线和下划线且必须以 .zip 结尾');

    let rawChangelog = typeof options.changelog === 'string' ? options.changelog : '';
    if (options.changelogFile) {
      rawChangelog = await fsp.readFile(path.resolve(options.changelogFile), 'utf8');
    }
    const changelog = normalizeChangelog(rawChangelog);
    const pre = options.precomputedHash;
    const { bytes, sha256 } = (pre && pre.bytes === stat.size && SHA256_RE.test(pre.sha256 || ''))
      ? pre
      : await hashFileStreaming(srcFile);
    const packagesDir = path.join(root, 'packages');
    const dstFile = resolvePackagePath(packagesDir, filename);
    if (!dstFile) throw makeError(400, '目标发布包路径无效');
    const manifestPath = path.join(root, 'releases.json');
    const doc = readManifest(manifestPath);
    const old = doc.releases.find(r => r.version === version);
    if (doc.releases.some(r => r.filename === filename && r.version !== version)) {
      throw makeError(409, '发布包文件名已被其他版本使用');
    }
    if (old && old.filename !== filename) {
      throw makeError(409, '该版本已存在且文件名不同，请更新版本号');
    }
    if (old && old.sha256 !== sha256) {
      throw makeError(409, '该版本已存在不同内容，请更新版本号');
    }
    await fsp.mkdir(packagesDir, { recursive: true, mode: 0o750 });
    const createdFiles = [];
    let exe = old?.exe;
    try {
      if (options.withExe) {
        const hadExe = Boolean(old?.exe);
        exe = await extractExeAsync(srcFile, packagesDir, version);
        if (!hadExe && exe?.filename) {
          const p = resolveExePath(packagesDir, version, exe.filename);
          if (p) createdFiles.push(p);
        }
      } else if (options.validateZip) {
        await validateZipArchiveAsync(srcFile);
      }
      if (path.resolve(srcFile) !== path.resolve(dstFile)) {
        const dstExisted = fs.existsSync(dstFile);
        if (options.moveSource) {
          await moveOrCopyPackageAtomic(srcFile, dstFile);
        } else {
          await copyPackageAtomic(srcFile, dstFile);
        }
        if (!dstExisted) createdFiles.push(dstFile);
      }

      const entry = {
        version,
        exe: exe || undefined,
        released_at: options.releasedAt || old?.released_at || new Date().toISOString(),
        changelog: changelog || old?.changelog || '',
        changelog_updated_at: old?.changelog_updated_at || undefined,
        filename,
        bytes,
        sha256,
        status: 'published',
        platform: (options.platform || old?.platform || 'Windows').trim(),
        arch: (options.arch || old?.arch || 'x64').trim(),
        min_os: (options.minOs || old?.min_os || 'Windows 10/11 64-bit').trim(),
        signature: old?.signature || null,
      };
      const idx = doc.releases.findIndex(r => r.version === version);
      if (idx >= 0) doc.releases[idx] = entry;
      else doc.releases.push(entry);
      doc.releases.sort((a, b) => compareSemver(b.version, a.version));
      if (!options.noLatest) {
        doc.latest_version = version;
      } else if (!doc.latest_version) {
        const latest = selectLatestPublished(doc);
        doc.latest_version = latest ? latest.version : null;
      }
      await atomicWriteJson(manifestPath, doc);
      await appendAudit(root, {
        actor: options.actor,
        action: 'publish',
        version,
        detail: `${filename} (${bytes} bytes)${exe ? ' + EXE' : ''}${doc.latest_version === version ? ' [latest]' : ''}`,
      });
      return { manifestPath, packagePath: dstFile, release: entry, latest_version: doc.latest_version };
    } catch (err) {
      for (const f of createdFiles) {
        await fsp.unlink(f).catch(() => {});
      }
      throw err;
    }
  });
}

async function withdrawRelease(options) {
  const root = options.root || path.resolve(__dirname,'../tmp/sample-releases');
  return withWriteLock(root, async () => {
    const version = (options.version || '').trim();
    if (!parseSemver(version)) throw makeError(400, '版本号格式无效');
    const manifestPath = path.join(root, 'releases.json');
    const doc = readManifest(manifestPath);
    const rel = doc.releases.find(r => r.version === version);
    if (!rel) throw makeError(404, '未找到指定版本：' + version);
    rel.status = 'withdrawn';
    if (doc.latest_version === version) {
      const fallback = selectLatestPublished({ ...doc, latest_version: null });
      doc.latest_version = fallback ? fallback.version : null;
    }
    await atomicWriteJson(manifestPath, doc);
    await appendAudit(root, {
      actor: options.actor,
      action: 'withdraw',
      version,
      detail: doc.latest_version ? `latest -> ${doc.latest_version}` : 'no published version left',
    });
    return { manifestPath, withdrawn: version, latest_version: doc.latest_version };
  });
}

async function restoreRelease(options) {
  const root = options.root || path.resolve(__dirname,'../tmp/sample-releases');
  return withWriteLock(root, async () => {
    const version = (options.version || '').trim();
    if (!parseSemver(version)) throw makeError(400, '版本号格式无效');
    const manifestPath = path.join(root, 'releases.json');
    const packagesDir = path.join(root, 'packages');
    const doc = readManifest(manifestPath);
    const rel = doc.releases.find(r => r.version === version);
    if (!rel) throw makeError(404, '未找到指定版本：' + version);

    const pkg = resolvePackagePath(packagesDir, rel.filename);
    if (!pkg || !fs.existsSync(pkg)) throw makeError(404, '该版本的 ZIP 文件缺失，无法重新发布');
    const zipMeta = await hashFileStreaming(pkg);
    if (zipMeta.bytes !== Number(rel.bytes) || zipMeta.sha256 !== rel.sha256) {
      throw makeError(409, '该版本的 ZIP 文件与清单哈希不一致，无法重新发布');
    }
    if (rel.exe) {
      const exePath = resolveExePath(packagesDir, version, rel.exe.filename);
      if (!exePath || !fs.existsSync(exePath)) throw makeError(404, '该版本的 EXE 文件缺失，无法重新发布');
      const exeMeta = await hashFileStreaming(exePath);
      if (exeMeta.bytes !== Number(rel.exe.bytes) || exeMeta.sha256 !== rel.exe.sha256) {
        throw makeError(409, '该版本的 EXE 文件与清单哈希不一致，无法重新发布');
      }
    }

    rel.status = 'published';
    if (options.setLatest || !doc.latest_version) {
      doc.latest_version = version;
    }
    await atomicWriteJson(manifestPath, doc);
    await appendAudit(root, {
      actor: options.actor,
      action: 'restore',
      version,
      detail: doc.latest_version === version ? 'restored [latest]' : 'restored',
    });
    return { manifestPath, release: rel, latest_version: doc.latest_version };
  });
}

async function setLatestRelease(options) {
  const root = options.root || path.resolve(__dirname,'../tmp/sample-releases');
  return withWriteLock(root, async () => {
    const version = (options.version || '').trim();
    if (!parseSemver(version)) throw makeError(400, '版本号格式无效');
    const manifestPath = path.join(root, 'releases.json');
    const packagesDir = path.join(root, 'packages');
    const doc = readManifest(manifestPath);
    const rel = doc.releases.find(r => r.version === version && r.status === 'published');
    if (!rel) throw makeError(400, '只能将已发布（published）的版本设为最新稳定版：' + version);
    const pkg = resolvePackagePath(packagesDir, rel.filename);
    if (!pkg || !fs.existsSync(pkg)) throw makeError(404, '该版本的发布包文件缺失，无法设为最新稳定版');
    if (rel.exe) {
      const exePath = resolveExePath(packagesDir, version, rel.exe.filename);
      if (!exePath || !fs.existsSync(exePath)) throw makeError(404, '该版本的 EXE 文件缺失，无法设为最新稳定版');
    }
    const previous = doc.latest_version;
    doc.latest_version = version;
    await atomicWriteJson(manifestPath, doc);
    await appendAudit(root, {
      actor: options.actor,
      action: 'set-latest',
      version,
      detail: previous ? `${previous} -> ${version}` : `-> ${version}`,
    });
    return { manifestPath, latest_version: doc.latest_version };
  });
}

async function updateChangelog(options) {
  const root = options.root || path.resolve(__dirname,'../tmp/sample-releases');
  return withWriteLock(root, async () => {
    const version = (options.version || '').trim();
    if (!parseSemver(version)) throw makeError(400, '版本号格式无效');
    const changelog = normalizeChangelog(options.changelog);
    const manifestPath = path.join(root, 'releases.json');
    const doc = readManifest(manifestPath);
    const rel = doc.releases.find(r => r.version === version);
    if (!rel) throw makeError(404, '未找到指定版本：' + version);
    rel.changelog = changelog;
    rel.changelog_updated_at = new Date().toISOString();
    await atomicWriteJson(manifestPath, doc);
    await appendAudit(root, {
      actor: options.actor,
      action: 'edit-changelog',
      version,
      detail: `${changelog.length} chars`,
    });
    return { manifestPath, release: rel };
  });
}

function listReleases(root = path.resolve(__dirname,'../tmp/sample-releases')) {
  return readManifest(path.join(root, 'releases.json'));
}

// ═══════════════ Chunked Upload Staging ═══════════════

function stagingRoot(root) {
  return path.join(root, 'staging');
}

function uploadDir(root, uploadId) {
  if (!UPLOAD_ID_RE.test(uploadId || '')) throw makeError(400, '上传会话 ID 无效');
  const base = path.resolve(stagingRoot(root));
  const full = path.resolve(base, uploadId);
  if (!full.startsWith(base + path.sep)) throw makeError(400, '上传会话路径无效');
  return full;
}

function chunkFileName(index) {
  return `chunk_${String(index).padStart(6, '0')}.part`;
}

async function readUploadMeta(dir) {
  const raw = await fsp.readFile(path.join(dir, 'meta.json'), 'utf8').catch(err => {
    if (err.code === 'ENOENT') throw makeError(404, '上传会话不存在或已过期');
    throw err;
  });
  return JSON.parse(raw);
}

async function cleanupExpiredUploads(root, ttlMs = UPLOAD_TTL_MS) {
  const dir = stagingRoot(root);
  const entries = await fsp.readdir(dir, { withFileTypes: true }).catch(() => []);
  const now = Date.now();
  let removed = 0;
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const full = path.join(dir, entry.name);
    try {
      const meta = await fsp.readFile(path.join(full, 'meta.json'), 'utf8').then(JSON.parse).catch(() => null);
      const refTime = meta && meta.updated_at ? Date.parse(meta.updated_at) : (await fsp.stat(full)).mtimeMs;
      if (!Number.isFinite(refTime) || now - refTime > ttlMs) {
        await fsp.rm(full, { recursive: true, force: true });
        removed += 1;
      }
    } catch {}
  }
  return removed;
}

async function initUploadSession(root, input, actor, { chunkSize = DEFAULT_CHUNK_BYTES } = {}) {
  const version = typeof input.version === 'string' ? input.version.trim() : '';
  if (!parseSemver(version)) throw makeError(400, '版本号必须为 MAJOR.MINOR.PATCH 格式，例如 1.2.0');
  const filename = typeof input.filename === 'string' ? input.filename.trim() : `SRTPVision-${version}-win64.zip`;
  if (!SAFE_ZIP.test(filename)) throw makeError(400, '文件名仅允许字母、数字、点、横线和下划线且必须以 .zip 结尾');
  const totalBytes = Number(input.total_bytes);
  if (!Number.isSafeInteger(totalBytes) || totalBytes <= 0 || totalBytes > MAX_ZIP_BYTES) {
    throw makeError(400, `ZIP 文件大小无效（必须大于 0 且不超过 ${Math.floor(MAX_ZIP_BYTES / (1024 * 1024))} MiB）`);
  }
  const expectedSha256 = input.expected_sha256 ? String(input.expected_sha256).trim().toLowerCase() : null;
  if (expectedSha256 && !SHA256_RE.test(expectedSha256)) {
    throw makeError(400, 'expected_sha256 格式无效');
  }
  const changelog = normalizeChangelog(input.changelog || '');
  const withExe = input.with_exe !== false;
  const setLatest = input.set_latest !== false;
  const minOs = typeof input.min_os === 'string' && input.min_os.trim()
    ? input.min_os.trim().slice(0, 80)
    : 'Windows 10/11 64-bit';

  const manifestPath = path.join(root, 'releases.json');
  const doc = readManifest(manifestPath);
  const existing = doc.releases.find(r => r.version === version);
  if (doc.releases.some(r => r.filename === filename && r.version !== version)) {
    throw makeError(409, '发布包文件名已被其他版本使用');
  }
  if (existing && (!expectedSha256 || existing.sha256 !== expectedSha256)) {
    throw makeError(409, `版本 ${version} 已存在，请更换新版本号`);
  }

  const effectiveChunk = Math.min(Math.max(256, Number(chunkSize) || DEFAULT_CHUNK_BYTES), MAX_CHUNK_BYTES);
  const chunkCount = Math.ceil(totalBytes / effectiveChunk);
  if (chunkCount < 1 || chunkCount > 4096) throw makeError(400, '分片数量超出限制');

  const uploadId = crypto.randomBytes(16).toString('hex');
  const dir = uploadDir(root, uploadId);
  await fsp.mkdir(dir, { recursive: true, mode: 0o750 });
  const nowIso = new Date().toISOString();
  const meta = {
    upload_id: uploadId,
    version,
    filename,
    total_bytes: totalBytes,
    chunk_size: effectiveChunk,
    chunk_count: chunkCount,
    expected_sha256: expectedSha256,
    with_exe: withExe,
    set_latest: setLatest,
    changelog,
    min_os: minOs,
    created_by: formatActor(actor),
    created_at: nowIso,
    updated_at: nowIso,
    chunks: {},
  };
  await atomicWriteJson(path.join(dir, 'meta.json'), meta);
  return { upload_id: uploadId, chunk_size: effectiveChunk, chunk_count: chunkCount };
}

async function saveUploadChunk(root, uploadId, chunkIndex, readable, { expectedChunkSha256 = null } = {}) {
  const dir = uploadDir(root, uploadId);
  const meta = await readUploadMeta(dir);
  if (!Number.isSafeInteger(chunkIndex) || chunkIndex < 0 || chunkIndex >= meta.chunk_count) {
    throw makeError(400, '分片序号无效');
  }
  const expectedLen = chunkIndex === meta.chunk_count - 1
    ? meta.total_bytes - chunkIndex * meta.chunk_size
    : meta.chunk_size;
  if (expectedChunkSha256 && !SHA256_RE.test(expectedChunkSha256)) {
    throw makeError(400, '分片 SHA-256 格式无效');
  }

  const tmp = path.join(dir, `.tmp-chunk-${chunkIndex}-${crypto.randomUUID()}.part`);
  const hash = crypto.createHash('sha256');
  let bytes = 0;
  const out = fs.createWriteStream(tmp, { flags: 'wx', mode: 0o640 });
  try {
    await new Promise((resolve, reject) => {
      let settled = false;
      let ended = false;
      const fail = err => {
        if (settled) return;
        settled = true;
        readable.pause();
        out.destroy();
        reject(err);
      };
      readable.on('data', chunk => {
        if (settled) return;
        bytes += chunk.length;
        if (bytes > expectedLen || bytes > MAX_CHUNK_BYTES) {
          return fail(makeError(413, '分片大小超过预期'));
        }
        hash.update(chunk);
        if (!out.write(chunk)) {
          readable.pause();
          out.once('drain', () => { if (!settled) readable.resume(); });
        }
      });
      readable.on('error', fail);
      readable.on('aborted', () => fail(makeError(400, '分片上传中断')));
      readable.on('close', () => {
        if (!settled && !ended && readable.complete === false) {
          fail(makeError(400, '分片上传连接提前关闭'));
        }
      });
      out.on('error', fail);
      readable.on('end', () => {
        if (settled) return;
        ended = true;
        out.once('close', () => {
          if (!settled) { settled = true; resolve(); }
        });
        out.end();
      });
    });

    if (bytes !== expectedLen) {
      throw makeError(400, `分片 ${chunkIndex} 大小不匹配（收到 ${bytes} 字节，预期 ${expectedLen} 字节）`);
    }
    const sha256 = hash.digest('hex');
    if (expectedChunkSha256 && sha256 !== expectedChunkSha256) {
      throw makeError(400, `分片 ${chunkIndex} SHA-256 校验失败`);
    }
    return await withWriteLock(dir, async () => {
      const latestMeta = await readUploadMeta(dir);
      if (latestMeta.committing) {
        throw makeError(409, '该上传会话正在提交，无法继续写入分片');
      }
      await fsp.rename(tmp, path.join(dir, chunkFileName(chunkIndex)));
      latestMeta.chunks[String(chunkIndex)] = { bytes, sha256 };
      latestMeta.updated_at = new Date().toISOString();
      await atomicWriteJson(path.join(dir, 'meta.json'), latestMeta);
      return {
        upload_id: uploadId,
        chunk_index: chunkIndex,
        bytes,
        sha256,
        received_chunks: Object.keys(latestMeta.chunks).length,
        chunk_count: latestMeta.chunk_count,
      };
    });
  } catch (err) {
    await fsp.unlink(tmp).catch(() => {});
    throw err;
  }
}

async function commitUploadSession(root, uploadId, actor, overrides = {}) {
  const dir = uploadDir(root, uploadId);
  const meta = await withWriteLock(dir, async () => {
    const current = await readUploadMeta(dir);
    if (current.committing) {
      throw makeError(409, '该上传会话正在提交中，请勿重复提交');
    }
    const missing = [];
    let sumBytes = 0;
    for (let i = 0; i < current.chunk_count; i++) {
      const info = current.chunks[String(i)];
      if (!info) {
        missing.push(i);
      } else {
        sumBytes += info.bytes;
      }
    }
    if (missing.length) {
      throw makeError(400, `尚有 ${missing.length} 个分片未上传（首个缺失：#${missing[0]}）`);
    }
    if (sumBytes !== current.total_bytes) {
      throw makeError(400, '已收分片总大小与声明文件大小不一致');
    }
    current.committing = true;
    current.updated_at = new Date().toISOString();
    await atomicWriteJson(path.join(dir, 'meta.json'), current);
    return current;
  });

  const assembled = path.join(dir, `assembled-${crypto.randomUUID()}.zip`);
  const hash = crypto.createHash('sha256');
  let written = 0;
  try {
    const out = fs.createWriteStream(assembled, { flags: 'wx', mode: 0o640 });
    let outError = null;
    const onOutError = err => { outError = err; };
    out.on('error', onOutError);
    try {
      for (let i = 0; i < meta.chunk_count; i++) {
        if (outError) throw outError;
        const chunkPath = path.join(dir, chunkFileName(i));
        await new Promise((resolve, reject) => {
          const rs = fs.createReadStream(chunkPath);
          let done = false;
          const finish = err => {
            if (done) return;
            done = true;
            out.off('error', onWriteErr);
            if (err) { rs.destroy(); reject(err); } else { resolve(); }
          };
          const onWriteErr = err => finish(err);
          out.on('error', onWriteErr);
          if (outError) return finish(outError);
          rs.on('data', buf => {
            if (done) return;
            written += buf.length;
            hash.update(buf);
            if (!out.write(buf)) {
              rs.pause();
              out.once('drain', () => { if (!done) rs.resume(); });
            }
          });
          rs.on('error', err => finish(err));
          rs.on('end', () => finish(null));
        });
      }
      await new Promise((resolve, reject) => {
        if (outError) return reject(outError);
        out.once('error', reject);
        out.once('close', resolve);
        out.end();
      });
      const fh = await fsp.open(assembled, 'r+');
      try { await fh.sync(); } finally { await fh.close(); }
    } catch (err) {
      out.destroy();
      throw err;
    } finally {
      out.off('error', onOutError);
    }

    if (written !== meta.total_bytes) {
      throw makeError(500, '合并后的发布包大小不一致');
    }
    const sha256 = hash.digest('hex');
    if (meta.expected_sha256 && sha256 !== meta.expected_sha256) {
      throw makeError(400, '完整 ZIP 的 SHA-256 校验与预期不一致');
    }

    const changelog = overrides.changelog !== undefined ? overrides.changelog : meta.changelog;
    const withExe = overrides.with_exe !== undefined ? Boolean(overrides.with_exe) : meta.with_exe;
    const setLatest = overrides.set_latest !== undefined ? Boolean(overrides.set_latest) : meta.set_latest;

    const result = await publishRelease({
      root,
      version: meta.version,
      file: assembled,
      filename: meta.filename,
      changelog,
      minOs: meta.min_os,
      withExe,
      noLatest: !setLatest,
      moveSource: true,
      validateZip: true,
      precomputedHash: { bytes: written, sha256 },
      actor,
    });
    await fsp.rm(dir, { recursive: true, force: true }).catch(() => {});
    return result;
  } catch (err) {
    await fsp.unlink(assembled).catch(() => {});
    await withWriteLock(dir, async () => {
      const current = await readUploadMeta(dir).catch(() => null);
      if (current && current.committing) {
        current.committing = false;
        current.updated_at = new Date().toISOString();
        await atomicWriteJson(path.join(dir, 'meta.json'), current).catch(() => {});
      }
    }).catch(() => {});
    throw err;
  }
}

async function cancelUploadSession(root, uploadId) {
  const dir = uploadDir(root, uploadId);
  return withWriteLock(dir, async () => {
    const current = await readUploadMeta(dir).catch(() => null);
    if (current && current.committing) {
      throw makeError(409, '该上传会话正在校验提交中，无法取消');
    }
    await fsp.rm(dir, { recursive: true, force: true });
    return { cancelled: true, upload_id: uploadId };
  });
}

module.exports = {
  SEMVER,
  SAFE_ZIP,
  SHA256_RE,
  UPLOAD_ID_RE,
  MAX_ZIP_BYTES,
  MAX_EXE_BYTES,
  DEFAULT_CHUNK_BYTES,
  MAX_CHUNK_BYTES,
  MAX_CHANGELOG_LENGTH,
  UPLOAD_TTL_MS,
  FILE_LOCK_TIMEOUT_MS,
  FILE_LOCK_STALE_MS,
  FILE_LOCK_HEARTBEAT_MS,
  makeError,
  acquireFileLock,
  releaseFileLock,
  withWriteLock,
  parseSemver,
  compareSemver,
  normalizeChangelog,
  readManifest,
  publicRelease,
  resolvePackagePath,
  resolveExePath,
  selectLatestPublished,
  hashFileStreaming,
  atomicWriteJson,
  copyPackageAtomic,
  extractExeAsync,
  validateZipArchiveAsync,
  readRecentAudit,
  publishRelease,
  withdrawRelease,
  restoreRelease,
  setLatestRelease,
  updateChangelog,
  listReleases,
  cleanupExpiredUploads,
  initUploadSession,
  saveUploadChunk,
  commitUploadSession,
  cancelUploadSession,
};
