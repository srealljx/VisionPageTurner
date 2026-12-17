'use strict';
// Isolated HTTP and store integration test.
const assert = require('assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const crypto = require('crypto');
const { execFileSync } = require('child_process');

const { register, compareSemver } = require('./releases');
const {
  cleanupExpiredUploads,
  acquireFileLock,
  releaseFileLock,
  withWriteLock,
} = require('./release_store');
const {
  publishRelease,
  withdrawRelease,
  restoreRelease,
  setLatestRelease,
  updateChangelog,
  listReleases,
} = require('./release_store');

const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'srtp-releases-test-'));
const releasesRoot = path.join(directory, 'releases');
const srcDir = path.join(directory, 'src');
fs.mkdirSync(srcDir, { recursive: true });

const routes = [];
const router = {
  get: (pattern, handler) => routes.push(['GET', pattern, handler]),
  post: (pattern, handler) => routes.push(['POST', pattern, handler]),
};
function error(status, message) { return Object.assign(Error(message), { statusCode: status }); }
const web = {
  httpError: error,
  sendJson: (res, status, payload) => {
    res.writeHead(status, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(payload));
  },
  requireUser: req => {
    const role = req.headers['x-test-role'];
    if (!role) throw error(401, 'login');
    return { id: role === 'admin' ? 99 : 1, nickname: role === 'admin' ? '管理员' : '测试', user_permission: role };
  },
  requireAdmin: req => {
    const user = web.requireUser(req);
    if (user.user_permission !== 'admin') throw error(403, '需要管理员权限');
    return user;
  },
};

// Use 512-byte chunks in test to exercise real multi-chunk uploads with small synthetic ZIPs.
register(router, { web, releasesRoot, chunkSize: 512 });

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const parts = url.pathname.split('/');
  const match = routes.find(([method, pattern]) =>
    method === req.method && pattern.split('/').length === parts.length &&
    pattern.split('/').every((part, i) => part.startsWith(':') || part === parts[i]));
  if (!match) { res.writeHead(404); return res.end(); }
  const params = {};
  match[1].split('/').forEach((part, i) => { if (part.startsWith(':')) params[part.slice(1)] = decodeURIComponent(parts[i]); });
  Promise.resolve().then(() => match[2](req, res, params, url)).catch(err => {
    if (!res.headersSent) web.sendJson(res, err.statusCode || 500, { ok: false, error: err.message });
    else res.end();
  });
});

function buildZip(zipPath, entries) {
  const python = process.env.SRTP_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const script = [
    'import json, sys, zipfile, base64',
    'dst = sys.argv[1]',
    'items = json.loads(sys.argv[2])',
    'with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_STORED) as z:',
    '    for name, b64 in items:',
    '        z.writestr(name, base64.b64decode(b64))',
  ].join('\n');
  const encoded = entries.map(([name, buf]) => [name, Buffer.from(buf).toString('base64')]);
  execFileSync(python, ['-I', '-c', script, zipPath, JSON.stringify(encoded)]);
}

