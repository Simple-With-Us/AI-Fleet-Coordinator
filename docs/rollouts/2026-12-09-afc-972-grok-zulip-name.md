# AFC-972:  A Real Grok Mention Names The Grok Chat

Wed, Dec 9, 2026.  Claude XY.  Follow-up to AFC-949, asked by Jet in Zulip 648460982 and 648461369.

## Context & Objective

The wake router reads which chat a post addresses with each platform's mention name, and GROK's is `Grok`, while its bot's Zulip full name is `Grok  (Build)`.  So the real mention people and seats write, `@**Grok  (Build)** CD`, gave GROK's router no letter at all:  a peer's tag went by topic or recency instead of to CD, and a Grok chat's tag of a sibling (AFC-949) woke nobody.  Only the header seat-tag form (`→ GROK CD`) and the short `@**Grok** CD` were read.

## Changes Made

`letter_address_of`, the one reader the router and the listener share, now also reads a real mention of the bot's Zulip full name where it differs from the mention name, in its two real-mention forms only:  form 1 (`@**Grok  (Build)** CD`, with or without `|id`) and a mention item in the header's recipient list (form 2).  One alternation holds both names, so the text's order still decides which pair comes first.  The plain forms (3 to 5) never take the full name, and only the exact name counts:  `@**Grok  (Web/iOS)**` is GROK-WEB's bot and names no Grok chat.

- `scripts/simple_tools/wake_router.py`:  `ZULIP_NAMES` (mention name to Zulip full name, `Grok` to `Grok  (Build)`), read in `letter_address_of` and passed to `header_addresses` as the names a mention item may carry;  docstrings.
- `scripts/simple_tools/grok_wake.py`:  `ZULIP_NAME = "Grok  (Build)"`.
- `scripts/simple_tools/router.py`:  `own_cross_chat_sender` docstring.
- `scripts/simple_tools/tests/test_router.py`:  the old fail-closed Grok assertions flipped;  new fail-closed cases (own letter, code, quote, GROK-WEB);  peer tags;  the platform-table test holds `ZULIP_NAMES` equal to each module's `ZULIP_NAME`.
- `scripts/simple_tools/tests/test_wake_router.py`:  `GrokZulipNameOwnSeat`, the router pick with a GROK platform (tagged chat picked, sender and a newer chat never, no fallback when the tagged chat is gone, peers' tags, GROK-WEB).
- `docs/protocols/simple-tools-listener.md`, `docs/protocols/zulip-wake-routing.md`.

## Decisions & Trade-offs

- **A table, not a pattern.**  A rule such as "the mention name plus a parenthesised qualifier" would read `Grok  (Web/iOS)`, another seat, as GROK.  The realm's names were read on Dec 9 (two plain ASCII spaces in `Grok  (Build)`, user 1212597);  every other routed bot's full name is its mention name.
- **Wider than sibling tags.**  The change affects every lettered tag of a Grok chat, not only own-seat ones:  a peer's `@**Grok  (Build)** CD` now picks CD by its letter.  That is the intended reading;  before, the letter was silently lost.
- **`MENTION`, `MENTION_NAMES` unchanged.**  The plain forms (`Grok CD`, `@Grok CD`, `GROK CD`) depend on them.
- **Header seat-tag form for own posts.**  An own post that tags its sibling only in the header (`→ GROK CD`) still wakes nobody:  the listener also requires a real lettered mention (AFC-949).

## Verification State

```
cd scripts && TMPDIR=<a folder without a default ACL> python3 -m unittest discover -s simple_tools/tests -t .
```

Result:  the modules this change touches (test_wake_router, test_router, test_own_cross_chat_wake, test_wakes, test_config_fail_soft) all pass;  the whole local run on this server had 252 failures and errors, all in unrelated modules and from this host's setup (AF_UNIX socket paths too long under the session's temporary folder, bearer files and custody, file modes under a default ACL), so CI is the authoritative full run.

## Next Steps & Blockers

- **Not live on merge.**  `simple-chat daemon reload` re-reads only the toml:  the listener needs its image rebuilt from main, and the wake router needs a release from main (Echo owns the router deploy).  Either order is safe:  a new listener with an old router marks a full-name sibling tag, and the old router then reads no letter and waits (`own-seat-letter-not-live`), so it fails closed.
- Per-platform delivery tests are a separate tests-only PR under AFC-972;  the OpenCode sibling-only routing proposal is posted in the AFC-949 Zulip topic, with no config change.
