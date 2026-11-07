import { createHash } from 'node:crypto'

export const DEMO_USER = 'undo'

/** The Authorization header a browser sends for the password, hashed so the template never holds it. */
export function expectedHash(password: string): string {
  const header = 'Basic ' + Buffer.from(`${DEMO_USER}:${password}`).toString('base64')
  return createHash('sha256').update(header).digest('hex')
}

/**
 * CloudFront Function that puts one shared password in front of the site.
 *
 * Three kinds of request pass without it:
 * - Bearer tokens on /v1/me/ and /v1/ops/: the app's own Authorization header replaces the browser's
 *   Basic one, so signed-in calls can't carry the password. The API checks these tokens itself.
 *   Nowhere else: a made-up token must not reach /sandbox/*, which issues real tokens.
 * - /sandbox/partner/: the worker's calls, HMAC-signed and checked by the API.
 * - The PWA files: browsers fetch the manifest without credentials, so a 401 here blocks install.
 */
export function demoPasswordCode(password: string): string {
  return `
var crypto = require('crypto');
var EXPECTED = '${expectedHash(password)}';
var OPEN = ['/manifest.webmanifest', '/sw.js', '/undo-logo.svg', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'];

function handler(event) {
  var request = event.request;
  var header = request.headers.authorization ? request.headers.authorization.value : '';
  if (header.indexOf('Bearer ') === 0 && (request.uri.indexOf('/v1/me/') === 0 || request.uri.indexOf('/v1/ops/') === 0)) return request;
  if (request.uri.indexOf('/sandbox/partner/') === 0) return request;
  if (OPEN.indexOf(request.uri) !== -1) return request;
  if (header && crypto.createHash('sha256').update(header).digest('hex') === EXPECTED) return request;
  return {
    statusCode: 401,
    statusDescription: 'Unauthorized',
    headers: { 'www-authenticate': { value: 'Basic realm="Undo demo"' } },
  };
}
`
}
