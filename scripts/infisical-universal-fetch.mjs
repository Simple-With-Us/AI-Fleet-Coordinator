// CI-side Infisical fetch via universal auth (machine identity), used only
// as the fallback when no scoped service token is provisioned for the repo.
//
// Why this exists: scripts/infisical-fetch.mjs authenticates with a scoped
// service token (INFISICAL_TOKEN).  The fleet-activity loader prefers that
// route; until the repo's scoped token exists, this script performs the same
// job with the fleet machine identity's universal-auth client pair
// (INFISICAL_AUTOMATION_CLIENT_ID / INFISICAL_AUTOMATION_CLIENT_SECRET, bound
// as org-level Actions secrets).  Same contract as the service-token
// fetcher: read INFISICAL_PROJECT_ID / INFISICAL_ENVIRONMENT /
// INFISICAL_SECRET_PATH / INFISICAL_NAMES from the environment, mask every
// value, export found names into $GITHUB_ENV, warn (never crash the job)
// when a name stays empty.
//
// Secret values are never printed except as ::add-mask:: payloads, one per
// line, matching scripts/infisical-fetch.mjs.
import { appendFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { pathToFileURL } from "node:url";

const SITE_URL = (process.env.INFISICAL_SITE_URL || "https://app.infisical.com").replace(/\/+$/, "");

function splitNames(raw) {
  return String(raw ?? "")
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function maskValue(value) {
  for (const line of String(value).split(/\r?\n/)) {
    if (line) console.log(`::add-mask::${line}`);
  }
}

function exportToGithubEnv(name, value) {
  const envFile = process.env.GITHUB_ENV;
  if (!envFile) {
    console.log(`::warning::GITHUB_ENV is not set; ${name} was fetched but not exported.`);
    return;
  }
  const delimiter = `EOF_${randomUUID()}`;
  appendFileSync(envFile, `${name}<<${delimiter}\n${value}\n${delimiter}\n`);
}

export async function main() {
  const clientId = String(process.env.INFISICAL_AUTOMATION_CLIENT_ID ?? "").trim();
  const clientSecret = String(process.env.INFISICAL_AUTOMATION_CLIENT_SECRET ?? "").trim();
  const projectId = String(process.env.INFISICAL_PROJECT_ID ?? "").trim();
  const environment = String(process.env.INFISICAL_ENVIRONMENT ?? "prod").trim() || "prod";
  const secretPath = String(process.env.INFISICAL_SECRET_PATH ?? "/").trim() || "/";
  const names = splitNames(process.env.INFISICAL_NAMES);
  if (!clientId || !clientSecret) {
    console.log("::warning::INFISICAL_AUTOMATION_CLIENT_ID and INFISICAL_AUTOMATION_CLIENT_SECRET are not set; skipping Infisical universal-auth fetch.");
    return;
  }
  if (!projectId || names.length === 0) {
    console.log("::warning::INFISICAL_PROJECT_ID or INFISICAL_NAMES is empty; skipping Infisical universal-auth fetch.");
    return;
  }

  const login = await fetch(`${SITE_URL}/api/v1/auth/universal-auth/login`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ clientId, clientSecret }),
    signal: AbortSignal.timeout(30000),
  });
  if (!login.ok) {
    console.log(`::warning::Infisical universal-auth login failed (HTTP ${login.status}) using INFISICAL_AUTOMATION_CLIENT_ID and INFISICAL_AUTOMATION_CLIENT_SECRET; named secrets stay empty.`);
    return;
  }
  const { accessToken } = await login.json();
  if (!accessToken) {
    console.log("::warning::Infisical universal-auth login with INFISICAL_AUTOMATION_CLIENT_ID and INFISICAL_AUTOMATION_CLIENT_SECRET returned no access token; named secrets stay empty.");
    return;
  }

  const url =
    `${SITE_URL}/api/v3/secrets/raw?workspaceId=${encodeURIComponent(projectId)}` +
    `&environment=${encodeURIComponent(environment)}` +
    `&secretPath=${encodeURIComponent(secretPath)}&include_imports=true`;
  const res = await fetch(url, {
    headers: { authorization: `Bearer ${accessToken}` },
    signal: AbortSignal.timeout(30000),
  });
  if (!res.ok) {
    console.log(`::warning::Infisical secret list failed (HTTP ${res.status}); named secrets stay empty.`);
    return;
  }
  const body = await res.json();
  const byName = new Map();
  for (const secret of body.secrets ?? []) {
    if (secret && typeof secret.secretKey === "string") {
      byName.set(secret.secretKey, String(secret.secretValue ?? ""));
    }
  }
  for (const name of names) {
    const value = byName.get(name);
    if (value) {
      maskValue(value);
      exportToGithubEnv(name, value);
      console.log(`Loaded ${name} from Infisical (${environment}:${secretPath}) via universal auth.`);
    } else {
      console.log(`::warning::${name} was not found at Infisical ${environment}:${secretPath}; it stays empty.`);
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((err) => {
    console.log(`::warning::Infisical universal-auth fetch failed: ${err?.message ?? "unknown error"}`);
  });
}
