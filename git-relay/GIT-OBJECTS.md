# Bounded Git object commands

Four default-off own-App commands read a UTF-8 blob, create an unattached UTF-8 blob,
read a Git commit object, and read a nonrecursive tree.  Blob text maximum40KiB;
Git SHA-1 content identity verified on blob read/create.  Decoded text is scanned for
credential-shaped content and refused before return; never opaque base64. Commit messages maximum
32KiB and20 parents; trees maximum100 entries, report upstream truncated flag.
Larger or binary blobs and larger tree responses are refused, not silently cropped.

Explicit contents read/write ceilings and repo/action allowlists remain.  Creates
retain strict UNKNOWN/no-replay and idempotency; no configured grants or live writes.
No arbitrary author/signature, URL or query.  Blob creation changes no tree or ref.
Standalone Git tree/commit creation, binary blobs and recursive object pagination
remain unimplemented.  Existing bounded multi-file writes use their own git-data flow.
Schema: https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json

Blob-create requests use the shared durable Relay outcome store before outbound I/O.  Lost responses persist UNKNOWN and refuse re-dispatch after restart; verified successes replay their stored receipt.  No per-verb second ledger exists.  Blob text and returned commit messages are scanned before persistence or return.  SHA-1 here is Git content addressing with usedforsecurity=False, not a security primitive.  Lone surrogate blob input refuses with fixed text before encoding or writing.  Capability is not permission to execute a write.

Commit read fallback (AFC-933).  The commits endpoint renders the commit's diff, and the relay's own response bound refuses a payload over 1 MiB, so a merge commit carrying a large first-parent diff produces a response the relay cannot accept, even though the object exists and its tree and parents are intact.  Both commit reads then read the same fields from the git database, which answers a commit without a diff, and reports the provider account as unknown there because the database carries none.  Only the oversize-diff refusals fall back: the relay's own size refusal, which carries status 0 and the code `response_too_large`, and the provider's 409 Conflict.  An auth, permission, rate-limit or provider error is re-raised, because the git database would answer it the same way.  The fallback refuses the same read limits terminally that the primary path refuses, and the REST-shaped read carries the same fields the REST shape carries.  When the database refuses the sha as well, its refusal is the answer, because the database is the authority on the object.  The fallback changes no permission, no App, no credential source and no outcome record, and it reads the same sha through the same own-App route.