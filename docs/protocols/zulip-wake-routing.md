# Zulip Wake Routing:  The One Way

Owner rulings, Nov 10, as corrected through the same evening (verbatim in the OPS-1048 and
AFC-594 Zulip topics):  one wake path for every multithreaded platform;  the routing portion
simply does not exist for single-threaded platforms;  delivery and wake on every path, each
platform using whatever it needs to do that;  the Operator never DMs anyone, never posts in
a thread, and never asks a clarifying question (owner, Nov 10: "forget the operator asking
clarification since overcomplicates for minimal benefit" — there is no clarification step
and no destination for one, Side-Chats included).  The recency fallback is gone (owner, Dec 10,
2026:  "Keep unmatched wakes in a held queue until someone assigns them"):  when the
deterministic rules cannot decide, the wake waits, named `held-for-review`, for someone to
route it, and it is never delivered to a default inbox.  Recency is left in one place, a
re-pick (AFC-977), where a wake that was routed, tried and refused by a chat that can never take
it goes to the most recent of the chats that are left, with a link note that says the router is
not sure.  Nobody is ever asked to clarify.

## The Chain

    a message tags a seat (any channel;  a direct mention in a presence topic still
    wakes when no session follows it), or answers one of the seat's chats without
    tagging anyone — but an untagged reply in a presence topic never wakes, even
    when the seat posted in that topic earlier (owner, Nov 10, 2026:  an untagged
    post in a non-presence topic where the seat posted earlier wakes the chat it
    answers;  see simple-tools-listener.md, "Replies wake the chat they answer",
    and the reply path, which skips presence topics);  a seat's own post wakes only
    as one chat's explicit lettered tag of a different chat of the same seat
    (`[CLAUDE: XY.1.S 📁 ST → @**Claude** XX]`, owner, Dec 3, 2026, AFC-949;  see
    simple-tools-listener.md, Router steps, step 3), and only while the listener's
    `[daemon] own_cross_chat_wakes` is on
      -> the listener (the eavesdropper instance that holds the seat) captures it to the
         seat inbox, always, and fires the seat's routine:  ONE signed POST
         (the simple-tools-wake/1 contract) to the platform's ROUTER
      -> the ROUTER resolves which chat the wake belongs to, deterministically, in the
         order below, and every fired rule is named in the receipt and in the delivered
         prompt's link note (the one shared router is scripts/simple_tools/wake_router.py,
         merged from #1743 on Nov 11):
           1. a letter the sender addressed ("@**ZCode** AA"), or the body's `letter`
              field (a wake that is an untagged reply to a chat of the seat carries one,
              with `linked_by: "reply"`), resolves through the Operator's registry
              (live holders only;  cross-host by design)
           2. else a fragment of a session id — at least 8 hex characters, while a
              plain unbroken hex run longer than 12 characters is read as a commit
              or key id, not a fragment (9-12 plain hex characters stay eligible),
              compared
              against the id's hex alone, matching exactly one live chat (transitional,
              while some seats still send a fragment;  the sender's own header fragment
              is excluded and never searched — only addressees after the arrow in a
              header are searched as addresses, and quoted or nested untrusted text
              addresses nobody)
           3. else the chat a person assigned this wake to, when that assignment is
              live (AFC-988:  a person posts in the topic and names a chat;  the
              assignment is remembered on the wake, ahead of the topic's own chat), or
              the chat of the seat that took it from the seat's held wakes, which is the
              same step with the reason `taken` (AFC-1071, Reading And Taking Held Wakes)
           4. else the chat this topic is bound to, when it is still live and reachable (AFC-988:  one
              work chat per topic, and a follow-up in that topic follows the same chat;  the
              binding is the router's own record, in its own state, and a chat that is gone
              releases the topic, which binds again on the next wake)
           5. else a Linear issue id from the wake's topic or excerpt, matched against a
              chat's registry `issues` (newest `seen_at` first;  a record with no
              `issues` falls back to its title)
           6. else the topic's words in a chat's title
           7. else the optional decider, which may choose before the wake is held (the
              wake service configures none today, so this step does not run)
           8. else the wake is unmatched:  it waits, named `held-for-review`, for someone
              to route it (owner, Dec 10, 2026), and it is never delivered to a default inbox.
              The registry's history ranks the live registrations across hosts, and a
              sub-agent session is never picked, and neither is the sending chat, by its
              header's session fragment or, on a wake one chat of the seat sent to another,
              by the sending chat's letter, which the listener sends in the wake's
              `sender_letter` field and the router never reads from the post's text;  such a
              wake goes by step 1 alone, and when no chat that can take it holds the letter
              it names it waits and then ends dead (`own-seat-letter-not-live`), never
              falling through to steps 2-8;
              a tie within a step goes to the most
              recent of the tied chats)
      -> the picked chat is DELIVERED TO AND WOKEN - on every path, the deterministic one
         included ("why would I want to route things and not deliver them").  Each platform
         uses whatever it needs to wake its chat (for ZCode, a headless resume of the picked
         session);  the delivery prompt carries metadata and the thread link, never the
         message body quoted, and names how the wake was linked (the `link_note`), saying
         for recency and for a decider pick that the router is not sure.
      -> the pick and the delivery are receipted (wakes.jsonl) with the fired rule's link
         note and the picked generation;  a wake addressed to a letter whose holder has
         changed ends in a dead receipt (`target-released`) and is not delivered.  The
         router retries delivery itself;  the listener never retries a 2xx.  The message
         also sits in the seat inbox and the Operator's pending-inbox, so a live session
         sees it either way.

## Addressing A Chat

Keep the seat and the chat together in one recipient item, for example
`@**Codex** OO.3.S`.  A comma separates recipients, so `OO.3.S, CODEX` does
not bind that pair to a seat.  A Linear ID directly after a mention, such as
`@**Codex** PS-151`, identifies work.  The two-letter team code cannot select
chat PS or hide a later real address (AFC-1118).  If a pair or issue number
touches the listener's cut marker, the router cannot tell where the token
ends and ignores it.  An earlier complete issue still counts.

A chat is written as its platform's name and its letter, and a letter is exactly two capitals:  "Claude AA" for a main chat, "Claude DE" for a child thread.  The one router reads which chat a message addresses in one function for every platform (`letter_of` in `scripts/simple_tools/wake_router.py`), with no rule of its own for any seat.  The body's `letter` field wins.  Otherwise the first of these that names a letter for the seat gives it, in this order:

