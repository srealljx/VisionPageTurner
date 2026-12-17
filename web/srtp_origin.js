'use strict';

const ALLOWED_ORIGINS = new Set(['https://example.test', 'https://www.example.test']);

function checkWriteOrigin(req, httpError) {
  const origin = req.headers.origin;
  if (origin !== undefined && !ALLOWED_ORIGINS.has(origin)) {
    throw httpError(403, '来源不允许');
  }
}

module.exports = {checkWriteOrigin};
