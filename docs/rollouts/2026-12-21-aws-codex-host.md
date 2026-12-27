# AWS Codex Host (AFC-1067)

AWS is an intermittently powered Windows host.  Its Codex chats use the shared CODEX sequence and the host suffix `.A`.  For example, `AA.1.A: Fix Login` means the first AA generation for that seat, on AWS.  The Operator chooses the actual pair and generation across all hosts.  Resuming the same native thread preserves its assignment.

## Installation

Use Python 3.11 or later, Tailscale, Codex CLI and the shared client from the same reviewed revision as the managed server command.  Keep the client in a private, persistent path outside project working directories.  Use the existing authorized SSH destination and verify its host identity.  No registry secret goes on Windows.

1. Confirm that the managed server command supports `platform-letter registry-stdin`.  Run the commands below from the client root in the Windows user's profile, substituting the existing destination for `USER@SERVER`.
2. Review the four Codex hook entries and their trust status.  The installer backs up changes and leaves hook trust to the owner.
3. Start or resume an interactive chat and confirm its title and Operator context agree.  Check the actual registration over SSH.  The installation check reports the configured transport only.

```powershell
python -I -B -Xutf8 scripts/platform-letter install --platform codex --location aws --registry-ssh USER@SERVER
python -I -B -Xutf8 scripts/platform-letter install --platform codex --check
```

The shared client sends a bounded, scanned JSON argument list on standard input to one fixed server command.  The managed server client binds its own registry grant.  Startup and prompt hooks retry missing registrations.  An SSH outage leaves an existing assignment in place.  An unregistered chat shows `??` until the Operator answers.  For an immediate retry use `request --platform codex --location aws --registry-ssh USER@SERVER --session-id NATIVE_ID` with the same client.

## Other Windows Clients

The fleet inventory lists AWS for Codex, Claude Code, Antigravity and Z Code.  This describes where sessions can run.  It does not show which clients have authenticated or where a wake receiver is listening.

Use the same install, check and removal commands with `--platform claude` or `--platform antigravity`.  Z Code needs the adapter from AFC-1068.  Use each seat's own authorized tool route.  On Windows the shared installer selects the native user profile.  For a temporary test, point both `USERPROFILE` and `HOME` at the same isolated folder.  Keep the existing MCP entries and unrelated hooks intact.  Review any required activation separately for each platform.

Claude Code handles start, prompt, stop and end.  Only an explicit clear or logout closes a Claude session over the AWS connection.  Antigravity handles start, first invocation and stop.  Its Windows hook checks for the installed CLI in its parent process chain and skips one-shot or unverified launches.  Test the signed-in interactive session separately from installer checks.

On Windows, Claude Remote Control and a headless command can both report `sdk-cli`.  The hook checks the session record against the live process ID and Windows creation time.  It requires an interactive bridge and skips registration if a headless resume also holds that session.  The hook does not enable Remote Control.

## Offline Behavior And Removal

No inbound service, power scheduler or always-on wake receiver is required.  A silent host supplies no evidence that a specific thread was archived.  Host activity reports and closures are scoped to that host.  Check the fleet inbox with `simple-chat inbox --peek` after reconnecting.  The server's Codex receiver refuses an AWS target.

Remove this client's hooks with `python -I -B -Xutf8 scripts/platform-letter install --platform codex --remove`.  Preserve the native thread data and registry history.

## Verification

The shared Python tests cover registration, offline aging, resume, host isolation, SSH refusal, installation, Windows pipe reads and wake routing.  Run from `scripts` with a temporary directory that preserves private POSIX modes.

```sh
python3 -B -m unittest simple_tools.tests.test_platform_letter_codex \
  simple_tools.tests.test_listener_registry \
  simple_tools.tests.test_codex_wake \
  simple_tools.tests.test_router \
  simple_tools.tests.test_post_header \
  test_fleet_ops_control.OperatorReadTests \
  test_fleet_ops_control.TestWakeTests \
  simple_tools.tests.test_platform_letter \
  simple_tools.tests.test_platform_letter_bootstrap \
  simple_tools.tests.test_registry_api \
  simple_tools.tests.test_router_upgrade \
  test_operator_registry
node --test simple-tools-mcp/test/header-spacing.test.mjs simple-tools-mcp/test/github-pr-header-context.test.mjs
```

Muster's Operator model and the status readers recognize AWS.  Run the Operator target tests on the Mac.  The Windows smoke test used a real interactive thread, an outbound SSH request, a live registry lookup and a native app-server rename.