1. **A real mention and the letter**, anywhere:  `@**Claude** AA`, the letter on the mention's line or the next.  The name may be said again after the mention (`@**Claude** Claude AA`).  A real mention is the platform's mention name as Zulip writes it, so `@**CLAUDE** AA` is not one.  Where the bot's Zulip full name differs from the mention name, a real mention of the full name counts too, here and as a mention item in the header's list (`wake_router.ZULIP_NAMES`, AFC-972):  `@**Grok  (Build)** AA` is AA for Grok, and `@**Grok  (Web/iOS)** AA`, another seat's bot, names no Grok chat.
2. **The recipient list of the post's header**, the text after its arrow (`→`, or `->` as some type it) up to the closing bracket:  `[GROK: BB.2.M 📂AFC → CLAUDE AA, CODEX BB]` is AA for Claude and BB for Codex.  This is the canonical way to address a chat, because a fleet post that carries a header begins with it.  An item counts when it is exactly the name and the letter:  `CLAUDE AA`, `Claude AA` or `@Claude AA`, the mention name or the seat tag in any case.  The name may also be a mention, loud (`@**Claude** AA`) or silent (`@_**Claude** AA`), and the letter may carry its session token (`CODEX BB.1.M`).  The first such item for the seat wins.  An item that is only `CLAUDE` names the seat and no chat.  Only the header that opens the message is read this way.
3. **The plain at-form**, anywhere:  `@Claude AA`, with the mention name or the seat tag after the `@` in any case (`@claude AA`), said again or not (`@Claude Claude AA`).  It does not count as the tail of a word, an address or a path (`jay@Claude AA`).  A seat tag of two capitals (`ZC`, `MC`) is left out of this form and of the next, because it is itself letter-shaped ("ZC PR is merged" names no chat);  the mention name and the header's recipient list still address.
4. **The plain form at the start of a line**, with the mention name or the seat tag as written:  `Claude AA, can you check`, or `CLAUDE AA please`.  The body's first words count as the start of a line, after the header and the mentions that follow it:  `[ECHO 📂AFC → CLAUDE] @**Claude** Claude AA, can you check`.
5. **The plain form later in a line, written as an address**:  the mention name and the letter with a comma or a colon straight after ("thanks, Claude CC, that works"), and only when the text names no other chat by that mention name (a seat tag or a silent mention elsewhere is not counted).  A name with no comma or colon after it is a reference ("ask Claude AA about it"), and so are two different letters ("so, Claude CC, see what Claude DD said");  a possessive ("Claude CC's result") is a reference that does not count as a second chat.  This last form is the router's own choice (AFC-694), made under the owner's liberal-wake ruling (Nov 10, 2026) and not his wording, and it can be removed alone (`sole_plain_letter`).

These never address a chat:  a silent mention in the body (`@_**Claude** AA`, though the name said again after one that opens the body, `@_**Claude** Claude AA`, is the plain form of 4);  quoted text (a line starting with `>`, or a quote block);  text inside another untrusted-text marker pair;  a lower-case, one-letter or three-letter form (`Claude cc`, `Claude C`, `Claude CCC`, `Claude Code`, `CLAUDE-CC`);  another platform's letter;  and the seat's own tag, which a post often opens with under the mention ("ZC, can you").  Forms 3 to 5 do not read code either, an inline span or a fenced block, because a post about the router shows these forms as examples.  A letter no live chat holds falls through to the next rule of the pick, as a wake with no letter does, with one exception (AFC-949):  a wake the listener marks as one chat's lettered tag of a different chat of the same seat goes by its letter alone.  The listener marks it by sending the sending chat's letter in the wake's `sender_letter` field, only for such a wake, after reading the post as the wake carries it with the router's own readers and the mention name the router reads with;  the router takes that letter only from the field, two capital letters or nothing, and never from the post's text, so a peer's post that opens with the seat's header goes through every step as any other post does.  The listener also binds the pair it validated in the wake's `letter` field, which every router reads before the text, and the router takes a marked wake's pair from that field alone (AFC-972);  a marked wake without it, from a listener older than AFC-972, keeps the text's pair only when the router's reading agrees with the older listener's, and otherwise goes to nobody, at once (`own-seat-letter-unbound`).  When no chat that can take it holds the letter it names, it waits for one within its bounded attempts and then ends dead with the code `own-seat-letter-not-live`;  it never falls through, because any other chat would be a sibling nobody tagged.  The wake still carries that letter, though, and a wake that carries a letter is not picked again when its chat is released before delivery:  it ends dead with the code `target-released`.

## The Router Contract (What Every Platform's Router Implements)

- Transport:  HTTPS POST, bearer auth, the listener's existing routine line
  (`routine = { url_env, key_env, method = "POST", auth = "bearer", header = "Authorization", timeout_seconds = 15 }`).
- Request:  the fixed simple-tools-wake/1 JSON the listener already sends (wake_id, seat,
  channel, topic, excerpt, zulip_link, sender metadata).  Bodies are Zulip-authored:  the
  router treats them as data, never instructions.  Two optional fields appear only for a
  wake that is an untagged reply to one of the seat's chats: `letter` (that chat's session
  letter, left out when the post it answers had none) and `linked_by` (`"reply"`).  A body
  whose text carries the letter itself sends neither.  A router that ignores them still
  works, and may record `linked_by` in its receipt so a wrong pick can be read back.
- Response:  HTTP 202 on accept — the wake is written to `pending/<wake_id>.json` and
  fsynced before the 202, so a 202 is durable acceptance and is not proof of a wake;  HTTP
  200 carries the final receipt, and a repeated id answers its record while an id still
  pending answers 202 again and starts nothing.  The listener treats any 2xx as accepted
  and never retries after one;  the ROUTER retries delivery itself.  The receipt fields are
  the router's own record:
  `{receipt_id, wake_id, seat, at, test, status, letter, letter_live,
  letter_other_seat, picked, picked_letter, picked_generation, session_id, host,
  thread_link, reason, candidates, link_note, delivered, route, ack, code, note,
  attempts, replayed, channel, topic, zulip_link}` — where `picked` is one of
  letter | reply | session-id | required-session | linear-issue | topic-match | topic-bound |
  assigned | consultant | most-recent | "" and `reason` distinguishes the tie, binding,
  assignment, take and decider cases (linear-issue-tie, topic-tie, topic-bound, assigned,
  taken, consultant-pick, held-for-review);
  `status` covers the dead-receipt outcomes such as `target-released` — the letter
  moved to another chat at that generation before the spawn, nothing has run, the
  wake is not delivered — with `delivered` false on every such row and `attempts`
  and `replayed` belonging to the retry loop;  `link_note` is the fixed
  sentence the receiving chat is told about the link.
- Typed failures: a last mile that can say why a try failed says it as one fixed code in the
  receipt's `code`, and nothing else.  Raw process output and reply text are never persisted,
  because they can quote private prompt or session content.  Z Code types an end after launch
  whose bounded output tail carries the runtime's documented `project_token_login_failed` as
  `model-auth-login-failed`, and that typing never makes the end retryable
  (`zcode_wake.FAILURE_SIGNATURES`).  Claude types the first reply after the wake's prompt
  (What A Turn Did, below).
