# Assigned hosted stdio connector

Install code with `bash scripts/install-assigned-hosted-stdio.sh`. The existing
host owner binds a client's command to `~/.local/bin/assigned-hosted-stdio` and
injects only that client's already-authorized bearer as `ASSIGNED_MCP_BEARER`
through supported private custody. Do not put the bearer in command arguments,
MCP configuration JSON, shared plaintext files, logs or chat. No credential is
created or fetched by this installer or adapter. No default identity, endpoint
option, Infisical automation reader, Cloudflare pair or root fallback exists.
If the host cannot securely inject its own credential, binding is blocked.

The endpoint is fixed to `https://agents.simplewithus.com/mcp`. The credential
assigns the identity; omitted tool identity is filled with that assignment and a
conflicting assertion is refused. This local guard is not authentication. The
hosted server independently authenticates the bearer and enforces its seat. Do
not give a client another seat's bearer or automation reader. Shared OS root/jay
access outside this connector remains a separate wider boundary, not solved by
client flags or this transport. Preserve working access during migration.

Hosted tool results pass through unchanged, and the tools/list answer is the hosted
one, including all hosted families and seven GR tools.  The adapter sends MCP protocol
and session headers, accepts bounded JSON and SSE responses, and matches response
IDs.  It never follows redirects and never replays a request that may act: `tools/call` and
every method outside the side-effect-free list under When The Hosted Server Is Down is sent once
per client request.  Transport failure, unreadable error or
response loss during a tool call returns `outcome_unknown`, retryable false, unless the adapter
knows the call did not run (under When The Hosted Server Is Down). Check
the target state before another write; no UNKNOWN replay or clearing is included.
A server-returned tool error or explicit retry guidance passes through unchanged.

## Origin Claims On gr_open_pr

For a lettered identity the adapter stamps `origin_session_claim`, `origin_letter_claim` and `origin_generation_claim` on `gr_open_pr` itself, after dropping any the caller sent.  The sources are the `ORIGIN_SOURCES` table in the adapter, described in `docs/protocols/native-origin-projection.md`.  For CLAUDE the source is the live session record of the Claude Code process that started the adapter, read on every call;  the adapter reads no session id from its environment, so the launcher needs no session passthrough.  When no source answers, the call goes out with no claims and the ordinary path applies.  The claims are same-seat attestation, not authentication.

## Requests It Keeps Local

Every Worker request counts against a daily cap, so the adapter sends only what needs
the server.  The hosted handler is stateless and accepts a tools/call with no
initialize.

- `notifications/*` are dropped locally and never sent.
- `initialize` is answered from disk for 10 minutes after a real hosted answer, one copy
per bearer and requested protocol version, so seat instructions and capabilities stay
the hosted ones.  One in the modern `_meta` form is neither answered from disk nor stored.
  After those 10 minutes, and always for a modern one, the hosted server is asked; when it
  cannot be reached, the last answer on disk is used whatever its age.
- A first-page `tools/list` (one with no `cursor`, so a malformed cursor reaches the server)
is served from disk for 10 minutes, per bearer and protocol version, then fetched again.  A
new hosted tool can take that long to appear.
- A server that issues a session gets none of this: that seat's cache is cleared, nothing is
stored, and a connection with a live session is never answered from disk.
- `MCP-Protocol-Version` is the version in the request's own `_meta` when it names one, or
else the negotiated version, or else `2025-06-18`.  An `initialize` that names no version in its `_meta` sends none.

A request in the modern `_meta` form is served on the hosted server's modern path, which refuses
it with HTTP 400 and code -32020 unless its headers match the body.  The adapter sends
`MCP-Protocol-Version`, `Mcp-Method` (the method) and, for `tools/call`, `prompts/get`,
`resources/read`, `tasks/get`, `tasks/update` and `tasks/cancel`, `Mcp-Name` (`params.name`,
`params.uri` or `params.taskId`), in the `=?base64?…?=` form when the value is not plain ASCII,
is blank, or already looks like that form.  The legacy handshake is unaffected.

The cache is `$XDG_CACHE_HOME/assigned-hosted-stdio`, or `~/.cache/assigned-hosted-stdio`.
It holds hosted discovery answers and no bearer, and file names derive from a one-way
hash of the bearer.  A folder or file that is not private to this user is ignored.  A host
that sets neither variable, or whose sandbox cannot write there, runs uncached: it still
drops notifications but sends real initialize and tools/list calls.  Delete the folder to
force a refresh.  An entry is never removed for its age:  a stale one is the
last-known-good answer while the hosted server cannot be reached.

Connecting no longer proves the bearer works.  A bad, expired, revoked or paused bearer can
connect from the cache and then fail at the first tool call with code `bearer_refused`,
retryable false.  The call did not run, and that seat's cache is cleared.  Only the hosted
server's own 401 `invalid_token` answer gets this code; on a tool call any other failure stays
`outcome_unknown`.

