// Dedicated TestFlight App only. No gh account, environment token or seat fallback.
import { sign } from 'node:crypto';
import { resolveIsolatedTestflightKey } from './testflight_infisical_key.mjs';
export const APP_ID = 5840817;
export const INSTALLATION_ID = 183854416;
const API = 'https://api.github.com';
const refusalLabels = new WeakMap();
const failedReadRevocations = new WeakSet();
const refusal = (label = 'other-or-unverified') => {
  const error = new Error('dedicated-testflight-service-auth-unavailable');
  refusalLabels.set(error, label);
  return error;
};
// Only errors created by this adapter can carry its fixed diagnostic labels.
export function serviceGitHubRefusalLabel(error) { return refusalLabels.get(error); }
export function serviceGitHubReadRevocationFailed(error) { return failedReadRevocations.has(error); }
const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const positiveId = value => Number.isSafeInteger(value) && value > 0;
function parseGitHubApp(value) {
  if (!record(value) || !positiveId(value.id)) throw refusal('app-metadata-invalid');
  return { id: value.id };
}
function parseGitHubInstallation(value) {
  if (!record(value) || !positiveId(value.app_id) || !record(value.account)
      || typeof value.account.login !== 'string' || !value.account.login) {
    throw refusal('installation-metadata-invalid');
  }
  const suspendedAt = value.suspended_at;
  if (suspendedAt !== null && (typeof suspendedAt !== 'string' || !Number.isFinite(Date.parse(suspendedAt)))) {
    throw refusal('installation-suspension-state-invalid');
  }
  return { appId: value.app_id, login: value.account.login, suspendedAt };
}
export function makeServiceGitHub({ key = resolveIsolatedTestflightKey, fetchImpl = fetch, now = Date.now, budgetMs = 8 * 60 * 1000 } = {}) {
  const deadline = now() + budgetMs;
  // One resolver promise per run-scoped adapter, including a failed resolution.
  // Private key stays in memory, never on disk; every GitHub call still verifies
  // App/installation and mints/revokes its own repository-scoped token.
  let keyPromise;
  const runKey = () => keyPromise ??= Promise.resolve().then(() => key());
  async function request(route, auth, method = 'GET', body, onSend, failureLabel = 'repository-request-failed') {
    const remaining = route === '/installation/token' ? 10000 : Math.min(30000, deadline - now());
    if (remaining <= 0) throw refusal('service-budget-exhausted');
    try {
      const options = { method, redirect: 'error', signal: AbortSignal.timeout(Math.max(1, Math.floor(remaining))),
        headers: { Authorization: `Bearer ${auth}`, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'swu-testflight-automation', 'Content-Type': 'application/json' },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }) };
      onSend?.();
      const response = await fetchImpl(API + route, options);
      if (!response.ok) { const e = refusal(); e.notFound = response.status === 404; e.status = response.status; throw e; }
      return response.status === 204 ? null : await response.json();
    } catch (e) { const safe = refusal(failureLabel); safe.notFound = e.notFound === true; safe.status = e.status; throw safe; }
  }
  return async function github(route, { method = 'GET', body } = {}) {
    let token, result, failure, revokeFailed = false, dispatchAttempted = false, dispatchAccepted = false;
    try {
      const routePath = route.split('?')[0];
      // Never let encoded separators or dot segments change path interpretation.
      if (/%(?:2e|2f|5c|23|25)/i.test(routePath)) throw refusal();
      const m = /^repos\/Simple-With-Us\/([A-Za-z0-9_.-]+)(?:\/|$)/.exec(route);
      if (!m || !new URL(API + '/' + route).pathname.startsWith('/repos/Simple-With-Us/' + m[1] + '/') || route.split(/[/?]/).some(s => s === '..' || s === '.') || /[\\\s#]/.test(route)) throw refusal();
      const write = method !== 'GET';
      if (write && (method !== 'POST' || !/^repos\/Simple-With-Us\/[A-Za-z0-9_.-]+\/actions\/workflows\/[A-Za-z0-9_.-]+\/dispatches$/.test(route))) throw refusal();
      const t = Math.floor(now() / 1000), enc = v => Buffer.from(JSON.stringify(v)).toString('base64url');
      const unsigned = enc({ alg: 'RS256', typ: 'JWT' }) + '.' + enc({ iat: t - 30, exp: t + 300, iss: APP_ID });
      if (deadline <= now()) throw refusal('service-budget-exhausted');
      const jwt = unsigned + '.' + sign('RSA-SHA256', Buffer.from(unsigned), await runKey()).toString('base64url');
      const app = parseGitHubApp(await request('/app', jwt, 'GET', undefined, undefined, 'app-metadata-unavailable'));
      if (app.id !== APP_ID) throw refusal('app-identity-mismatch');
      const install = parseGitHubInstallation(await request(`/app/installations/${INSTALLATION_ID}`, jwt, 'GET', undefined, undefined, 'installation-metadata-unavailable'));
      if (install.appId !== APP_ID || install.login !== 'Simple-With-Us') throw refusal('installation-identity-mismatch');
      if (install.suspendedAt !== null) throw refusal('installation-suspended');
      // The organization chooses the installation's scope. Only the exact
      // repository and permissions proved by this call's token permit its use.
      const permissions = { contents: 'read', metadata: 'read', checks: 'read', actions_variables: 'read', actions: write ? 'write' : 'read' };
      const minted = await request(`/app/installations/${INSTALLATION_ID}/access_tokens`, jwt, 'POST', { repositories: [m[1]], permissions }, undefined, 'repository-token-request-failed');
      token = minted?.token;
      if (typeof token !== 'string' || !token || !Number.isFinite(Date.parse(minted.expires_at)) || Date.parse(minted.expires_at) <= now() || !Array.isArray(minted.repositories) || minted.repositories.length !== 1 || minted.repositories[0]?.full_name !== `Simple-With-Us/${m[1]}` || Object.entries(minted.permissions || {}).some(([k,v]) => permissions[k] !== v) || Object.entries(permissions).some(([k,v]) => minted.permissions?.[k] !== v)) throw refusal('repository-token-scope-unverified');
      result = await request('/' + route, token, method, body, () => { dispatchAttempted = write; });
      dispatchAccepted = write;
    } catch (e) {
      const label = serviceGitHubRefusalLabel(e);
      failure = refusal(label);
      // Callers can only interpret a missing resource on the route they asked
      // to read, never a 404 from App/installation metadata or token minting.
      failure.notFound = label === 'repository-request-failed' && e.notFound === true;
      failure.status = e.status;
    }
    finally { if (token) { try { await request('/installation/token', token, 'DELETE'); } catch { revokeFailed = true; } } }
    if (method !== 'GET') {
      if (failure) { failure.dispatchOutcome = !dispatchAttempted ? 'not-attempted' : [400,401,403,404,422].includes(failure.status) ? 'rejected' : 'unknown'; failure.revocationFailed = revokeFailed; throw failure; }
      return { dispatchOutcome: dispatchAccepted ? 'accepted' : 'not-attempted', revocationFailed: revokeFailed, ...(Number.isSafeInteger(result?.workflow_run_id) && result.workflow_run_id > 0 ? {runId: result.workflow_run_id} : {}) };
    }
    if (failure) {
      if (revokeFailed) {
        failedReadRevocations.add(failure);
        // A benign lookup miss must not swallow an independent cleanup failure.
        failure.notFound = false;
      }
      throw failure;
    }
    if (revokeFailed) {
      const cleanupFailure = refusal('repository-token-revoke-failed');
      failedReadRevocations.add(cleanupFailure);
      throw cleanupFailure;
    }
    return result;
  };
}