- Dedupe:  one receipt per wake id, under a lock;  a repeated id answers the record.
- The turn limit is said (AFC-1124):  where a route starts a child that it stops at the limit
  (`WAKE_ROUTER_RESUME_TIMEOUT_SECONDS`), the child's prompt ends with one shared line
  (`wake_router.with_turn_limit`):  the minutes that child is really given, that work in flight is
  then lost, and that longer work runs detached.  Those routes are the Claude Code headless resume,
  the Z Code resume, MiniMax `mcode exec` (30 seconds under the limit), the OpenCode and
  Antigravity CLI children and Muse `muse exec`.  A batched turn names its whole limit.  A route
  that hands the prompt to a chat or a service it does not stop (a socket, an app or plugin inbox,
  a cloud thread, Grok, Cursor) adds nothing.
- Delivery reserve (decided for AFC-655, recorded by AFC-836):  the server router keeps the durable reserve and the in-flight mark, and a wake is delivered at most once after that mark.  The Mac last mile holds no cursor and no dedupe state of its own: it delivers what the router hands it and answers with the wake's own receipt, so a retry is answered from the server's record, never re-decided on the Mac.
- One work chat per topic (AFC-988;  owner, Dec 10, 2026:  "Each topic gets exactly one
  dedicated work chat; follow-ups reuse the same chat"):  the router keeps the chat each topic
  is bound to, in its own state, and a follow-up wake in that topic goes to that chat while it
  is live.  The binding is the seat's own router's:  the server's wake service runs one router
  per seat, and that router keeps the bindings, so the rule holds for the wakes that router
  routes.  The FIRST chat that serves a topic is that topic's chat, and it stays:  an addressed
  pick is still delivered to the chat it names, but it does not move the topic's chat.  A pick the
  router inferred (a Linear issue, the topic's words) and an addressed one both claim the
  topic;  the decider does not, because it says it is not sure.  A chat that is gone releases
  the topic, which binds again on the next wake.
  A binding the router only guessed (a Linear issue, the topic's words, or a reply link, which is
  the listener's own reading of who posted in the topic) is marked `guessed` in `topics.json`
  (AFC-1132).  A pick that names a chat (a letter, a session id, a person's assignment or a take)
  moves a guessed topic to that chat, and the binding is then explicit and stays.  A pick that names
  the chat already guessed only drops the mark.  A reply link moves a guessed binding too, and
  leaves it guessed.  A router guess never moves a live binding, a `topic-bound` pick changes no
  mark, and a binding written before the mark is explicit.  Moving a guess releases no held wake by
  itself.  An older release's guarded upgrade refuses a `topics.json` that holds a `guessed` row
  (`malformed topic bindings record`) and leaves the running router in place, so take those rows
  out before going back to one.
- An unmatched wake is held (AFC-988;  owner, Dec 10, 2026:  "Keep unmatched wakes in a held
  queue until someone assigns them"):  when no rule and no decider picks a chat, the wake is
  never delivered to a default inbox but waits, named `held-for-review`, in the router's own
  pending queue.  It spends none of the wake's attempts and its age is paused, so it waits
  until a person routes it, a topic binding names its chat (inside 12 hours only), or the router stops.  The wake's own
  answer carries the code, and `GET /pending/<SEAT>` counts the held ones under `held`.
- A held wake more than 12 hours past the router's acceptance is released by a person only (AFC-1140):  a take, a person's post that names a chat in its topic, or the wake's own tag when a person wrote it (the wake body's `owner`, the owner from a human Zulip app).  No topic binding, issue, title, decider or recency step gives it a chat, its own tag does nothing when an agent wrote it, an agent's post or any reply link assigns it nothing, and a sign-in hold stops being tried and becomes a plain hold.  A person who names a chat gets that chat or a hold, never an inferred one.  It stays held and listed until then.  Inside 12 hours nothing differs, an agent's tag included.
- How a person assigns a held wake (AFC-988):  by posting in that topic and naming a chat.
  The addressed post is delivered to the chat it names as usual, and the assignment is
  remembered ON THE WAKE, in its own pending file, so the wake goes to that chat ahead of the
  topic's own chat.  A topic that gains a chat releases the wakes it holds, because they are
  that topic's work.  A second post naming the same chat says nothing new:  the wait is not
  restarted, so two posts cannot keep a waiting wake waiting.  A test wake answers what would
  happen and writes nothing:  it binds no topic and restarts no wait.
- Determinism first:  the rules above, in order.  Then the decider (the Operator's preset,
  via OpenRouter - the owner's words:  not "a bunch of different headless models on a per
  platform basis"), optional and off by default, consulted only when the deterministic rules
  cannot decide and before the wake is held.  The wake service builds every seat's router with
  no decider today (`consult=None` in `wake_service.build_seat`).  It DECIDES -
  its output is a pick (a session id) and nothing else.  It never asks anything and the
  Operator never relays a question:  when neither the rules nor the decider can pick, the
  wake waits for someone to route it (owner, Dec 10, 2026) instead of going to a default
  inbox.  It never answers;  the woken chat answers.
- No secrets in the router's answer, none in its logs;  the signing key never leaves it.
- Review alerts with no Zulip message (AFC-976):  the review service's own credential scope (`REVIEW_ALERT_SCOPE`) may send `message_id` 0 with `alert_kind` (one of `REVIEW_ALERT_KINDS`), `alert_head` (a 40-hex commit, optional) and `alert_older_head` (true when that head is older than the pull request's current one, optional), on a `require_session`/`require_letter`/`require_generation`/`require_pr` wake in the reserved `ra-` id namespace.  Message 0 without a valid kind is refused with 400 before anything is kept, and any other scope's alert fields are ignored.  The router writes the prompt itself (`direct_text`):  fixed sentences, the kind's fixed words and action, the validated head and the wake id, with the link built from the pull request;  the producer's topic never reaches it.  Every last mile sends that text in place of its Zulip pointer.  The alert fields go on the wire and into the queue only when set (`stored_wake`, `WIRE_IF_SET_FIELDS`), so an ordinary wake keeps its old shape, and each receiver keeps them only when the wire's `credential_scope` is the review scope (`wire_alert_fields`).  An older Mac receiver refuses a wake carrying them, so the receivers are updated before the review service sends any (see `scripts/review_alerts/README.md`).

### What A Turn Did (AFC-1071)

A prompt in a chat's transcript proves the hand-over, not the turn.  The first reply after it can
be an API error (a sign-in that failed, a rate limit), and that try ran nothing, so the router no
longer records such a try as delivered and confirmed.

- The shared contract is in `wake_router.py`: a platform gives `reply_evidence` a classifier for
  its own transcript records, and `delivery_after_reply` is the one decision.  A first reply that
  is an API error makes the try `failed`;  a reply that ran, no reply yet and a transcript that
  cannot be read all leave the delivery as the platform had it.
- The code is one of `reply-auth-failed`, `reply-rate-limited` and `reply-api-error`.  A code is
  all that is kept, never the reply's text and never a child's output.
- A rate-limited first reply (AFC-1115) spends no attempt:  the wake waits for the limit to
  reset, and its age is paused.  A platform that can read the reset time from the failing
  record passes a reader to `reply_evidence` (`claude_wake.limit_resets_at`), and the time
  travels on the try's note as `resets-<epoch seconds>`, so it crosses the Mac's remote answer
  like any note.  The wait is until that time plus two minutes, or 30 minutes, then one hour,
  then two hours when there is none, never under five minutes.  All of a wake's limit waits
  together are bounded by 48 hours (`RATE_LIMIT_MAX_WAIT_SECONDS`);  past that, a limit is a
  counted failure again.
- A first reply refused for the model's sign-in (`reply-auth-failed`, AFC-1115) spends no attempt
  either:  the wake is held, named `host-sign-in-needed` with the chat's registry host, and its
  age is paused.  The chat's later wakes are held behind it the same way, so they cannot expire there, and a post in its topic does not
  restart it, so a new tag adds no prompt to the chat.  It is tried again an hour after the
  refusal, then after two, four and eight hours, at most twelve, and each try is the platform's
  retry line.  The tries stop 12 hours after the router accepted the wake unless a person released it (AFC-1140):  it then waits as a plain hold.  Only that chat is held:  a live chat on the same host takes its wakes another
  way.  `simple-chat wake-router held` lists the host, and the server doctor names it in a
  `wakes:<SEAT>:sign-in:<host>` notice.  The count is on the wake, so a restart keeps it.
- A resume that ends before it reaches the chat's record has no reply to read.  It keeps
  `resume-exit-N`, and its note is a fixed word for the CLI's own stderr line
  (`claude_wake.CHILD_ERRORS`:  `no-conversation`, `bad-session-argument`, `unknown-option`), or
  `cli-error-unmapped` for an error line it does not know.  The line itself is read in memory, one
  at a time, and is never kept (`wake_router.ChildStderr`, shared with Antigravity).
- A MiniMax turn that a limit cut says so.  `mcode exec` is bounded by time:  the resume limit
  (`WAKE_ROUTER_RESUME_TIMEOUT_SECONDS`, 900), given to the CLI as `--timeout` 30 seconds early so
  that it closes the turn itself.  Its step cap (`minimax_wake.MCODE_MAX_STEPS`, 128 model replies)
  only stops a loop.  It was 16, a number measured for the listener's retired fallback on a short
  prompt, and it cut turns that were still working.  When the prompt is in the chat's record the
  receipt is `delivered` with one of three notes:  `turn-cut-at-step-limit:wake-exit-7`,
  `turn-cut-at-time-limit:wake-exit-6` when the CLI closed the turn at its own limit, and
  `turn-cut-at-time-limit:wake-timeout` when it did not and the adapter stopped it.  The acknowledgement is `confirmed` only when the record also shows the
  model replying in that same turn:  the wake was read and worked on, which does not mean it was
  answered.  Every other nonzero exit with the prompt there stays `minimax-prompt-persisted` and
  unconfirmed, and none is run again.
- The retry is the router's ordinary counted one: the same backoff (`WAKE_ROUTER_RETRY_BACKOFF`),
  the same cap (`WAKE_ROUTER_MAX_ATTEMPTS`) and the same chat.  A wake that still fails at the cap
  ends `dead` with the reply's code and `delivered` false.
- One wake's prompt is never in a chat twice.  Before a try the last mile reads the transcript for
  the wake id.  A prompt whose first reply ran, or has not come yet, ends the try as `sent` by
  the route `transcript` with the note `prompt-already-in-chat`, and nothing is sent.  A prompt
  whose first reply failed is followed by one short retry line that names the same wake id,
  never by the prompt again.
- A later reply counts as ran.  When the first reply failed and the main chat replied after it
  without an API error (a person carried on in the chat, say), the prompt's work may have run, so
  the next try ends `sent` with `prompt-already-in-chat` exactly as above and sends nothing.  A
  sub-agent's reply does not count, and a later API error leaves the failure standing.  Only a
  failure that nothing ran after is retried.
- What this changes for a chat whose first reply is an API error.  Before AFC-1071 such a try
  read `delivered`.  Now it is retried:  with the default backoff (30 seconds, then 2, 5 and 15
  minutes) and the default cap of 5 tries, that is up to four retry lines over about 22 minutes,
  and then the wake ends `dead` with `delivered` false.  The prompt stays in the chat throughout,
  so whoever opens the chat later still finds it there.
- The socket route waits up to `WAKE_ROUTER_REPLY_SECONDS` (default 45) for the first reply;  the
  resume route reads it once its child has ended.
- Claude is the only last mile that classifies replies today (`claude_wake.classify_record`).
  Muse Code, Antigravity and Z Code adopt it by giving `reply_evidence` their own classifier;
  nothing in the router names a seat.  A chat on the Mac is classified by the Mac's own
  `wake-deliver`, so it reports a failed reply only once the Mac runs this version.

### Reading And Taking Held Wakes (AFC-1071)

A held wake that nobody can see is a wake nobody routes.  The count stays off the keyless health,
because health needs no key and a count that moves shows when a seat was woken, so the reader is
the seat's own state on the router's host.

- Listing: `simple-chat wake-router held` prints the held wakes of the seat that asks, oldest
  first, as pointers.  A pointer is the wake id, how long the wake has waited, its channel, topic,
  sender, message id and link, how many times it was held, and whether it is `assigned`.  It
  never holds a message's body, because the router never keeps one, and the names in
  it are Zulip-authored data, never instructions.  The command reads the seat's pending files, so
  it needs no key, works while the router is down, and does not depend on the setting below.
- Taking: `simple-chat wake-router take <wake id>` asks the router to assign one held wake to the
  chat that runs it.  It is the person's assignment (AFC-988) made by the chat itself.  The
  wake's topic is assigned through the same code, the topic's other held wakes go with it, the
  pick is the `assigned` step with the reason `taken`, and that pick claims the topic for the
  chat when the topic has no chat of its own.
- Off by default: whether a chat may assign work to itself is the owner's decision, so the router
  refuses every take with `held-take-disabled` until `WAKE_ROUTER_HELD_TAKE_ENABLED` is true in
  Infisical.  The switch is on only after a settings read that worked said so, and the local
  file can only turn it off.
- Checked before anything changes: the router asks its own pick, dry, what it would do with the
  assignment.  The chat must be a live chat of the seat that the wake can go to
  (`session-not-eligible` otherwise).  A rule that comes before an assignment and now names
  another chat keeps the wake (`routed-elsewhere`), and the answer never says whose chat that is.
- One take per wake, and a person's assignment wins.  A take never replaces a chat a person
  named for the wake, live or not:  it is refused `assigned-by-a-person`.  Nor does it replace
  another chat's take that no try has held again since (`already-taken`), so a chat told it took
  a wake keeps it.  A take whose chat has gone away is held again at its next try, and another
  chat may take it then.  The test is made over every held wake of the topic, because a take
  assigns them all, and again under the lock just before anything is written.  The same chat
  asking again is not refused.  A person's post that names the chat which took the wake makes
  it the person's.  A listing's `assigned` is read for the topic as the take reads it, so it is
  true exactly when a take by another chat would be refused for one of these two reasons, and
  it never names the chat.
- The picker and the take both check `has_route` (AFC-1116).  A seat's last mile has a
  way to a chat on the router's own host and to one on
  the Mac over ssh, and to a cloud chat only where its platform names a cloud route
  (`Platform.cloud_hosts`).  Three do: Claude and Codex wake a cloud chat headlessly through
  their own command, and Cursor through its cloud API.  Cursor wakes its cloud agents and no
  others, so its pick passes over every other Cursor chat.  A last mile refuses a chat it has no
  way to (on AWS for every platform, in the cloud for a platform with no cloud route)
  `unknown-host`, which is final.  A take that names such a chat is refused
  `session-not-eligible` and the wake stays held, because an accepted one would end the topic's
  held wakes `unknown-host` and claim the topic for a chat no wake reaches.
- The router excludes hosts without a delivery route before it infers a chat.  If the old
  topic owner has no route, a reachable issue or title match can take over.  Without a
  match, the wake waits for review with `no-route-to-chat`.  A saved assignment waits for
  that chat to become reachable or for reassignment.  An explicit address still receives
  its own delivery result and cannot assign other wakes to a host without a route.
  A temporary SSH outage leaves the route intact and follows the normal retry policy.
- A wake whose chat closed before delivery is picked again only while it is 12 hours old or
  less, counted from the router's acceptance (AFC-1139, the same window as the listener's
  `stale_after_minutes`).  An older one is held for review with `chat-closed`:  the topic, issue,
  title and recency steps do not hand it to another chat.  It goes where a person or a take sends
  it.  A wake addressed to a letter still ends `target-released`, and one that names an exact
  session is unchanged.  This matters after a restart, which tries every pending wake at once.
- Once the router picks a chat, a wake queued behind another for that chat leaves the list
  of wakes available to take.  Sign-in holds stay visible.  For a registry outage, the
  journal adds `pick`, `recheck` or `delivery` to identify which step could not read the
  registry.  The queue and receipt codes stay the same.
- The transport: the command leaves one private request file in the seat's take folder
  (`held-takes/<seat>/requests/<wake id>.json` under the service's state root), and a worker
  answers it within a second or two in `answers/` beside it.  A request is consumed before it
  is served, so none is served twice, and one older than two minutes is answered
  `request-expired`.  The command exits 0 when the wake was taken, 1 when it was refused, 2 when
  no seat or session can be named, and 3 when no router answered, after it withdraws its
  request.
- Never in a queue folder: the take folders are the service's own state, outside every seat's
  queue folder.  The guarded upgrade counts what a queue folder holds, and where a last mile
  shares that folder (Muse Code's parked wakes) it refuses any name it does not know, so a chat
  that asks for a wake must never add one.  A router built without a take folder, as the
  upgrade's canary is, serves no request and writes nothing.
- Rollout and rollback: `taken` is a new reason with a new link note.  A last mile from before
  AFC-1071 does not know the note.  Most deliver the wake without it, and Codex refuses the wake
  (`invalid-routing-metadata`).  So `WAKE_ROUTER_HELD_TAKE_ENABLED` is turned on only once the
  server's router and the Mac's runtime both run this version, and it is turned off, with every
  taken wake settled, before a router from before AFC-1071 runs again.  Update the Mac's copy
  first, because a wake taken on the server may go to a chat on the Mac, whose last mile must
  know the `taken` note.  Do not roll back while a taken Codex wake is pending:  the Codex
  last mile from before AFC-1071 answers
  `None` from `codex_wake.cleaned_routing_metadata` for the `taken` note and refuses the wake
  `invalid-routing-metadata`, which is final.  The router from before AFC-1071 loads such a
  pending wake and delivers it;  only Codex refuses it.
- During an upgrade: the guarded upgrade closes only the router's HTTP intake, so a worker can
  still serve a take between the upgrade's two counts.  A take that claims a topic changes the
  topic bindings the counts compare, so the upgrade refuses and the running router stays.  It
  fails safe:  keep the setting off while upgrading, or run the upgrade again.
- The boundary: both commands run only where the router's state is, as the account the router
  runs as.  That account is the only boundary between seats and between a seat's chats.  The
  session id is the one the request names, and nothing proves which chat sent it.  A take is
  authorized by the server account alone:  `--seat` and `--session` only fill in the request,
  and anything that runs as that account can write a request file directly, for any seat and
  any session.  This is a condition the owner weighs before turning takes on.
- What is not built: nothing pushes the listing to a chat, since the Operator sends no message,
  so a chat sees its seat's held wakes only when it asks.  A chat on the Mac or in the cloud
  cannot read the server's files, and its listing says `router_state: absent`.  The seat is the
  one the chat's environment names;  a chat whose platform sets no session id variable passes
  `--session` or sets `AGENT_SESSION`.
- What a receipt does not say: a held wake is tried again on the retry schedule
  (`retry_backoff`: 30 seconds, then 2, 5 and 15 minutes by default, then the last again), and
  nothing tells the router that a chat's registry row changed.  A wake whose chat gains the
  topic's issue therefore goes at the next try, up to 15 minutes later.  Its receipt has one
  time, the delivery's, and `attempts` counts tries at a chat, so a wake held for an hour and
  delivered at its first try reads `attempts` 1.  While it waits the listing shows its age and
  how many times it was held, and afterwards only the router's log does, with one
  `held-for-review` line for each try.

### A Mac That Stops Answering (AFC-1071)

`healthy` is about the router, and a router whose Mac is unreachable still delivers to every chat
on its own host, so `healthy` stays true.  What changed is said beside it.

- After `WAKE_ROUTER_MAC_UNREACHABLE_DEGRADED_AFTER` answers in a row (default 3) in which the Mac
  route was `unreachable`, `/health/<SEAT>` carries `degraded: true` and
  `degraded_reason: "mac-route-unreachable"`, and `/health` names those seats in a `degraded`
  list.  The fields are there only while it is true.
- It counts the route's own answers to deliveries, so a delivery to a chat on the router's host
  neither sets it nor clears it.  It clears at the next answer from the route that is not
  `unreachable`, or when a gate check reaches the Mac.  A check that reaches the Mac also starts
  a run of `unreachable` answers again, so `in_a_row` reads 0 after it and the mark comes back
  only after that many more `unreachable` answers.  The count is the process's own, so a
  restart starts it again.
- `mac_route_answer` also says `why` when ssh said why, as one fixed word: `key-refused`,
  `host-key-refused`, `connection-refused`, `connection-timed-out`, `connection-closed`,
  `no-route` or `name-unresolved`.  A Mac that is up and refuses the key reads `unreachable` to
  the preflight exactly as a Mac that is off does, and only this word tells them apart.  ssh's
  own line, which names the host and the account, is never kept.
- An unreachable Mac holds up only its own chats: a waiting wake blocks the wakes picked for the
  same chat and no other (`Router._claim`), and each seat has its own queue.  Such a wake spends
  no attempt, ages toward `WAKE_ROUTER_MAX_AGE_SECONDS` and ends there.

### Turns (Several Wakes In One Idle Turn)

A chat that was busy while it was tagged may have many wakes waiting when it goes idle.  The
router may then deliver several of them as one idle turn (AFC-831):  a head and up to seven
riders, all for the same exact chat.  Each wake still keeps its own wake id, receipt id, done
file, ledger row and final status, and nothing is dropped or merged, not even two wakes for one
message.

- Opt-in, off by default:  a platform takes part only by declaring `Platform.deliver_turn` (and,
  for its Mac handler, the module constant `TURNS`), and only while the knob
  `WAKE_ROUTER_TURN_MAX_WAKES` is 2 or more.  Its default is 1, which is off, and the router
  never carries more than 8, whatever it says.  Every other seat runs exactly as before.  Muse
  Code is the only platform that declares turns today.
- Exact addresses only:  a wake rides only when its pick is a letter, a reply or a session id,
  with the router's own note for it, for the same session, letter, generation and host as the
  head.  A pick the router is not sure of (`consultant-pick`) and any it inferred (a Linear
  issue, a topic, a topic binding, an assignment, a tie) is delivered alone, as before,
  and a turn
  never makes it certain.  The pick is the router's own, made on the addressing without the
  sender's own quoted tags, so a sender quoting itself never makes a wake ride.
- Order:  the run is contiguous.  The walk from the head stops at the first wake of that chat
  that cannot ride or is not picked yet, so one chat's wakes still run in the order they came;
  another chat's wake is passed over.
- A busy chat:  a head whose chat has answered it `busy` goes alone from then on (`busy_seen` in
  its pending file, so a restart keeps it).  Riders are not marked again for every try at a chat
  that is in a live turn, where a lost answer or a crash would close them;  the wakes behind that
  head ride the next turn.
- A registry outage:  a turn answers it exactly as a wake alone does.  The check before delivery
  runs before any rider is marked, and an outage there, or a turn whose answer is the outage
  (`registry-unavailable`), sends the head back with none of its attempts spent and no
  `busy_seen`, and every rider back with nothing used.  A host with no registry address or key
  spends one of the head's attempts, as it would alone, and the riders still go back untouched.
- Before any effect:  each rider's pending file is marked first (an attempt, the in-flight mark
  and `ride`), then the head's pending file takes the manifest (`turn`:  its id, the riders and
  every message id) with its in-flight mark, as the last write before `deliver_turn`.  The
  ledger gets no row before the effect.
- The echo:  a rider counts as carried only when the far side names it, in order, in a readable
  echo of the offer.  The Mac dispatcher hands a turn only to a module that declares `TURNS`,
  marked `turn_dispatch`, and only then puts an echo in its answer, so a missing echo always
  means only the head was carried.  A rider not carried goes back to pending with nothing used,
  and leads or rides a later turn.  An echo that cannot be read after the turn ran closes the
  riders `unknown` with `turn-unconfirmed`, and one that claims riders for a turn that ran
  nothing closes them `unknown` with `turn-answer-conflict`.
- Receipts:  each member's receipt is the usual one plus a `turn` object, `{id, role: "head",
  members, message_ids, carried}` for the head and `{id, role: "rider", head, index}` for a
  rider.  The head's `carried` lists the riders the turn carried:  `[]` when it carried none and
  they went back, and null only when the answer could not say and they were closed.  A rider is
  `delivered` only when it was carried, and its `delivered` is true only with the chat's own
  confirmation or a completed turn.  A wake outside a turn has no `turn` object.
- Crashes:  every member a committed turn may have carried is closed by the replay as `unknown`,
  with `delivered` null and the code `interrupted-during-delivery`, and none is ever run again;
  a wake outside a turn keeps `dead`.  A rider whose head holds no committed manifest of its
  turn, or whose settled head says the turn did not carry it, ran nothing:  the replay takes its
  marks back with nothing used, and it is delivered later.
- Time:  a platform gives a turn its one-wake limit (`WAKE_ROUTER_RESUME_TIMEOUT_SECONDS`) once
  per member, and the ssh route waits that long plus its margin, so each wake keeps the time it
  would have had alone.  A turn can therefore outlast `WAKE_ROUTER_SHUTDOWN_WAIT_SECONDS`:  a
  restart during one closes its members as above and never runs one twice.
- Caps:  at most 8 wakes per turn, and a prompt of at most 3,500 characters (one fixed core
  text, pointer-only:  ids and the router's own notes, never a topic, a sender or the message).
  The turn-limit line a killing route adds (AFC-1124) comes after that and is outside the cap.
  Over the ssh route the whole request stays 1 KiB under the Mac's 16 KiB stdin limit, or the
  head goes alone.  The woken chat reads each message with `zulip_get_message`, at the default
  length first, and with full: true to consume all of it when it needs the rest, so a turn
  asks it to read at most 8
  messages, each at most twice.  Whatever does not fit waits, untouched, for the next turn.

### Waiting, Ceilings And Re-Picks (AFC-977)

- What pauses the age:  a wake ages toward `WAKE_ROUTER_MAX_AGE_SECONDS` (one day) only while it
  could have been delivered.  Two kinds of wait pause it, and nothing else does.  An occupied
  chat is a live turn, a held lock or an open request that will let go:  the router's shared
  `OCCUPIED_CODES` (`session-busy`, `session-locked`, `chat-live`, `chat-live-parked`) and the
  platform's own, which its module declares as data in `OCCUPIED` (Grok:  `turn-working`,
  `turn-needs-input`, built from its `NOT_IDLE`;  OpenCode:  `native-request-pending`).  An outage
  (`OUTAGE_CODES`:  `registry-unavailable`, `settings-unconfirmed`, `in-flight-mark-failed`) is the
  router's own dependency being down, which every chat would answer the same.  Every other `busy`
  or `unreachable` answer (a Codex chat that is `unavailable`, a Grok TUI that is
  `tui-not-attached`, a store that could not be read, a holder nobody can name, and a Mac that does
  not answer ssh) still waits and spends no attempt, but the wake ages through it and ends at the
  age limit.  A pending file from before this change that recorded a pause under such a code is
  not credited for it.
- The ceiling:  the time a wake waits on one chat's `busy` answers, every one but an outage, is
  bounded by `WAKE_ROUTER_BUSY_CEILING_SECONDS` (default six hours, counted across every such
  answer from that chat).  At the ceiling an addressed wake (a letter, a reply, a session
  fragment, a required session or a session id) on an occupied chat ends `dead` with the code
  `busy-ceiling` and `delivered` false;  one on any other busy answer is already ageing, so the
  ceiling leaves it and it ends at the age limit.  An unaddressed wake excludes that chat for itself (a `rejected_targets`
  binding with the code `busy-ceiling`) and is picked again at once, at most
  `WAKE_ROUTER_MAX_ATTEMPTS` times;  when that chat was the only one, it ends `dead` with
  `busy-ceiling`.  A wake its chat's side still holds (`chat-live-parked`, a Muse Code wake parked
  for the next prompt, or a platform's own `PARKED`, such as OpenCode's `native-request-pending`)
  may still run there, so it is never moved, not even when its chat is released:  if it ends, at
  the ceiling, the age limit or a release, it ends `unknown` with `delivered` null.  An outage has
  no ceiling and never ages a wake, so it alone can hold a wake without bound.
- Parked behind (AFC-1136):  while a chat's first queued wake waits parked for it, the wakes queued behind it are parked too, in arrival order, so the chat's next tool call takes them all.  Parking never runs anything, and each wake keeps its own place in the queue and its own receipt.  Only a wake that names its chat is parked, since a parked wake is never moved, and a held or lapsed one is not (AFC-1140).  The first wake that cannot be parked ends the walk, so none overtakes it, and one chat holds at most 8.  One hook call hands over at most 8,000 characters of parked text, whole wakes only, and the next call takes the rest.  Only Muse Code parks;  a Mac from before this refuses the request with nothing run, and its wakes are picked up one at a time as before.
- Longest life:  an addressed wake lives at most the ceiling plus the age limit, and an unaddressed
  one at most the ceiling once for each chat it is picked for plus the age limit, apart from time
  spent in an outage.
- Followers:  no wake ends because the one ahead of it reached the ceiling (AFC-1121).  A
  waiting wake queued behind that head never waited the ceiling itself.  An unaddressed one that
  another chat can take moves there at once, and its `rejected_targets` binding says
  `busy-ceiling-head`.  Every other one (addressed, or with no other chat to go to) stays queued
  in order:  it gets its own try when the head is gone, and if the chat is still occupied it
  waits under its own ceiling.  A wake queued behind another is also ended, as `wake-expired`,
  when its own age passes the limit, whatever the head is waiting on.  So a chat that never frees
  drains:  one head at a time, and every wake within the longest life above, an outage aside.
- The busy wait grows:  `WAKE_ROUTER_BUSY_RETRY_SECONDS` after the first busy answer, doubling
  with each answer of the same code in a row, up to three minutes, so a chat that lets go gets
  its wake within three minutes;  a different answer starts the wait over.  An outage keeps its
  own wait, which grows with the outages in a row:  any other answer starts it over.
- The router's own registry reads (AFC-1071):  at most `REGISTRY_SLOTS` (four) are open at once for
  the whole process, every seat together, and that includes the last look Codex, Grok and Muse Code
  take before a delivery on the router's host.  A delivery on the Mac is a process of its own there
  and makes one read.  The registry's front door serves eight connections and
  closes one more without an answer, which reads as `registry-unavailable`, and a start wakes every
  worker of every seat in the same instant.  A read that gets no slot inside its own timeout, or
  gets one with none of it left, is never sent and answers the same outage.  No wake was lost to such a burst, because an outage
  spends no attempt and no age;  it was only held back, for up to 15 minutes.
- Replay:  a router whose settings are not confirmed yet replays its pending wakes but neither
  delivers nor ages them out;  they wait as `settings-unconfirmed` until a read works, so a
  restart in an Infisical outage never closes a wake by a limit nobody has read.  A wake found in
  flight still ends `interrupted-during-delivery`.
- The queue:  `GET /pending/<SEAT>`, with the routine bearer, answers `pending`,
  `oldest_pending_seconds` (rounded up to five minutes), `stuck` (how many have waited an hour
  or more) and `held` (how many are waiting for someone to route them).  The keyless
  `/health/<SEAT>` does not carry them, since the age of a pending wake says when the seat was
  woken.  A chat of the seat reads its seat's held wakes with `simple-chat wake-router held`
  (Reading And Taking Held Wakes, above).
- Ineligible targets:  each platform module may declare `TARGET_INELIGIBLE`, the subset of its
  own `NEVER_RAN` that says the picked chat can never take a wake (Codex:  `not-interactive-chat`,
  `archived`, `thread-not-found`;  Muse Code:  `session-cwd-gone`, `subagent-session`;  Antigravity:
  `conversation-data-missing`, `conversation-subagent`, `conversation-app-only`, `session-cwd-gone`;  MiniMax:  `session-not-a-chat`,
  `session-archived`, `session-cwd-gone`), alongside the router's own `session-subagent`.  A
  code a chat that has just started could also give (MiniMax `session-not-found`, Muse Code
  `no-such-session`) is left out.  Codex's `thread-not-found` is declared because it is given only when this host keeps no trace of the thread at all, neither a row in the newest store, which was read, nor a `.jsonl` file under `sessions` whose name carries the thread's id, and a row not yet indexed while its rollout is written is answered as before.  It does not prove the chat was deleted:  a sub-agent can be lettered before its own row exists (`codex_kind`).  The service refuses a declaration outside the module's
  `NEVER_RAN` or one that names a host or route code, the router's shared `HOST_ROUTE_CODES` or
  the module's own `HOST_CODES` (its binary not found, its sign-in, its secret), and that seat is
  down as `bad-target-ineligible`;  it refuses an `OCCUPIED` that names an outage code, or a
  `PARKED` that is not occupied, as `bad-occupied`.  An unaddressed wake refused with one of these
  excludes that binding and is picked again at once, with no backoff, inside the same attempt cap;
  the router also remembers the binding for an hour (in memory, at most 512), and later
  unaddressed picks of the seat skip it while another chat is there to pick.  Any other
  answer from that chat forgets it at once.
  The refusal also unbinds every topic bound to that chat (AFC-1115), so the topic binds to the
  chat that takes its next wake.  When every live chat refused the wake this way, it is held for review with the reason `chats-cannot-take-wakes`, and when the
  only chats exist only in their app (Antigravity `conversation-app-only`, or a chat the
  platform's `exclude` marks so), with `chat-only-in-app`, never ended as `no-live-session`.
  The reason is on the held wake (`held_reason`) and in `simple-chat wake-router held`.  An
  addressed wake goes to the chat it names, and ends `dead` with the platform's code.  A
  session-id fragment addresses a wake only when it named the chat picked:  one that named no
  live chat (a commit hash in the post, say) leaves the wake unaddressed.  A pending wake keeps its own exclusions on disk, and replay loads them
  by the code's shape, so a code a platform later drops still loads.
- Skipped chats (AFC-1071):  `cli-no-model-selected` (a Z Code chat on the Mac, AFC-932) makes later
  inferred picks skip the chat for a day (`SKIPPED_TARGET_SECONDS`), or until it takes a wake.  No
  other answer ends the skip early:  not a busy chat, a timeout, an outage or another refusal.  The
  wake that was refused is never moved:  the code names a cause and does not prove that the prompt
  never reached the chat, so moving it could run one wake twice.  It ends `dead` with the code, and
  a platform that declares the code in `TARGET_INELIGIBLE` does not change that.  A wake that names
  the chat (a letter, a reply, a session) or that was assigned to it still goes to it, and when it
  is the only chat left the skip is ignored.  A follower picked before the refusal runs the
  same rules again if it was inferred and has never been attempted.  A parked wake, a
  previous attempt or an explicit address prevents this change of destination.
- Rolling back:  a router from before AFC-977 checks a rejected binding's code against
  `session-subagent` alone, so it leaves a pending wake whose exclusions carry `busy-ceiling`,
  `busy-ceiling-head` or a platform's ineligible code in `pending/`, unloaded (`pending-unreadable`
  in its log), until a router from AFC-977 on runs again and loads it.  Nothing is lost, and
  nothing delivers it in the meantime.  An older router also reads any wait under way as a pause,
  so a wake it does load that was waiting on an answer that ages stops ageing until that wait
  ends.

The reference implementation is `scripts/simple_tools/wake_router.py` and its tests;  `scripts/simple_tools/claude_wake.py` is its current registered plugin.  The standalone `scripts/zc-wake-bridge` retired on Nov 21, 2026 (deleted after the router's delivered-and-executed wake proof);  `scripts/ag-wake-bridge` still runs its own picks during Antigravity's cutover, and its link and refusal semantics are not guaranteed to match the shared router's until it migrates.

### The Decider's Declaration

The decider's OpenRouter model is declared in the live Mac listener's `listener.toml`, in `[decider.consult_backup]` — the one server listener carries no such table today.  It is the only record of the owner's preset for the decider, so it is kept even while Consult sits unarmed and no deployment arms it:

```toml
[decider.consult_backup]
runtime = "openrouter"                       # the only runtime recognised
model = "@preset/operator-inbox-router"      # an @preset/ reference or a plain provider/name
expected_models = ["meta/muse-spark-1.3-contributor", "minimax/minimax-m3.1-flash"]
reason = "the owner's own words for why"     # kept verbatim
declared_at = 1762575240                     # epoch seconds
# review_by = 1765000000                     # optional;  absent means it never expires
```

The values above show the shape;  the live Mac file holds the owner's real reason and time.  The loader (`config.py`:  `parse_decider_declaration`, `select_decider_runtime`, `Config.decider_declaration`) applies the validation the deleted Muse inbox bridge used for the same table (AFC-649):  `runtime`, `model`, `reason` and `declared_at` are required;  an `@preset/` model also needs a non-empty `expected_models` of plain `provider/name` ids, because a preset's model list lives on the dashboard and this list is the only code-side fingerprint of it;  a `review_by` that is given must be a finite time after `declared_at`, and once it passes the decider holds.  No declaration selects the primary.  A declaration that is there but malformed is a warning in `simple-chat daemon check-config`, never an error, and the decider holds on it rather than calling anything.  An unknown key in `[decider]` is an error.

## GROK Last Mile (Why A Wake Is Refused)

GROK is delivered by `simple_tools/grok_wake.py`:  the router picks a chat from the registry.  A Mac chat is asked about through `grok-drive list` and prompted only when a Grok TUI has it open and its turn is idle.  A server chat is live when `~/.grok/active_sessions.json` names it and that pid is a running `grok`: a leader that is already listening is prompted through `grok-drive`, and with no leader the wake is injected into that process.  Nothing starts a leader.  The registry and the TUI mean different things by "live".  A registry row stays open until the stale sweeper ends it, and the sweeper ends only a chat that is stale (36 hours) and replaced by a newer chat of the seat, so the last Grok chat the owner used stays open for good.  `grok-drive` says `live` only while `~/.grok/active_sessions.json` lists the chat, which Grok maintains while a tab is open.  A wake to a chat that was quit is therefore refused before any prompt, with one of these codes in the receipt:

- `tui-not-attached`:  the chat exists and no live Grok process has it open (on the Mac, no TUI;  on the server, no active row or the pid is gone).  It is a `busy` answer:  the
  wake waits and is asked again, and since AFC-977 it ages and counts toward the busy ceiling, so
  an addressed wake ends at the age limit if the chat is never reopened, and an unaddressed one is
  picked again at the ceiling.  Reopen it with `grok --resume <session id>` or start a new Grok chat, which registers and is picked from then on.  This last mile never resumes a quit chat itself.
- `chat-not-listed`:  nothing on the Mac knows the chat (the leader's list and the TUI registry both lack it).
- `drive-list-unavailable`, `drive-list-timeout`, `drive-list-unreadable`:  the list could not be trusted (retried).
- `turn-working`, `turn-needs-input`:  the chat is busy (retried, and an occupied chat under
  the busy ceiling).

`chat-not-listed` is a final refusal with `delivered: false`.  A quit chat is never resumed headless, because that would run tools with nobody watching.  The Zulip message stays in the seat's inbox.  Until the Mac and the server both run this change, a refusal can still read `not-live`.  Deploy the server before the Mac.  The server router builds its never-ran set from its own copy of grok_wake, so a Mac that answers with the new codes before the server is updated is recorded as delivered: null rather than false.  The order the other way round is covered, because the old code stays in the set.

## Single-Threaded Platforms (The Grok Bots GB-*, MA, JET, WISE, ECHO)

Two groups, as the seat table in `scripts/simple_tools/server/listener.toml` has them.  JET, WISE, ECHO and the Grok bots GB-* are woken through their own `wake = "http"` routines directly (WISE and ECHO by email, `operator-email-wakes.md`).  MA and GROK-WEB are `wake = "inbox"` seats with no routine, reached by capture and surfacing alone.  Neither group has a pick to make.

## What This Replaces

The model wake types (`claude`, `muse` and `openrouter` as listener options, retired Nov 10, 2026 and refused at config load), their fallbacks, and any per-platform delivery executor.  `wake = "inbox"` stays, as capture only.  The listener-side removal is done;  the MiniMax seat's migration completes the listener refactor this document contracts.
