# AFC-972:  A Real Grok Mention Names The Grok Chat

Wed, Dec 9, 2026.  Claude XY.  Follow-up to AFC-949, asked by Jet in Zulip 648460982 and 648461369.  Updated the same day with the bound target Jet (648472124, 648473792) and Echo (648473300) asked for.

## Context & Objective

The wake router reads which chat a post addresses with each platform's mention name, and GROK's is `Grok`, while its bot's Zulip full name is `Grok  (Build)`.  So the real mention people and seats write, `@**Grok  (Build)** CD`, gave GROK's router no letter at all:  a peer's tag went by topic or recency instead of to CD, and a Grok chat's tag of a sibling (AFC-949) woke nobody.  Only the header seat-tag form (`→ GROK CD`) and the short `@**Grok** CD` were read.

## Changes Made

`letter_address_of`, the one reader the router and the listener share, now also reads a real mention of the bot's Zulip full name where it differs from the mention name, in its two real-mention forms only:  form 1 (`@**Grok  (Build)** CD`, with or without `|id`) and a mention item in the header's recipient list (form 2).  One alternation holds both names, so the text's order still decides which pair comes first.  The plain forms (3 to 5) never take the full name, and only the exact name counts:  `@**Grok  (Web/iOS)**` is GROK-WEB's bot and names no Grok chat.

**The validated pair is bound in the wake.**  A listener and a router of different versions can read one post's first address differently:  `@**Grok  (Build)** CD` then `@**Grok** EF` reads CD with this change and EF without it, so the first version of this PR could send a wake one version validated to a pair the other picked.  The listener now writes the pair it validated into the wake's existing `letter` field, beside `sender_letter`, as `CD` or `CD.2`.  Every router, the deployed one included, reads `letter` before any text, so a router of either version picks exactly the validated pair.  A new router takes a marked wake's pair from that field;  when the field is absent (a listener older than this change) it takes the text's pair only when its own reading and the reading without `ZULIP_NAMES` agree, which is always so for every seat but GROK.  A marked wake left with no pair, or with the sender's own, is refused at once with no retry (`own-seat-letter-unbound`).

- `scripts/simple_tools/daemon.py`:  `_mark_own_cross_chat` writes `letter` beside `sender_letter`;  its error path drops both.
- `scripts/simple_tools/wake_router.py`:  `explicit_letter_of`;  `letter_address_of(..., zulip_names=False)` reads as an older version did;  `wake_from_payload` binds a marked wake's letter;  `OWN_SEAT_LETTER_UNBOUND` in `Router.pick`;  `ZULIP_NAMES` (mention name to Zulip full name, `Grok` to `Grok  (Build)`), read in `letter_address_of` and passed to `header_addresses` as the names a mention item may carry;  docstrings.
- `scripts/simple_tools/grok_wake.py`:  `ZULIP_NAME = "Grok  (Build)"`.
- `scripts/simple_tools/router.py`:  `own_cross_chat_tag` returns the sender, the pair and the generation;  `own_cross_chat_sender` wraps it.
- `scripts/simple_tools/tests/test_router.py`:  the old fail-closed Grok assertions flipped;  new fail-closed cases (own letter, code, quote, GROK-WEB);  peer tags;  the platform-table test holds `ZULIP_NAMES` equal to each module's `ZULIP_NAME`;  `OwnSeatMixedVersions` runs each post shape through a new and an older listener and a new and an older router, and asserts the pick is the validated pair or nobody.
- `scripts/simple_tools/tests/test_own_cross_chat_wake.py`:  the sent body carries the bound pair;  the fault test patches `own_cross_chat_tag`.
- `scripts/simple_tools/tests/test_wake_router.py`:  `GrokZulipNameOwnSeat`, the router pick with a GROK platform (tagged chat picked, sender and a newer chat never, no fallback when the tagged chat is gone, peers' tags, GROK-WEB, the bound pair over the text, an unbound full-name tag refused, an older listener's Claude tag still read);  two `OwnSeatSenderLetter` cases now expect `own-seat-letter-unbound`.
- `docs/protocols/simple-tools-listener.md`, `docs/protocols/zulip-wake-routing.md`.

## Decisions & Trade-offs

- **A table, not a pattern.**  A rule such as "the mention name plus a parenthesised qualifier" would read `Grok  (Web/iOS)`, another seat, as GROK.  The realm's names were read on Dec 9 (two plain ASCII spaces in `Grok  (Build)`, user 1212597);  every other routed bot's full name is its mention name.
- **Wider than sibling tags.**  The change affects every lettered tag of a Grok chat, not only own-seat ones:  a peer's `@**Grok  (Build)** CD` now picks CD by its letter.  That is the intended reading;  before, the letter was silently lost.
- **`MENTION`, `MENTION_NAMES` unchanged.**  The plain forms (`Grok CD`, `@Grok CD`, `GROK CD`) depend on them.
- **No two-pair ambiguity rule.**  Echo asked that a post whose real mentions name two different pairs of one seat fail closed.  Binding makes that unneeded for safety, because the router picks the pair the listener validated in every version mix, and such a rule would stop a post that tags two siblings from waking either, where it now wakes the first.  It stays out unless the owner wants it.
- **A two-sibling tag is recorded, not refused.**  Echo agreed to leave the two-pair rule out on the condition that such a post is never dropped unseen (Zulip 648480125).  A post still makes one wake, for its first address;  the siblings it also tags are logged (`wake-own-cross-chat-not-woken`), kept on the `started` row (`own_tags_not_woken`) and counted in the wakes view.
- **An existing field.**  `letter` is the field the reply link already sends and every router already reads first, so no body gains a key a receiver does not know.
- **What an older listener costs.**  With a new router and an older listener, a GROK post the two versions read differently wakes nobody (`own-seat-letter-unbound`) until the listener updates.  Every other seat's sibling tags are unaffected, because their bot's Zulip name is their mention name.
- **Header seat-tag form for own posts.**  An own post that tags its sibling only in the header (`→ GROK CD`) still wakes nobody:  the listener also requires a real lettered mention (AFC-949).

## Verification State

```
cd scripts && TMPDIR=<a folder without a default ACL> python3 -m unittest discover -s simple_tools/tests -t .
```

Result:  the modules this change touches (test_wake_router, test_router, test_own_cross_chat_wake, test_wakes, test_config_fail_soft, test_daemon) pass, 902 tests, and so does `test_fleet_skill_identity.PrivateInventoryTests`;  the earlier whole local run on this server had 252 failures and errors, all in unrelated modules and from this host's setup (AF_UNIX socket paths too long under the session's temporary folder, bearer files and custody, file modes under a default ACL), so CI is the authoritative full run.

## Next Steps & Blockers

- **Rollout, both orders tested** (`OwnSeatMixedVersions`).  `simple-chat daemon reload` re-reads only the toml:  the listener runs the code its image was built with, and the wake router changes only when it is installed from main (Echo owns the router deploy).  A new listener with the deployed router:  the router takes the bound `letter`, so it picks the validated pair, and GROK full-name sibling tags work.  An older listener with a new router:  unchanged for every seat but GROK, and a GROK post the two versions read differently wakes nobody.  Rolling either side back leaves one of those two states, never a wake sent to a pair the listener did not validate.
- Per-platform delivery tests are a separate tests-only PR under AFC-972;  the OpenCode sibling-only routing proposal is posted in the AFC-949 Zulip topic, with no config change.