async function main() {
  // 1. Semver comparison (including multi-digit 1.10.0 > 1.9.0)
  assert.ok(compareSemver('1.10.0', '1.9.0') > 0);
  assert.ok(compareSemver('1.1.0', '1.0.2') > 0);
  assert.equal(compareSemver('1.1.0', '1.1.0'), 0);

  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = 'http://127.0.0.1:' + server.address().port;

  async function request(route, { method = 'GET', role = 'staff', headers = {}, body } = {}) {
    const reqHeaders = { ...headers };
    if (role) reqHeaders['x-test-role'] = role;
    let payload = body;
    if (body !== undefined && !Buffer.isBuffer(body) && typeof body !== 'string') {
      reqHeaders['content-type'] = 'application/json';
      payload = JSON.stringify(body);
    }
    const reply = await fetch(base + route, { method, headers: reqHeaders, body: payload });
    const data = Buffer.from(await reply.arrayBuffer());
    return { status: reply.status, headers: reply.headers, data, json: () => JSON.parse(data) };
  }

  // 2. Auth gates (public download + admin APIs + Origin check)
  assert.equal((await request('/api/srtp/releases/latest', { role: null })).status, 401);
  assert.equal((await request('/api/srtp/releases/latest', { role: 'user' })).status, 403);
  assert.equal((await request('/api/srtp/releases', { role: null })).status, 401);
  assert.equal((await request('/api/srtp/releases', { role: 'user' })).status, 403);
  assert.equal((await request('/api/srtp/admin/releases', { role: null })).status, 401);
  assert.equal((await request('/api/srtp/admin/releases', { role: 'staff' })).status, 403);
  assert.equal((await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST', role: 'staff', body: { version: '1.0.0', total_bytes: 10 },
  })).status, 403);
  assert.equal((await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST', role: 'admin', headers: { origin: 'https://evil.example' },
    body: { version: '1.0.0', total_bytes: 10 },
  })).status, 403);

  // 3. Empty releases state & can_manage flag
  const emptyLatest = await request('/api/srtp/releases/latest');
  assert.equal(emptyLatest.status, 200);
  assert.equal(emptyLatest.json().release, null);
  const staffList = await request('/api/srtp/releases', { role: 'staff' });
  assert.equal(staffList.status, 200);
  assert.equal(staffList.json().can_manage, false);
  assert.deepEqual(staffList.json().releases, []);
  const adminPublicList = await request('/api/srtp/releases', { role: 'admin' });
  assert.equal(adminPublicList.json().can_manage, true);

  // 4. Publish 1.9.0 and 1.10.0 via CLI helper (backwards compatibility)
  const zip9 = path.join(srcDir, 'SRTPVision-1.9.0-win64.zip');
  const zip10 = path.join(srcDir, 'SRTPVision-1.10.0-win64.zip');
  fs.writeFileSync(zip9, Buffer.from('PK\x03\x04fake-zip-1.9.0-payload'));
  buildZip(zip10, [['SRTPVision-1.10.0-win64/SRTPVision.exe', Buffer.from('MZ-test')]]);

  const pub9 = await publishRelease({ root: releasesRoot, version: '1.9.0', file: zip9, changelog: '1.9.0 更新' });
  const pub10 = await publishRelease({ root: releasesRoot, version: '1.10.0', file: zip10, withExe: true, changelog: '1.10.0 更新' });
  assert.equal(pub10.latest_version, '1.10.0');

  const latest = await request('/api/srtp/releases/latest');
  assert.equal(latest.status, 200);
  assert.equal(latest.json().release.version, '1.10.0');
  assert.equal(latest.json().release.sha256, pub10.release.sha256);

  const listRes = await request('/api/srtp/releases');
  assert.deepEqual(listRes.json().releases.map(r => r.version), ['1.10.0', '1.9.0']);

  // 5. Streaming download & SHA-256 verification + path traversal protection
  assert.equal((await request('/api/srtp/releases/..%2Freleases.json/download')).status, 400);
  assert.equal((await request('/api/srtp/releases/9.9.9/download')).status, 404);
  const dl10 = await request('/api/srtp/releases/1.10.0/download');
  assert.equal(dl10.status, 200);
  assert.equal(crypto.createHash('sha256').update(dl10.data).digest('hex'), pub10.release.sha256);
  assert.equal(dl10.headers.get('x-content-sha256'), pub10.release.sha256);

  const exeUrl = '/api/srtp/releases/1.10.0/exe';
  assert.equal((await request(exeUrl, { role: null })).status, 401);
  assert.equal((await request(exeUrl, { role: 'user' })).status, 403);
  assert.equal((await request('/api/srtp/releases/1.9.0/exe')).status, 404);
  const program = await request(exeUrl);
  assert.equal(program.status, 200);
  assert.equal(program.data.toString(), 'MZ-test');
  assert.equal(crypto.createHash('sha256').update(program.data).digest('hex'), latest.json().release.exe.sha256);
  assert.match(program.headers.get('content-disposition'), /win64[.]exe/);

  // 6. Missing package file on disk -> 404
  fs.unlinkSync(pub9.packagePath);
  assert.equal((await request('/api/srtp/releases/1.9.0/download')).status, 404);
  await publishRelease({ root: releasesRoot, version: '1.9.0', file: zip9, changelog: '1.9.0 更新', noLatest: true });

  // 7. Withdraw / restore / set-latest / edit-changelog via CLI
  const wd = await withdrawRelease({ root: releasesRoot, version: '1.10.0' });
  assert.equal((await request(exeUrl)).status, 404);
  assert.equal(wd.latest_version, '1.9.0');
  assert.equal((await request('/api/srtp/releases/latest')).json().release.version, '1.9.0');
  assert.equal((await request('/api/srtp/releases/1.10.0/download')).status, 404);
  assert.deepEqual((await request('/api/srtp/releases')).json().releases.map(r => r.version), ['1.9.0']);

  const rst = await restoreRelease({ root: releasesRoot, version: '1.10.0' });
  assert.equal(rst.release.status, 'published');
  assert.equal(rst.latest_version, '1.9.0');
  const sw = await setLatestRelease({ root: releasesRoot, version: '1.10.0' });
  assert.equal(sw.latest_version, '1.10.0');
  const edCli = await updateChangelog({ root: releasesRoot, version: '1.9.0', changelog: '1.9.0 CLI 修改说明' });
  assert.equal(edCli.release.changelog, '1.9.0 CLI 修改说明');
  assert.equal(listReleases(releasesRoot).releases.length, 2);

  // 8. Admin chunked upload -> automatic EXE extraction -> SHA-256 -> publish (v1.11.0)
  const zip11Path = path.join(srcDir, 'SRTPVision-1.11.0-win64.zip');
  const exePayload = Buffer.concat([Buffer.from('MZ'), Buffer.alloc(1300, 0x41)]);
  buildZip(zip11Path, [
    ['SRTPVision-1.11.0-win64/SRTPVision.exe', exePayload],
    ['SRTPVision-1.11.0-win64/README.txt', Buffer.from('SRTPVision 1.11.0 guide')],
  ]);
  const zip11Buf = fs.readFileSync(zip11Path);
  const zip11Sha = crypto.createHash('sha256').update(zip11Buf).digest('hex');
  const exe11Sha = crypto.createHash('sha256').update(exePayload).digest('hex');

  const initRes = await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST',
    role: 'admin',
    headers: { origin: 'https://example.test' },
    body: {
      version: '1.11.0',
      filename: 'SRTPVision-1.11.0-win64.zip',
      total_bytes: zip11Buf.length,
      expected_sha256: zip11Sha,
      with_exe: true,
      set_latest: true,
      changelog: '1.11.0 网页后台发布测试\r\n第二行',
    },
  });
  assert.equal(initRes.status, 200);
  const { upload_id: uploadId, chunk_size: cSize, chunk_count: cCount } = initRes.json();
  assert.ok(cCount >= 3, `Expected >= 3 chunks, got ${cCount}`);

  // Commit before uploading all chunks must fail with 400
  assert.equal((await request(`/api/srtp/admin/releases/uploads/${uploadId}/commit`, {
    method: 'POST', role: 'admin', body: {},
  })).status, 400);

  // Bad chunk SHA-256 must fail with 400
  const chunk0 = zip11Buf.subarray(0, cSize);
  assert.equal((await request(`/api/srtp/admin/releases/uploads/${uploadId}/chunks/0`, {
    method: 'POST', role: 'admin',
    headers: { 'x-chunk-sha256': '0'.repeat(64) },
    body: chunk0,
  })).status, 400);

  // Upload all chunks (including re-uploading chunk 0 idempotently)
  for (let i = 0; i < cCount; i++) {
    const slice = zip11Buf.subarray(i * cSize, Math.min(zip11Buf.length, (i + 1) * cSize));
    const sliceSha = crypto.createHash('sha256').update(slice).digest('hex');
    const up = await request(`/api/srtp/admin/releases/uploads/${uploadId}/chunks/${i}`, {
      method: 'POST', role: 'admin',
      headers: { 'x-chunk-sha256': sliceSha },
      body: slice,
    });
    assert.equal(up.status, 200);
    assert.equal(up.json().sha256, sliceSha);
  }

  const commitRes = await request(`/api/srtp/admin/releases/uploads/${uploadId}/commit`, {
    method: 'POST', role: 'admin', headers: { origin: 'https://example.test' }, body: {},
  });
  assert.equal(commitRes.status, 200);
  const rel11 = commitRes.json().release;
  assert.equal(rel11.version, '1.11.0');
  assert.equal(rel11.sha256, zip11Sha);
  assert.equal(rel11.changelog, '1.11.0 网页后台发布测试\n第二行');
  assert.equal(rel11.exe.sha256, exe11Sha);
  assert.equal(rel11.exe.bytes, exePayload.length);
  assert.equal(commitRes.json().latest_version, '1.11.0');

  // Verify public download of newly uploaded ZIP and extracted EXE
  const dl11Exe = await request('/api/srtp/releases/1.11.0/exe');
  assert.equal(dl11Exe.status, 200);
  assert.equal(crypto.createHash('sha256').update(dl11Exe.data).digest('hex'), exe11Sha);

  // 9. Duplicate version conflict rejected at init (409)
  assert.equal((await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST', role: 'admin',
    body: { version: '1.11.0', filename: 'SRTPVision-1.11.0-win64.zip', total_bytes: 100 },
  })).status, 409);

  // 10. Malformed ZIP (missing MZ header in EXE) rejected at commit without publishing
  const badZipPath = path.join(srcDir, 'SRTPVision-1.12.0-win64.zip');
  buildZip(badZipPath, [['SRTPVision-1.12.0-win64/SRTPVision.exe', Buffer.from('NOT-AN-EXE')]]);
  const badBuf = fs.readFileSync(badZipPath);
  const badInit = await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST', role: 'admin',
    body: { version: '1.12.0', filename: 'SRTPVision-1.12.0-win64.zip', total_bytes: badBuf.length, with_exe: true },
  });
  const badId = badInit.json().upload_id;
  for (let i = 0; i < badInit.json().chunk_count; i++) {
    const slice = badBuf.subarray(i * badInit.json().chunk_size, Math.min(badBuf.length, (i + 1) * badInit.json().chunk_size));
    assert.equal((await request(`/api/srtp/admin/releases/uploads/${badId}/chunks/${i}`, {
      method: 'POST', role: 'admin', body: slice,
    })).status, 200);
  }
  const badCommit = await request(`/api/srtp/admin/releases/uploads/${badId}/commit`, {
    method: 'POST', role: 'admin', body: {},
  });
  assert.equal(badCommit.status, 400);
  assert.match(badCommit.json().error, /MZ/);
  assert.equal((await request(`/api/srtp/admin/releases/uploads/${badId}/cancel`, {
    method: 'POST', role: 'admin', body: {},
  })).status, 200);

  // 11. Admin HTTP: edit historical changelog, rollback via set-latest, withdraw, restore, inspect audit
  const editRes = await request('/api/srtp/admin/releases/1.10.0/changelog', {
    method: 'POST', role: 'admin',
    body: { changelog: '1.10.0 历史说明已在线修正' },
  });
  assert.equal(editRes.status, 200);
  assert.equal(editRes.json().release.changelog, '1.10.0 历史说明已在线修正');
  assert.ok(editRes.json().release.changelog_updated_at);

  // Rollback latest_version from 1.11.0 to 1.10.0
  const rollbackRes = await request('/api/srtp/admin/releases/1.10.0/set-latest', {
    method: 'POST', role: 'admin', body: {},
  });
  assert.equal(rollbackRes.status, 200);
  assert.equal(rollbackRes.json().latest_version, '1.10.0');
  assert.equal((await request('/api/srtp/releases/latest')).json().release.version, '1.10.0');

  // Withdraw 1.10.0 -> latest automatically falls back to 1.11.0 (highest remaining published)
  const wdHttp = await request('/api/srtp/admin/releases/1.10.0/withdraw', {
    method: 'POST', role: 'admin', body: {},
  });
  assert.equal(wdHttp.status, 200);
  assert.equal(wdHttp.json().latest_version, '1.11.0');

  // Editing changelog on a withdrawn version is still permitted
  const editWd = await request('/api/srtp/admin/releases/1.10.0/changelog', {
    method: 'POST', role: 'admin',
    body: { changelog: '1.10.0 撤回原因补充说明' },
  });
  assert.equal(editWd.status, 200);
  assert.equal(editWd.json().release.changelog, '1.10.0 撤回原因补充说明');

  // Admin list sees both published and withdrawn + audit log
  const adminList = await request('/api/srtp/admin/releases', { role: 'admin' });
  assert.equal(adminList.status, 200);
  assert.deepEqual(adminList.json().releases.map(r => [r.version, r.status]), [
    ['1.11.0', 'published'],
    ['1.10.0', 'withdrawn'],
    ['1.9.0', 'published'],
  ]);
  assert.ok(adminList.json().audit.length >= 5);

  // Restore withdrawn 1.10.0 via HTTP (keeps files on disk, checks SHA-256)
  const restoreHttp = await request('/api/srtp/admin/releases/1.10.0/restore', {
    method: 'POST', role: 'admin', body: { set_latest: false },
  });
  assert.equal(restoreHttp.status, 200);
  assert.equal(restoreHttp.json().release.status, 'published');
  assert.equal(restoreHttp.json().latest_version, '1.11.0');
  assert.equal((await request('/api/srtp/releases/1.10.0/exe')).status, 200);

  // 12. Expired staging upload cleanup
  const staleDir = path.join(releasesRoot, 'staging', 'a'.repeat(32));
  fs.mkdirSync(staleDir, { recursive: true });
  fs.writeFileSync(path.join(staleDir, 'meta.json'), JSON.stringify({ updated_at: '2020-01-01T00:00:00.000Z' }));
  const cleaned = await cleanupExpiredUploads(releasesRoot, 1000);
  assert.equal(cleaned, 1);
  assert.equal(fs.existsSync(staleDir), false);

  // 13. Regression checks: whitespace X-Chunk-SHA256 -> 400, same-version different filename -> 409, cancel while committing -> 409
  const wsInit = await request('/api/srtp/admin/releases/uploads/init', {
    method: 'POST', role: 'admin',
    body: { version: '1.12.0', filename: 'SRTPVision-1.12.0-win64.zip', total_bytes: 16, with_exe: false },
  });
  assert.equal(wsInit.status, 200);
  const wsUid = wsInit.json().upload_id;
  const wsChunk = await request(`/api/srtp/admin/releases/uploads/${wsUid}/chunks/0`, {
    method: 'POST', role: 'admin',
    headers: { 'Content-Type': 'application/octet-stream', 'X-Chunk-SHA256': '   ' },
    body: Buffer.alloc(16, 1),
  });
  assert.equal(wsChunk.status, 400);
  const metaFile = path.join(releasesRoot, 'staging', wsUid, 'meta.json');
  const metaDoc = JSON.parse(fs.readFileSync(metaFile, 'utf8'));
  metaDoc.committing = true;
  fs.writeFileSync(metaFile, JSON.stringify(metaDoc));
  const cancelCommitting = await request(`/api/srtp/admin/releases/uploads/${wsUid}/cancel`, {
    method: 'POST', role: 'admin', body: {},
  });
  assert.equal(cancelCommitting.status, 409);
  metaDoc.committing = false;
  fs.writeFileSync(metaFile, JSON.stringify(metaDoc));
  assert.equal((await request(`/api/srtp/admin/releases/uploads/${wsUid}/cancel`, { method: 'POST', role: 'admin', body: {} })).status, 200);
  // Cross-process lock file must be cleaned up after writes
  assert.equal(fs.existsSync(path.join(releasesRoot, '.release-store.lock')), false);

  // 14. Cross-process file lock regression tests (live PID protection, owner-verified release, dead/stale reclaim, heartbeat)
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const findDeadPid = () => {
    const childPid = Number(
      execFileSync(process.execPath, ['-e', 'process.stdout.write(String(process.pid))'], {
        encoding: 'utf8',
      }).trim(),
    );
    if (Number.isInteger(childPid) && childPid > 0) {
      try {
        process.kill(childPid, 0);
      } catch (err) {
        if (err && err.code === 'ESRCH') return childPid;
      }
    }
    for (let candidate = 999999; candidate > 100000; candidate -= 7919) {
      try {
        process.kill(candidate, 0);
      } catch (err) {
        if (err && err.code === 'ESRCH') return candidate;
      }
    }
    throw new Error('Unable to find a dead PID for lock regression test');
  };

  const lockRoot = path.join(directory, 'lock-regression');

  // Case A: An aged lock (> staleMs) held by a LIVE PID (process.pid) is NOT stolen and times out with 409
  {
    const dirA = path.join(lockRoot, 'case-a');
    fs.mkdirSync(dirA, { recursive: true });
    const lockPathA = path.join(dirA, '.release-store.lock');
    const liveToken = crypto.randomUUID();
    const tenMinAgo = new Date(Date.now() - 10 * 60 * 1000);
    fs.writeFileSync(lockPathA, JSON.stringify({
      token: liveToken,
      pid: process.pid,
      hostname: os.hostname(),
      acquired_at: tenMinAgo.toISOString(),
      updated_at: tenMinAgo.toISOString(),
    }) + '\n', 'utf8');
    fs.utimesSync(lockPathA, tenMinAgo, tenMinAgo);

    await assert.rejects(
      () => acquireFileLock(dirA, { staleMs: 50, timeoutMs: 160, pollMs: 25 }),
      err => err && err.statusCode === 409,
    );
    assert.equal(fs.existsSync(lockPathA), true);
    assert.equal(JSON.parse(fs.readFileSync(lockPathA, 'utf8')).token, liveToken);

    await assert.rejects(
      () => withWriteLock(dirA, async () => 'should-not-run', { staleMs: 50, timeoutMs: 120, pollMs: 25 }),
      err => err && err.statusCode === 409,
    );
    assert.equal(fs.existsSync(lockPathA), true);
    assert.equal(JSON.parse(fs.readFileSync(lockPathA, 'utf8')).token, liveToken);
  }

  // Case B: If lock file on disk is replaced with a different owner token before holder A exits, holder A's release does NOT delete holder B's lock
  {
    const dirB = path.join(lockRoot, 'case-b');
    const lockPathB = path.join(dirB, '.release-store.lock');
    const tokenB = crypto.randomUUID();
    let tokenA = null;
    await withWriteLock(dirB, async lockA => {
      tokenA = lockA.token;
      const diskA = JSON.parse(fs.readFileSync(lockPathB, 'utf8'));
      assert.equal(diskA.token, tokenA);
      assert.equal(diskA.pid, process.pid);
      assert.equal(diskA.hostname, os.hostname());
      assert.ok(diskA.acquired_at && diskA.updated_at);

      // Simulate holder B now owning the lock file on disk
      const nowIso = new Date().toISOString();
      fs.writeFileSync(lockPathB, JSON.stringify({
        token: tokenB,
        pid: process.pid,
        hostname: os.hostname(),
        acquired_at: nowIso,
        updated_at: nowIso,
      }) + '\n', 'utf8');
    }, { heartbeatMs: 40 });

    assert.equal(fs.existsSync(lockPathB), true);
    assert.equal(JSON.parse(fs.readFileSync(lockPathB, 'utf8')).token, tokenB);
    // Direct release with holder A's stale token must also refuse to unlink holder B's lock
    assert.equal(await releaseFileLock(lockPathB, tokenA), false);
    assert.equal(fs.existsSync(lockPathB), true);
    assert.equal(JSON.parse(fs.readFileSync(lockPathB, 'utf8')).token, tokenB);
    // Release with holder B's token removes the lock cleanly
    assert.equal(await releaseFileLock(lockPathB, tokenB), true);
    assert.equal(fs.existsSync(lockPathB), false);
  }

  // Case C: Dead PID lock, stale corrupted lock, and stale different-host lock are reclaimed cleanly, and normal release cleans up
  {
    // C1: Dead PID on same host is reclaimed immediately even when lock file is fresh (< staleMs)
    const dirC1 = path.join(lockRoot, 'case-c-dead-pid');
    fs.mkdirSync(dirC1, { recursive: true });
    const lockPathC1 = path.join(dirC1, '.release-store.lock');
    const deadPid = findDeadPid();
    const deadToken = crypto.randomUUID();
    const nowIso = new Date().toISOString();
    fs.writeFileSync(lockPathC1, JSON.stringify({
      token: deadToken,
      pid: deadPid,
      hostname: os.hostname(),
      acquired_at: nowIso,
      updated_at: nowIso,
    }) + '\n', 'utf8');

    const resC1 = await withWriteLock(dirC1, async lock => {
      const disk = JSON.parse(fs.readFileSync(lockPathC1, 'utf8'));
      assert.equal(disk.token, lock.token);
      assert.notEqual(disk.token, deadToken);
      assert.equal(disk.pid, process.pid);
      assert.equal(disk.hostname, os.hostname());
      return 'reclaimed-dead';
    }, { staleMs: 60000, timeoutMs: 1000, pollMs: 20 });
    assert.equal(resC1, 'reclaimed-dead');
    assert.deepEqual(fs.readdirSync(dirC1), []);

    // C2: Corrupted lock is NOT reclaimed while fresh, but IS reclaimed once older than staleMs
    const dirC2 = path.join(lockRoot, 'case-c-corrupt');
    fs.mkdirSync(dirC2, { recursive: true });
    const lockPathC2 = path.join(dirC2, '.release-store.lock');
    fs.writeFileSync(lockPathC2, '{truncated-json', 'utf8');

    await assert.rejects(
      () => acquireFileLock(dirC2, { staleMs: 5000, timeoutMs: 120, pollMs: 20 }),
      err => err && err.statusCode === 409,
    );
    const oldDate = new Date(Date.now() - 10 * 1000);
    fs.utimesSync(lockPathC2, oldDate, oldDate);
    const lockC2 = await acquireFileLock(dirC2, { staleMs: 50, timeoutMs: 1000, pollMs: 20 });
    try {
      const disk = JSON.parse(fs.readFileSync(lockPathC2, 'utf8'));
      assert.equal(disk.token, lockC2.token);
      assert.equal(disk.pid, process.pid);
    } finally {
      assert.equal(await releaseFileLock(lockC2), true);
    }
    assert.deepEqual(fs.readdirSync(dirC2), []);

    // C3: Different-host lock is NOT reclaimed while fresh, but IS reclaimed once older than staleMs
    const dirC3 = path.join(lockRoot, 'case-c-remote');
    fs.mkdirSync(dirC3, { recursive: true });
    const lockPathC3 = path.join(dirC3, '.release-store.lock');
    fs.writeFileSync(lockPathC3, JSON.stringify({
      token: crypto.randomUUID(),
      pid: process.pid,
      hostname: `${os.hostname()}-other-host`,
      acquired_at: nowIso,
      updated_at: nowIso,
    }) + '\n', 'utf8');

    await assert.rejects(
      () => acquireFileLock(dirC3, { staleMs: 5000, timeoutMs: 120, pollMs: 20 }),
      err => err && err.statusCode === 409,
    );
    fs.utimesSync(lockPathC3, oldDate, oldDate);
    const lockC3 = await acquireFileLock(dirC3, { staleMs: 50, timeoutMs: 1000, pollMs: 20 });
    assert.equal(await releaseFileLock(lockC3.lockPath, lockC3.token), true);
    assert.deepEqual(fs.readdirSync(dirC3), []);
  }

  // Case D: Heartbeat keeps mtime fresh while lock is held and stops cleanly on release
  {
    const dirD = path.join(lockRoot, 'case-d-heartbeat');
    const lockD = await acquireFileLock(dirD, { staleMs: 5000, timeoutMs: 1000, heartbeatMs: 30 });
    try {
      const past = new Date(Date.now() - 10 * 1000);
      fs.utimesSync(lockD.lockPath, past, past);
      const beforeMtime = fs.statSync(lockD.lockPath).mtimeMs;
      await sleep(140);
      const afterMtime = fs.statSync(lockD.lockPath).mtimeMs;
      assert.ok(afterMtime > beforeMtime, `Expected heartbeat to refresh mtime (${afterMtime} > ${beforeMtime})`);
      assert.ok(Date.now() - afterMtime < 2000, `Expected refreshed mtime near now, lag=${Date.now() - afterMtime}ms`);
    } finally {
      assert.equal(await releaseFileLock(lockD), true);
    }
    assert.equal(fs.existsSync(lockD.lockPath), false);
    await sleep(80);
    assert.equal(fs.existsSync(lockD.lockPath), false);
  }

  console.log('PASS: server releases public + admin APIs, chunked upload, async EXE extraction, rollback/withdraw/restore, changelog editing, audit & cross-process file lock');
}

main().catch(err => { console.error(err); process.exitCode = 1; }).finally(async () => {
  await new Promise(resolve => server.close(resolve));
  if (!fs.realpathSync(directory).startsWith(fs.realpathSync(os.tmpdir()) + path.sep)) throw Error('Unexpected cleanup path');
  fs.rmSync(directory, { recursive: true, force: true });
});