Qualification must include actual initialize/tools/list against an empty cache, own whoami
and a denied cross-seat read using the assigned credential, plus expected family names, and,
with the endpoint unreachable, a handshake answered without the network, `tools/list` from the
last catalog, a tool call answered `transport_unavailable` and success once the endpoint is
back.  Source
synthetic tests do not prove a host's vault binding, actual tool inventory, all
verbs or all-seat readiness. Host installation and supported custody belong to
the host owner, not this code-only change.

## When The Hosted Server Is Down

A session used to lose every fleet tool when the hosted server could not be reached for its
`initialize` (AFC-1120):  the adapter answered the handshake with a JSON-RPC error, the client gave
up on the server, and nothing retried.  A brief outage at session start now leaves a session that
has its tools and that says which calls did not run.  The constants are in the adapter, and nothing
is configured per seat, host or environment.

- **The handshake needs no network.**  When every attempt at `initialize` fails, the adapter
  answers it itself:  with the last hosted answer to the same request when one is on disk, so
  the seat's instructions and capabilities are kept, and otherwise with the protocol version the
  client asked for, `tools` as the only capability and this adapter as the server info.  A
  modern request is answered the version it names.  No session is issued.  This is not done for
  a server that issues sessions, whose answers may not be replayed.

- **A short bounded retry.**  A request that cannot act (`initialize`, `ping`, `tools/list`,
  `prompts/list`, `resources/list`, `resources/templates/list`) is tried 3 times while the
  hosted server is not known to be down:  the first attempt and two retries 0.5 and 1.5 seconds
  later.  An attempt at one of these gives up after 5 seconds without a byte, so three attempts
  and their pauses take at most 17 seconds, and a `tools/list` that follows a failed handshake
  one more attempt of 5:  together 22 seconds, inside the 30 seconds OpenCode 2.0.31 waited
  before it logged `Request timed out` for another server in the run that showed the incident. 
  Once a request has failed, the hosted server is down for this process and every later request
  costs one attempt until one is answered.  Each attempt is a Worker request.  A tool call keeps
  its 120-second timeout.

- **The catalog.**  A first-page `tools/list` that gets no answer is served from the last
  catalog on disk for that protocol version, however old, so a tool added since then appears
  once the client asks again.  A seat with no catalog gets a JSON-RPC error whose `data.code` is
  `transport_unavailable` and whose `retryable` is true:  the request did not run and can be
  sent again.

- **A tool call is never replayed, and is not sent behind an outage.**  While the hosted server
  is known to be down, a request that may act is sent only after a `ping` has just been
  answered.  When the ping fails, the call is not sent and returns `transport_unavailable`,
  `retryable` true, `sent` false, `attempts` 1:  nothing ran, so the call can be made again. 
  The connection stays up, and a later call succeeds once the hosted server answers.

- **A call that was sent and not answered** stays `outcome_unknown`, `retryable` false, because
  the write may have landed.  The exception is a tool the last hosted catalog marks read-only
  (`annotations.readOnlyHint`), which returns `transport_unavailable` with `sent` true.  Every
  failure carries `detail`, one fixed phrase (`dns`, `refused`, `timeout`, `network`,
  `connection`, `response`, `http 503`):  never an error's own text, which can hold a provider's
  prose or this connection's credential.

- **An authentication refusal is final.**  A 401 or 403 from the hosted endpoint is never
  retried and never answered from this host.  The server's own `invalid_token` is still
  `bearer_refused` and clears the seat's cache.  Any other 401 or 403 on the handshake or a
  catalog is the JSON-RPC error `hosted_refused`;  on a tool call it stays `outcome_unknown`
  with `detail` naming the status.

- **A client's `ping`** is answered with an empty result after one real attempt:  this stdio
  server is alive, and the hosted server being down is what each call reports.

- **The log.**  One stderr line when the hosted server is first found down and one when it answers
  again, naming the request by its method when that is one of the fixed method names the adapter
  knows and otherwise as `The request`, since a method is request text and can hold anything, this
  connection's credential included.  The line also gives the attempt count and the fixed phrase,
  for example `assigned-hosted-stdio: hosted transport unavailable: initialize got no usable
  answer in 3 attempts (last failure: refused). The handshake and the tool catalog are answered
  from this host until the hosted server answers again.`  No bearer, argument or header is ever
  written, and no answer carries request text beyond the request's own `id`.  An unexpected error
  in one request is answered with JSON-RPC code -32603 and a line naming only the exception's
  class, and the connection stays up.

This does not find out why the hosted server was unreachable, serve a catalog to a seat that never
received one, give a session the hosted instructions when the seat has none on disk, or re-send
anything that may have acted.  A client that drops a server whose `tools/list` ends in the retryable
error still starts without that server's tools, and a seat's first handshake with a protocol version
it never used before is answered without the hosted instructions until a later session reaches the
server.
