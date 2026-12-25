// Loads the Muster iOS ship credentials in CI, each from its own Infisical folder through its
// own scoped, read-only service token.  Names only ever reach the log;  every value that does
// reach $GITHUB_ENV is masked first, line by line.  The fetch, the scope check and the masking
// are scripts/infisical-fetch.mjs, unchanged, the same seam the Muster Mac release uses
// (muster/script/load_release_secrets.mjs).
//
// This lane never uploads without every credential:  a token or project id that is absent, an
// empty value, or a value that is still an unresolved reference fails the job before Xcode.
import { pathToFileURL } from "node:url";
import {
  isUnresolvedReference,
  listSecretsRaw,
  maskValue,
  writeGithubEnvValue,
} from "../infisical-fetch.mjs";

// Fleet-OPS's project id is not public, so it comes from the INFISICAL_FLEET_OPS_PROJECT_ID
// repository secret.  The two tokens are the repository's existing scoped readers.
export const SOURCES = [
  {
    token: "INFISICAL_ASC_READ_TOKEN",
    projectFrom: "INFISICAL_FLEET_OPS_PROJECT_ID",
    path: "/asc",
    names: ["ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_P8"],
  },
  {
    token: "INFISICAL_MAC_CERTS_READ_TOKEN",
    projectFrom: "INFISICAL_FLEET_OPS_PROJECT_ID",
    path: "/mac-certs",
    names: ["IOS_DIST_P12_BASE64", "IOS_DIST_P12_PASSWORD"],
  },
];

/** Loads every source, in order.  Returns the names it loaded;  throws on anything missing. */
export async function load({ env = process.env, fetchImpl = fetch, log = (line) => console.log(line) } = {}) {
  const loaded = [];
  for (const source of SOURCES) {
    const token = String(env[source.token] ?? "").trim();
    const projectId = String(env[source.projectFrom] ?? "").trim();
    if (!token) {
      throw new Error(`${source.token} is not set;  nothing was read from ${source.path}.`);
    }
    if (!projectId) {
      throw new Error(`${source.projectFrom} is not set;  nothing was read from ${source.path}.`);
    }
    const values = await listSecretsRaw({
      siteUrl: env.INFISICAL_SITE_URL || "https://app.infisical.com",
      token,
      projectId,
      environment: "prod",
      secretPath: source.path,
      fetchImpl,
    });
    for (const name of source.names) {
      const value = values.get(name) || "";
      if (!value.trim()) {
        throw new Error(`${name} is empty or absent in ${source.path}.`);
      }
      if (isUnresolvedReference(value)) {
        throw new Error(`${name} in ${source.path} is an unresolved Infisical reference.`);
      }
      maskValue(value, log);
      writeGithubEnvValue(env.GITHUB_ENV, name, value);
      loaded.push(name);
      log(`${source.path}: ${name} loaded.`);
    }
  }
  return loaded;
}

export async function run({ env = process.env, fetchImpl = fetch, log = (line) => console.log(line) } = {}) {
  const loaded = await load({ env, fetchImpl, log });
  log(`Every ship credential loaded: ${loaded.length}.`);
}

const isMain = process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url;
if (isMain) {
  run().catch((err) => {
    console.error(err instanceof Error ? err.message : String(err));
    process.exitCode = 1;
  });
}
