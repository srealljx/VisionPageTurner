'use strict';
// Independent SRTPVision software release distribution & admin management module.
// Release packages and manifest live in a dedicated directory, completely separated from archives/training/models.
const fs = require('fs');
const fsp = fs.promises;
const path = require('path');
const { pipeline } = require('stream/promises');
const { checkWriteOrigin } = require('./srtp_origin');
const store = require('./release_store');

const {
  SAFE_ZIP,
  SHA256_RE,
  MAX_ZIP_BYTES,
  DEFAULT_CHUNK_BYTES,
  parseSemver,
  compareSemver,
  readManifest,
  publicRelease,
  resolvePackagePath,
  resolveExePath,
  selectLatestPublished,
  readRecentAudit,
  withdrawRelease,
  restoreRelease,
  setLatestRelease,
  updateChangelog,
  cleanupExpiredUploads,
  initUploadSession,
  saveUploadChunk,
  commitUploadSession,
  cancelUploadSession,
} = store;

const MAX_JSON_BYTES = 64 * 1024;

async function readJsonBody(req, httpError, limit = MAX_JSON_BYTES) {
  let bytes = 0;
  const chunks = [];
  for await (const chunk of req) {
    bytes += chunk.length;
    if (bytes > limit) throw httpError(413, '请求体过大');
    chunks.push(chunk);
  }
  if (!bytes) return {};
  try {
    const val = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!val || typeof val !== 'object' || Array.isArray(val)) throw new Error();
    return val;
  } catch {
    throw httpError(400, '请求体不是合法的 JSON 对象');
  }
}

