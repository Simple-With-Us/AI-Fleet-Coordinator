# Control Coolify Direct Reader

Refs AFC-797, child of AFC-785.  This record describes the final source composition and offline verification; it does not claim payload installation, live consumer acceptance or a deployment.

## Current Contract

The control helper reads only `COOLIFY_DEPLOY_ONLY` from Fleet-OPS `prod` `/coolify-deploy-only-token` through the canonical bounded named reader.  It retains the existing `FLEET_OPS_CONTROL_INFISICAL_TOKEN` process binding and protected `~/.config/fleet-tools/ops-control.env` parser.  A valid file wins over the process binding; malformed, unowned, shared or symlinked files refuse.  A missing own binding never selects another consumer's token, a writer, machine identity, CLI login or retired flat file.

The fixed adjacent `fleet_infisical.py` is read through descriptor, no-follow, ownership, mode and size checks.  Its private module handle carries the actual adjacent path for the canonical isolated worker and ignores public module-cache and executable-path substitutes.  No separately installed secrets application, second client or persistent process is needed.

The named read is bounded to 30 seconds and an 8 KiB result.  It requires strict record provenance and a read-only grant for the exact project, `prod` environment and folder.  This control consumer explicitly requires a valid finite future expiry; null, missing or invalid expiry refuses before a named secret is read or Coolify is contacted.  This consumer-specific requirement does not change the general allowance for narrowly scoped non-expiring service tokens.  Explicit non-prod configuration refuses.  The project coordinate is resolved by the canonical helper, never embedded or inferred from another grant.

Redeploy plans contain `POST` and the path built from `/api/v1/deploy` plus the URL-encoded `uuid` query parameter.  Plans read no credential and send no request.  Execution sends one empty-body POST with the token only in the authorization header.  Approval signatures bind the exact returned plan bytes and hash; the updated signed vectors and Swift expectations use the same POST contract.  The literal executable signed-vector transcript in `docs/muster-ios/server-route-spec.md` retains its historical GET snapshot for independent verification; the current helper and generated `scripts/fixtures/muster-vectors-v5.json` are authoritative for the POST plan and its hash, as explained in the adjacent design document.

`--check-token` uses the same protected binding and strict named read, then sends an empty-body POST naming the fixed no-resource probe UUID.  Only HTTP 404 with exactly the parsed object `{"message":"No resources found."}` proves acceptance.  Generic 200 responses, route/proxy 404s, extra or duplicate JSON keys, substring matches, invalid JSON and redirects fail.  HTTP responses have a 64 KiB limit and a deadline; proxies and redirects are disabled, and response bodies never become diagnostics.

Credential-read failures have fixed safe diagnostics and are known failures before a Coolify request.  Once a response has arrived, a body-read failure remains a potentially sent request: the signed approval path reports and audits `unknown` once.  The approval/nonce discipline, action lock, audit and existing operator-settings behavior remain intact.  A successful redeploy means `submitted`, not verified healthy.

## Offline Verification

Synthetic credential tests cross the actual isolated worker and loopback metadata/named-record verifier.  The copied payload is tested with an empty executable search path, an untrusted working directory and a preloaded foreign public module.  Missing or broken reader payloads fail closed before provider or Coolify access, and no writer state is created.

Real local HTTP tests verify the POST method, empty body, exact no-resource response, rejection cases, response size/deadline and uncertainty after an actual POST receives a response.  A signed approval test verifies that a later read failure yields one `unknown` audit result.  All provider and credential data are synthetic.

Final source verification passed:

- `python3 scripts/test_fleet_ops_control.py`: 365 tests.
- `python3 scripts/test_muster_approval.py`: 524 tests.
- `python3 scripts/hetzner/test_install_resource_control.py`: 30 tests.
- `python3 scripts/make_muster_vectors.py --check`: signed vectors match the actual generator.
- From `docs/muster-ios`, `python3 check_vectors_v5.py`: zero failures.
- `python3 muster/script/make_operator_settings_fixture.py --check`: all 15 receipt cases and producer/schema hashes match.
- `python3 muster/script/test_operator_settings_fixture.py`: two tests.

The settings wire fixture was regenerated from the actual final helper, preserving its typed cases and native fields.  These results establish source/test behavior, not runtime acceptance.

## Remaining Gates

- Complete current-head review and required source CI before landing.
- Verify the actual consumer's exact grant, registry metadata, protected binding, account/home and managed copied payload separately before activation.  Offline fixtures do not prove those facts.
- Preserve the working installed route until its replacement is accepted; source composition alone performs no installation, service restart, live token check or deployment.
- Refresh the actual settings wire fixture whenever its helper producer changes; never manually rewrite another lane's fixture metadata.
- Keep parent AFC-785 and unrelated retirement or native-delivery work separate from this unit's completion.

## History

The initial AFC-797 source audit replaced external secrets-application discovery with the canonical bounded reader.  The later composition takes the deploy-only binding and POST contract from PR #2339 while preserving its unrelated pause-control work and unique history.  The current contract and verification above supersede the earlier candidate's folder, secret-name and test-count descriptions.