function register(router, options = {}) {
  const web = options.web;
  const { httpError, sendJson, requireUser } = web;
  const requireAdmin = web.requireAdmin || (req => {
    const user = requireUser(req);
    if (user.user_permission !== 'admin') throw httpError(403, '需要管理员权限');
    return user;
  });
  const releasesRoot = options.releasesRoot || path.resolve(__dirname,'../tmp/sample-releases');
  const chunkSize = options.chunkSize || DEFAULT_CHUNK_BYTES;
  const manifestPath = path.join(releasesRoot, 'releases.json');
  const packagesDir = path.join(releasesRoot, 'packages');

  // Cleanup stale incomplete staging directories on boot and periodically while running.
  let lastCleanupAt = Date.now();
  void cleanupExpiredUploads(releasesRoot).catch(() => {});
  function maybeCleanupExpired() {
    const now = Date.now();
    if (now - lastCleanupAt >= 60 * 60 * 1000) {
      lastCleanupAt = now;
      void cleanupExpiredUploads(releasesRoot).catch(() => {});
    }
  }

  function requireSrtp(req) {
    const user = requireUser(req);
    if (!['staff', 'admin'].includes(user.user_permission)) {
      throw httpError(403, '需要SRTP权限');
    }
    return user;
  }

  function loadSafe() {
    try {
      return readManifest(manifestPath);
    } catch {
      throw httpError(500, '软件版本清单不可读或已损坏');
    }
  }

  // ═══════════════ Public (staff / admin) download endpoints ═══════════════

  router.get('/api/srtp/releases/latest', (req, res) => {
    requireSrtp(req);
    const doc = loadSafe();
    const latest = selectLatestPublished(doc);
    return sendJson(res, 200, {
      ok: true,
      app_name: doc.app_name,
      release: latest ? publicRelease(latest) : null,
    });
  });

  router.get('/api/srtp/releases', (req, res) => {
    const user = requireSrtp(req);
    const doc = loadSafe();
    const published = doc.releases
      .filter(r => r.status === 'published')
      .sort((a, b) => compareSemver(b.version, a.version));
    const latest = selectLatestPublished(doc);
    return sendJson(res, 200, {
      ok: true,
      app_name: doc.app_name,
      latest_version: latest ? latest.version : null,
      can_manage: user.user_permission === 'admin',
      releases: published.map(publicRelease),
    });
  });

  const download = executable => async (req, res, params) => {
    requireSrtp(req);
    const version = params.version || '';
    if (!parseSemver(version)) throw httpError(400, '版本号格式无效');
    const doc = loadSafe();
    const release = doc.releases.find(r => r.version === version && r.status === 'published');
    const rel = executable ? release?.exe : release;
    if (!rel) throw httpError(404, '指定软件版本不存在或已撤回');
    if (!SHA256_RE.test(rel.sha256 || '') || !Number.isSafeInteger(rel.bytes) || rel.bytes <= 0) {
      throw httpError(500, '版本清单元数据异常');
    }
    const file = executable
      ? resolveExePath(packagesDir, version, rel.filename)
      : resolvePackagePath(packagesDir, rel.filename);
    if (!file) throw httpError(500, '发布包文件名配置无效');
    const info = await fsp.lstat(file).catch(() => null);
    if (!info || !info.isFile()) throw httpError(404, '发布包文件缺失，请联系管理员');
    if (info.size !== rel.bytes) throw httpError(500, '发布包文件大小与清单不一致');

    res.writeHead(200, {
      'Content-Type': executable ? 'application/octet-stream' : 'application/zip',
      'X-Content-Type-Options': 'nosniff',
      'Content-Length': rel.bytes,
      'Content-Disposition': `attachment; filename="${rel.filename}"`,
      'X-Content-SHA256': rel.sha256,
      'Cache-Control': 'no-store',
    });
    try {
      await pipeline(fs.createReadStream(file), res);
    } catch (err) {
      if (err && (err.code === 'ERR_STREAM_PREMATURE_CLOSE' || res.destroyed)) return;
      throw err;
    }
  };
  router.get('/api/srtp/releases/:version/download', download(false));
  router.get('/api/srtp/releases/:version/exe', download(true));

  // ═══════════════ Admin management endpoints ═══════════════

  router.get('/api/srtp/admin/releases', (req, res) => {
    requireAdmin(req);
    const doc = loadSafe();
    const all = [...doc.releases].sort((a, b) => compareSemver(b.version, a.version));
    const latest = selectLatestPublished(doc);
    return sendJson(res, 200, {
      ok: true,
      app_name: doc.app_name,
      latest_version: latest ? latest.version : null,
      chunk_size: chunkSize,
      max_zip_bytes: MAX_ZIP_BYTES,
      releases: all.map(publicRelease),
      audit: readRecentAudit(releasesRoot, 30),
    });
  });

  router.post('/api/srtp/admin/releases/uploads/init', async (req, res) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    maybeCleanupExpired();
    const body = await readJsonBody(req, httpError);
    const session = await initUploadSession(releasesRoot, body, admin, { chunkSize });
    return sendJson(res, 200, { ok: true, ...session });
  });

  router.post('/api/srtp/admin/releases/uploads/:upload_id/chunks/:chunk_index', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    requireAdmin(req);
    const uploadId = params.upload_id || '';
    const idxStr = params.chunk_index || '';
    if (!/^\d+$/.test(idxStr)) throw httpError(400, '分片序号无效');
    const chunkIndex = Number(idxStr);
    let expectedChunkSha256 = null;
    if (req.headers['x-chunk-sha256'] !== undefined) {
      expectedChunkSha256 = String(req.headers['x-chunk-sha256']).trim().toLowerCase();
      if (!expectedChunkSha256) throw httpError(400, '分片 SHA-256 格式无效');
    }
    const result = await saveUploadChunk(releasesRoot, uploadId, chunkIndex, req, { expectedChunkSha256 });
    return sendJson(res, 200, { ok: true, ...result });
  });

  router.post('/api/srtp/admin/releases/uploads/:upload_id/commit', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    const uploadId = params.upload_id || '';
    const body = await readJsonBody(req, httpError);
    const result = await commitUploadSession(releasesRoot, uploadId, admin, body);
    return sendJson(res, 200, {
      ok: true,
      release: publicRelease(result.release),
      latest_version: result.latest_version,
    });
  });

  router.post('/api/srtp/admin/releases/uploads/:upload_id/cancel', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    requireAdmin(req);
    await readJsonBody(req, httpError);
    const result = await cancelUploadSession(releasesRoot, params.upload_id || '');
    return sendJson(res, 200, { ok: true, ...result });
  });

  router.post('/api/srtp/admin/releases/:version/changelog', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    const body = await readJsonBody(req, httpError);
    if (typeof body.changelog !== 'string') throw httpError(400, '请提供更新说明文本');
    const result = await updateChangelog({
      root: releasesRoot,
      version: params.version || '',
      changelog: body.changelog,
      actor: admin,
    });
    return sendJson(res, 200, { ok: true, release: publicRelease(result.release) });
  });

  router.post('/api/srtp/admin/releases/:version/withdraw', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    await readJsonBody(req, httpError);
    const result = await withdrawRelease({
      root: releasesRoot,
      version: params.version || '',
      actor: admin,
    });
    return sendJson(res, 200, { ok: true, withdrawn: result.withdrawn, latest_version: result.latest_version });
  });

  router.post('/api/srtp/admin/releases/:version/restore', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    const body = await readJsonBody(req, httpError);
    const result = await restoreRelease({
      root: releasesRoot,
      version: params.version || '',
      setLatest: Boolean(body.set_latest),
      actor: admin,
    });
    return sendJson(res, 200, {
      ok: true,
      release: publicRelease(result.release),
      latest_version: result.latest_version,
    });
  });

  router.post('/api/srtp/admin/releases/:version/set-latest', async (req, res, params) => {
    checkWriteOrigin(req, httpError);
    const admin = requireAdmin(req);
    await readJsonBody(req, httpError);
    const result = await setLatestRelease({
      root: releasesRoot,
      version: params.version || '',
      actor: admin,
    });
    return sendJson(res, 200, { ok: true, latest_version: result.latest_version });
  });

  return { releasesRoot, manifestPath, packagesDir };
}

module.exports = {
  register,
  parseSemver,
  compareSemver,
  readManifest,
  resolvePackagePath,
  selectLatestPublished,
  SAFE_ZIP,
};
