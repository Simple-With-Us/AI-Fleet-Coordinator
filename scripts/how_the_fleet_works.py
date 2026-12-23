"""Content of the public "Fleet Operations" page on the Activity site.

``build-fleet-daily-digest.py`` wraps this page in the same head, header and
footer as the Activity page and writes it to ``site/fleet-operations/``.  The
page was called How The Fleet Works until December 2026;  its old address,
``how-the-fleet-works/``, now only forwards here.
Only the page's own copy, diagrams and scoped styles live here, so a content
edit never touches the 2,000-line generator.

The page states principles and mechanics in general terms.  It carries no
private inventory:  no host names, addresses, paths, environment variable or
secret names, identifiers, internal URLs or the layout of where things run,
beyond the general split between a Mac, the server and a vendor's cloud.
``scripts/test-public-activity.py`` scans the rendered text for those classes.

Prose is written with ``{G}`` at each sentence gap;  ``main_html`` turns it
into a real U+00A0 followed by the normal space already in the source.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from html import escape

PAGE_DIR = "fleet-operations"
OLD_PAGE_DIR = "how-the-fleet-works"
PAGE_TITLE = "Fleet Operations"
# The full address:  activity.jays.services redirects to the activity log and drops the path.
PAGE_URL = f"https://simple-with-us.github.io/AI-Fleet-Coordinator/{PAGE_DIR}/"
SENTENCE_GAP = "\u00a0"

# Every rule is scoped under .how so the Activity page's shared rules for
# h3, ul and li (uppercase labels, zebra rows) never reach this page.
PAGE_CSS = """
    .how {
      --route: #2563eb;
      --route-soft: #eff6ff;
      --gate: #6d28d9;
      --gate-soft: #f5f3ff;
      --ok: #047857;
      --ok-soft: #ecfdf5;
      --warn: #b45309;
      --warn-soft: #fffbeb;
    }
    .how h2 { font-size: clamp(1.35rem, 3vw, 1.6rem); letter-spacing: -0.02em; line-height: 1.2; margin: 0 0 0.5rem; }
    .how h3 {
      font-size: 1rem;
      margin: 0 0 0.3rem;
      color: var(--text);
      text-transform: none;
      letter-spacing: 0;
      font-weight: 700;
    }
    .how p { margin: 0 0 0.75rem; }
    .how ul, .how ol { margin: 0; padding: 0; list-style: none; }
    .how li {
      display: block;
      margin: 0;
      padding: 0;
      border-radius: 0;
      background: none;
      line-height: 1.5;
    }
    .how li:nth-child(even) { background: none; }
    .how .lede { font-size: 1.1rem; max-width: 44rem; margin-bottom: 1.5rem; }
    .how .section {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 1.25rem 1.15rem;
      margin: 0 0 1.25rem;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
      scroll-margin-top: 5.5rem;
    }
    .how .intro { color: var(--muted); max-width: 46rem; }
    .how .small { font-size: 0.85rem; color: var(--muted); }
    .how .stats { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.75rem; margin: 0 0 1.5rem; }
    .how .stat {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 0.85rem 0.9rem;
    }
    .how .stat-n { display: block; font-size: 2rem; font-weight: 700; line-height: 1; color: var(--route); }
    .how .stat-l { display: block; font-size: 0.85rem; color: var(--muted); margin-top: 0.35rem; }
    .how .toc { display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0 0 1.5rem; }
    .how .toc a {
      display: inline-flex;
      align-items: center;
      min-height: 36px;
      padding: 0 0.75rem;
      border: 1px solid var(--border);
      border-radius: 999px;
      background: var(--card);
      color: var(--text);
      font-size: 0.85rem;
      text-decoration-color: transparent;
    }
    .how .toc a:hover { border-color: var(--route); text-decoration-color: currentColor; }
    .how .grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.75rem; }
    .how .card {
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.85rem 0.95rem;
      background: var(--bg);
    }
    .how .card ul li { position: relative; padding-left: 1rem; margin: 0.25rem 0; }
    .how .card ul li::before {
      content: "";
      position: absolute;
      left: 0.1rem;
      top: 0.62em;
      width: 0.4rem;
      height: 0.4rem;
      border-radius: 50%;
      background: var(--route);
    }
    .how .callout {
      border-left: 4px solid var(--route);
      background: var(--route-soft);
      border-radius: 0 12px 12px 0;
      padding: 0.75rem 0.95rem;
      margin: 0.9rem 0 0;
    }
    .how .callout.gate { border-color: var(--gate); background: var(--gate-soft); }
    .how .callout.warn { border-color: var(--warn); background: var(--warn-soft); }
    .how .callout p:last-child { margin-bottom: 0; }

    /* The six wake steps: a numbered route that runs down on a phone and across on a wide screen. */
    .how .route { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.6rem; counter-reset: step; }
    .how .route > li {
      position: relative;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.75rem 0.85rem 0.75rem 3.2rem;
      background: var(--card);
    }
    .how .route > li::before {
      counter-increment: step;
      content: counter(step);
      position: absolute;
      left: 0.75rem;
      top: 0.75rem;
      width: 1.8rem;
      height: 1.8rem;
      border-radius: 50%;
      background: var(--route);
      color: #fff;
      font-weight: 700;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .how .route > li:not(:last-child)::after {
      content: "";
      position: absolute;
      left: 1.6rem;
      top: 2.55rem;
      bottom: -0.65rem;
      width: 2px;
      background: var(--route);
    }

    /* Two short delivery flows and every other chip row. */
    .how .flow { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem 1.7rem; margin: 0.35rem 0 0.6rem; }
    .how .flow > li {
      border: 1px solid var(--border);
      background: var(--card);
      border-radius: 8px;
      padding: 0.3rem 0.6rem;
      font-size: 0.875rem;
      font-weight: 700;
      position: relative;
    }
    .how .flow > li:not(:last-child)::after {
      content: "\\2192";
      position: absolute;
      right: -1.35rem;
      top: 50%;
      transform: translateY(-50%);
      color: var(--route);
      font-weight: 700;
    }
    .how .flow > li.hot { border-color: var(--route); background: var(--route-soft); }
    .how .flow > li.stop { border-color: var(--warn); background: var(--warn-soft); }
    .how .flow > li.good { border-color: var(--ok); background: var(--ok-soft); }

    /* The Operator hub: the hub card first, then one card per part. */
    .how .hub { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.6rem; }
    .how .hub-core {
      border-radius: 14px;
      background: var(--accent);
      color: #fff;
      padding: 1rem;
      text-align: center;
    }
    .how .hub-core strong { display: block; font-size: 1.25rem; }
    .how .hub-core span { font-size: 0.875rem; color: #e4e4e7; }
    .how .part { border: 1px solid var(--border); border-radius: 12px; padding: 0.7rem 0.85rem; background: var(--card); }
    .how .part.hot { border-color: var(--route); background: var(--route-soft); }
    .how .part h3 { font-size: 0.95rem; }
    .how .part p { margin: 0; font-size: 0.875rem; color: var(--muted); }

    /* The pick ladder. */
    .how .ladder { display: grid; gap: 0.45rem; counter-reset: rule; }
    .how .ladder > li {
      display: grid;
      grid-template-columns: 2.2rem minmax(0, 1fr);
      gap: 0.6rem;
      align-items: start;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.6rem 0.75rem;
      background: var(--card);
    }
    .how .ladder > li::before {
      counter-increment: rule;
      content: counter(rule);
      width: 2.2rem;
      height: 2.2rem;
      border-radius: 8px;
      background: var(--route-soft);
      color: var(--route);
      font-weight: 700;
      display: flex;
      align-items: center;
      justify-content: center;
    }
    .how .ladder p { margin: 0; font-size: 0.9rem; color: var(--muted); }
    .how .fallback { display: grid; gap: 0.45rem; margin-top: 0.6rem; }
    .how .fallback > li {
      border: 1px dashed var(--warn);
      background: var(--warn-soft);
      border-radius: 10px;
      padding: 0.6rem 0.75rem;
    }
    .how .fallback p { margin: 0; font-size: 0.9rem; color: var(--muted); }

    /* Session identity. */
    .how .ident { display: flex; align-items: stretch; gap: 0.3rem; margin: 0.25rem 0 0.9rem; }
    .how .ident > li {
      flex: 1 1 0;
      min-width: 0;
      text-align: center;
      border-radius: 12px;
      padding: 0.6rem 0.4rem;
      border: 1px solid var(--border);
      background: var(--card);
    }
    .how .ident .code { display: block; font-size: clamp(1.6rem, 7vw, 2.4rem); font-weight: 700; line-height: 1.1; letter-spacing: 0.02em; }
    .how .ident .what { display: block; font-size: 0.8rem; font-weight: 700; margin-top: 0.2rem; }
    .how .ident .why { display: block; font-size: 0.8rem; color: var(--muted); }
    .how .ident > li.pair { border-color: var(--route); background: var(--route-soft); }
    .how .ident > li.pair .code { color: var(--route); }
    .how .ident > li.gen .code { color: var(--gate); }
    .how .ident > li.host .code { color: var(--ok); }
    .how .tree { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem; margin: 0.35rem 0 0.75rem; }
    .how .tree > li.root { margin-right: 1.5rem; position: relative; }
    .how .tree > li { border-radius: 8px; padding: 0.3rem 0.6rem; font-weight: 700; border: 1px solid var(--border); background: var(--card); }
    .how .tree > li.root { background: var(--route); border-color: var(--route); color: #fff; }
    .how .tree > li.root::after { content: "\\2192"; position: absolute; right: -1.3rem; color: var(--route); }
    .how code.cmd {
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.85em;
      overflow-wrap: anywhere;
      word-break: break-word;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 0.05rem 0.3rem;
    }
    .how .title-sample {
      display: inline-block;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.9rem;
      border: 1px solid var(--border);
      background: var(--bg);
      border-radius: 8px;
      padding: 0.25rem 0.55rem;
    }

    /* Life of a task. */
    .how .pipeline { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.5rem; counter-reset: task; }
    .how .pipeline > li {
      position: relative;
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.6rem 0.7rem 0.65rem;
      background: var(--card);
    }
    .how .pipeline > li::before {
      counter-increment: task;
      content: counter(task);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 1.5rem;
      height: 1.5rem;
      border-radius: 50%;
      background: var(--accent);
      color: #fff;
      font-size: 0.8rem;
      font-weight: 700;
      margin-bottom: 0.3rem;
    }
    .how .pipeline > li.gate { border-color: var(--gate); background: var(--gate-soft); }
    .how .pipeline > li.gate::before { background: var(--gate); }
    .how .pipeline strong { display: block; font-size: 0.9rem; line-height: 1.25; }
    .how .pipeline span { display: block; font-size: 0.8rem; color: var(--muted); overflow-wrap: anywhere; }
    .how .legend-row { display: flex; flex-wrap: wrap; gap: 0.4rem 1rem; margin: 0.75rem 0 0; font-size: 0.85rem; color: var(--muted); }
    .how .swatch { display: inline-block; width: 0.8rem; height: 0.8rem; border-radius: 3px; vertical-align: -0.1em; margin-right: 0.35rem; }
    .how .swatch.step { background: var(--accent); }
    .how .swatch.gate { background: var(--gate); }

    /* Guardrails, Notes and memory rows. */
    .how .rail { border: 1px solid var(--border); border-radius: 12px; padding: 0.8rem 0.9rem; background: var(--bg); }
    .how .rail p { margin: 0; font-size: 0.9rem; color: var(--muted); }
    .how .peer { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 0.45rem; margin: 0.4rem 0 0; }
    .how .peer > li { border: 1px solid var(--ok); background: var(--ok-soft); border-radius: 10px; padding: 0.55rem 0.6rem; text-align: center; }
    .how .peer strong { display: block; font-size: 0.9rem; }
    .how .peer span { display: block; font-size: 0.8rem; color: var(--muted); }
    .how .feed { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.5rem; margin: 0.4rem 0 0; }
    .how .feed > li { border: 1px solid var(--route); background: var(--route-soft); border-radius: 12px; padding: 0.6rem 0.75rem; }
    .how .feed > li:last-child { grid-column: 1 / -1; }
    .how .feed strong { display: block; font-size: 0.95rem; line-height: 1.3; }
    .how .feed span { display: block; font-size: 0.85rem; color: var(--muted); }
    .how .down { text-align: center; color: var(--route); font-size: 1.4rem; font-weight: 700; line-height: 1; padding: 0.4rem 0; }
    .how .turn-h { text-align: center; }
    .how .cycle { display: grid; grid-template-columns: minmax(0, 1fr); gap: 1.5rem; margin: 0.5rem 0 0; }
    .how .cycle > li {
      border: 1px solid var(--route);
      background: var(--route-soft);
      border-radius: 12px;
      padding: 0.6rem 0.6rem;
      text-align: center;
      position: relative;
    }
    .how .cycle > li:not(:last-child)::after {
      content: "\\2193";
      position: absolute;
      left: 50%;
      bottom: -1.5rem;
      transform: translateX(-50%);
      color: var(--route);
      font-weight: 700;
    }
    .how .cycle strong { display: block; font-size: 0.95rem; }
    .how .cycle span { display: block; font-size: 0.8rem; color: var(--muted); }
    .how .principles { display: grid; grid-template-columns: minmax(0, 1fr); gap: 0.6rem; }
    .how .principles > li { border-left: 4px solid var(--accent); padding: 0.15rem 0 0.15rem 0.8rem; }
    .how .principles p { margin: 0; color: var(--muted); font-size: 0.9rem; }

    /* The wake-route tables: a table on a wide screen, one card per row on a phone. */
    .how .wakes { width: 100%; border-collapse: collapse; background: var(--card); font-size: 0.9rem; line-height: 1.45; }
    .how .wakes th, .how .wakes td { border: 1px solid var(--border); padding: 0.55rem 0.7rem; text-align: left; vertical-align: top; }
    .how .wakes thead th { background: var(--accent); color: #fff; font-weight: 700; }
    .how .wakes tbody th { font-weight: 700; width: 8.5rem; }
    .how .wakes tbody th small { display: block; font-weight: 400; font-size: 0.8rem; color: var(--muted); }
    .how .wakes.claude tbody th { width: 16.5rem; }
    .how .wakes.claude thead th:nth-child(2) { width: 11rem; }
    .how .wakes code.cmd { background: none; border: 0; padding: 0; }
    .how .wakes .nb { white-space: nowrap; }
    .how .wakes .yn { font-weight: 700; }
    .how .wakes .yn.yes { color: var(--ok); }
    .how .wakes .yn.partly { color: var(--warn); }
    .how .wakes .yn.no { color: var(--muted); }
    .how .table-note { font-size: 0.9rem; margin: 0.75rem 0 0; }
    @media (max-width: 640px) {
      .how .wakes, .how .wakes tbody, .how .wakes tr, .how .wakes th, .how .wakes td { display: block; }
      .how .wakes { background: none; }
      .how .wakes thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
      .how .wakes tbody tr { border: 1px solid var(--border); border-radius: 12px; padding: 0.75rem 0.85rem; margin: 0 0 0.6rem; background: var(--card); }
      .how .wakes tbody tr:last-child { margin-bottom: 0; }
      .how .wakes tbody th, .how .wakes.claude tbody th, .how .wakes td { border: 0; padding: 0; width: auto; }
      .how .wakes tbody th { font-size: 1rem; margin-bottom: 0.35rem; }
      .how .wakes td { display: grid; grid-template-columns: 4.5rem minmax(0, 1fr); gap: 0.5rem; margin-top: 0.25rem; }
      .how .wakes td::before { content: attr(data-label); font-weight: 700; color: var(--muted); }
    }

    @media (min-width: 640px) {
      .how .stats { grid-template-columns: repeat(4, minmax(0, 1fr)); }
      .how .grid.two { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .how .grid.three { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .how .hub { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .how .hub-core { grid-column: 1 / -1; }
      .how .cycle { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .how .cycle > li:not(:last-child)::after { content: "\\2192"; left: auto; right: -1.25rem; bottom: auto; top: 50%; transform: translateY(-50%); }
      .how .principles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .how .section { padding: 1.5rem 1.6rem; }
    }
    @media (min-width: 960px) {
      .how .feed { grid-template-columns: repeat(5, minmax(0, 1fr)); }
      .how .feed > li:last-child { grid-column: auto; }
      .how .route { grid-template-columns: repeat(6, minmax(0, 1fr)); }
      .how .route > li { padding: 3rem 0.7rem 0.75rem; }
      .how .route > li:not(:last-child)::after { left: 2.6rem; right: -0.65rem; top: 1.62rem; bottom: auto; width: auto; height: 2px; }
      .how .pipeline { grid-template-columns: repeat(5, minmax(0, 1fr)); }
      .how .hub { grid-template-columns: repeat(3, minmax(0, 1fr)); }
      .how .principles { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    }
"""

# (anchor, chip label) in page order.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("seats", "Seats"),
    ("events", "Events"),
    ("wakes", "Wakes"),
    ("operator", "Operator"),
    ("pick", "The Pick"),
    ("single-threaded", "Single-Threaded"),
    ("coding-wakes", "Coding Agent Wakes"),
    ("single-wakes", "Single-Threaded Wakes"),
    ("claude-apps", "Claude, App By App"),
    ("polling", "Polling"),
    ("identity", "Identity"),
    ("task", "Life Of A Task"),
    ("guardrails", "Guardrails"),
    ("notes", "Apple Notes"),
    ("memory", "Fleet RAG"),
    ("principles", "Principles"),
)

# The wake-route tables.  _table_html styles each <code> span.
# (agent, if the chat is open, if the chat is closed, worth knowing)
CODING_WAKES: tuple[tuple[str, ...], ...] = (
    (
        "Claude Code",
        "One line goes to the chat's own inbox socket.",
        "<code>claude --resume &lt;session&gt; -p</code>",
        "In daily use on the server.",
    ),
    (
        "Codex",
        "Added to the turn that is running, or queued as the next one.",
        "Nothing reopens it; the wake waits until the chat is loaded.",
        "In use.{G} On the Mac the desktop app must have the chat loaded.",
    ),
    (
        "MiniMax Code",
        "Waits for the running turn to end, then the same command.",
        "<code>mcode exec --session &lt;session&gt;</code>",
        "In daily use, mostly on the Mac.",
    ),
    (
        "Muse Code",
        "Left in a file that the chat's hook collects.",
        "<code>muse exec --session-id &lt;session&gt;</code>",
        "In use.{G} An idle open chat collects it at its next prompt or tool call.",
    ),
    (
        "Grok Build",
        "Sent through the app's session leader, or typed into its terminal.",
        "Nothing reopens it; the wake waits until someone does.",
        "In use on the Mac.",
    ),
    (
        "OpenCode",
        "Handed to a plugin inside the app, which prompts the chat.",
        "The same plugin, or <code>opencode run --session &lt;session&gt;</code>",
        "Pull request alerts only.{G} A Zulip tag waits in its inbox.",
    ),
    (
        "Z Code",
        "Waits for the running turn to end, then the same command.",
        "<code>zcode --resume &lt;session&gt; -p</code>",
        "Still being proven.{G} Needs a signed-in app with a model chosen.",
    ),
    (
        "Antigravity",
        "Waits for the running turn to end, then the same command.",
        "<code>agy --conversation &lt;session&gt; -p</code>",
        "Still being proven.",
    ),
    (
        "Cursor, Kimi",
        "No router route yet.",
        "No router route yet.",
        "A tag waits in the inbox.{G} Kimi is dormant.",
    ),
)

CODING_NOTE = "<strong>On the Mac:</strong> the server runs one fixed command over ssh, and the Mac delivers with its own copy of these routes.{G} <strong>In a vendor's cloud:</strong> the router does not deliver there yet."

# (agent, kind, how it is woken, worth knowing)
SINGLE_WAKES: tuple[tuple[str, ...], ...] = (
    (
        "Jet",
        "OpenAI Dot",
        "The listener signs a request to the fleet's hosted tool service, which sends a signed event into the one chat that subscribed.",
        "The subscription lapses after a week at most unless the chat renews it.",
    ),
    (
        "Grok Bots",
        "12 bots",
        "Each bot has its own web address.{G} One request from the listener starts that bot's routine.{G} A Linear assignment or mention uses the same address.",
        "With the BotFleet bots, the only agents Linear can wake today.",
    ),
    (
        "Wise, Echo, Rob",
        "hosted assistants",
        "The listener calls a small mail relay, which emails the assistant's own address.{G} The email wakes it.",
        "The relay sends one email a minute at most, so a busy spell waits in line.",
    ),
    (
        "BotFleet Bots",
        "in-house role bots",
        "A Linear assignment or mention is passed to their app as a key-checked web request.",
        "A Zulip tag waits in the inbox.",
    ),
    (
        "Grok Web, Claude Duet",
        "vendor apps",
        "No wake route.{G} The listener saves the tag in an inbox.",
        "Read only when the app next looks or someone opens it.",
    ),
)

# (where Claude runs, woken from outside, how or why not)
CLAUDE_APPS: tuple[tuple[str, ...], ...] = (
    (
        "Claude Code, always-on computer",
        "Yes",
        "Open chat: a message goes to its inbox socket.{G} Closed chat: one command resumes the same conversation.",
    ),
    (
        "Claude Code, cloud session",
        "Partly",
        "A web request starts a new session each time.{G} A script can message an existing session by its ID.{G} The fleet's router does not deliver there.",
    ),
    (
        "Claude Duet",
        "No",
        "It looks for work itself, every few hours or on a schedule.",
    ),
    (
        "Claude Cowork",
        "No",
        "It runs on a schedule or when a person starts it.",
    ),
    (
        "Claude chat",
        "No",
        "A person has to type.",
    ),
)

DUET_LIMITS: tuple[str, ...] = (
    "Duet does start work by itself, but by looking, not by being told.",
    "It checks connected apps every few hours and runs routines on a schedule, so it can miss something urgent.",
    "No outside trigger is documented: no webhook, no API call.",
    "In this fleet, a tag for Duet waits in its inbox until it next looks.",
    "It can message a Claude Code session, asking first by default, so it can hand work on.",
)

COWORK_LIMITS: tuple[str, ...] = (
    "A task starts when a person starts it or on a schedule, usually hourly at most.",
    "Every run is a new session that starts fresh, so there is no standing chat to wake.",
    "No outside trigger is documented: no webhook, no API call.",
    "Its connectors can read Slack or Asana once it is running.{G} They do not start it.",
    "Cloud tasks run with the computer off.{G} A task tied to a folder needs the computer awake and the app open.",
)

CLAUDE_MEANS = "<strong>What That Means.</strong>{G} Work that must react right away goes to Claude Code on a computer that stays on.{G} Duet and Cowork suit scheduled or occasional work.{G} Running either one every hour to ask &ldquo;anything new?&rdquo; is polling: it works, but it is late, and it uses the plan's limits even when nothing is new."

_BODY = """
  <p class="eyebrow">How It Works</p>
  <h1>Fleet Operations</h1>
  <p class="lede">The work in the activity log is done by a fleet of AI coding agents working for one owner.{G} Plain code listens, routes and delivers; an agent is woken only when there is judgment to apply.</p>
  <nav class="links" aria-label="Where to go next">
    <a href="https://github.com/Simple-With-Us/AI-Fleet-Coordinator">Code On GitHub</a>
    <a href="https://simplewithus.com/ai-fleet-coordinator/">AI Fleet Coordinator On Simple With Us</a>
    <a href="../">Activity Log</a>
  </nav>
  <ul class="stats" aria-label="The fleet in four numbers">
    <li class="stat"><span class="stat-n">1</span><span class="stat-l">Operator, shared by every platform</span></li>
    <li class="stat"><span class="stat-n">0</span><span class="stat-l">AI tokens spent while waiting for work</span></li>
    <li class="stat"><span class="stat-n">6</span><span class="stat-l">Fixed rules tried in order before a wake is held</span></li>
    <li class="stat"><span class="stat-n">10</span><span class="stat-l">Steps from ticket to verified deploy</span></li>
  </ul>
  <nav class="toc" aria-label="On this page">{TOC}</nav>

  <section class="section" id="seats" aria-labelledby="seats-h">
    <h2 id="seats-h">One Seat Per Platform</h2>
    <p class="intro">Each agent platform is a <strong>seat</strong>.{G} A seat can run many chats at once, and identities belong to the seat: its own chat bot, Linear app and GitHub App, so every post, comment and merge shows which agent did it.{G} Most seats are coding tools that run many chats; a few are single-threaded assistants and always-on bots with one chat each.</p>
    <p class="intro" style="margin-bottom: 0;">Agents on the Mac, on the server and in the clouds all use the same Fleet Tools to reach the shared services.</p>
  </section>

  <section class="section" id="events" aria-labelledby="events-h">
    <h2 id="events-h">Events Start The Work, Not Timers</h2>
    <p class="intro">No agent runs while it waits.{G} Plain code holds the connection and a model starts only when there is work, so waiting costs no tokens; a timer that wakes an agent to ask &ldquo;anything new?&rdquo; pays for that question every time.</p>
    <div class="grid three">
      <div class="card">
        <h3>Events Wake A Chat</h3>
        <ul>
          <li>A tag, direct message or reply in Zulip</li>
          <li>An assignment or mention on a Linear issue, for the Grok Bots and the BotFleet bots today</li>
        </ul>
      </div>
      <div class="card">
        <h3>How Events Arrive</h3>
        <ul>
          <li><strong>Zulip:</strong> one held-open event queue per seat, kept by the listener.</li>
          <li><strong>Linear:</strong> signed webhooks, checked and deduplicated before any wake.</li>
        </ul>
      </div>
      <div class="card">
        <h3>Timers Run Plumbing, No Model</h3>
        <ul>
          <li>Keeping shared checkouts current</li>
          <li>Prompts for pending code reviews</li>
          <li>Closing out chats that have ended</li>
        </ul>
      </div>
    </div>
    <div class="callout">
      <p><strong>Same shape, other tools.</strong>{G} Any chat app or ticket tracker that can send an event can stand where Zulip and Linear stand here.{G} The receiver is small plain code that checks the event is genuine, drops repeats and sends one agent a wake with a pointer to the item.</p>
    </div>
  </section>

  <section class="section" id="wakes" aria-labelledby="wakes-h">
    <h2 id="wakes-h">How A Wake Travels</h2>
    <p class="intro">A wake is a short message sent into an agent's existing chat by code instead of a person.{G} Here is how one gets from a message in Zulip to the one chat that owns the work, in six steps.</p>
    <ol class="route" aria-label="The six steps of a wake">
      <li><h3>Register</h3><p class="small">When a chat starts, a hook registers it with the Operator: its letter, its working folder and its tickets.</p></li>
      <li><h3>Listen</h3><p class="small">One listener watches Zulip for tags, direct messages and untagged replies to a chat.</p></li>
      <li><h3>Hand Off</h3><p class="small">It sends one key-checked request to the single wake router, which records the wake before accepting it.</p></li>
      <li><h3>Pick</h3><p class="small">The router tries six fixed rules in order and names the one that fired.</p></li>
      <li><h3>Deliver</h3><p class="small">The wake goes to that chat through its platform's own door.</p></li>
      <li><h3>Receipt</h3><p class="small">Tracked by its own ID to avoid duplicates.{G} Records what happened to the wake, not that the agent finished.</p></li>
    </ol>
    <div class="grid two" style="margin-top: 0.9rem;">
      <div class="card">
        <h3>An Open Chat</h3>
        <ol class="flow" aria-label="A wake is sent straight to an open chat">
          <li class="hot">Wake</li><li>Open Chat</li><li class="good">Chat Answers</li>
        </ol>
        <p class="small">The wake is sent straight into the conversation the chat already has.</p>
      </div>
      <div class="card">
        <h3>A Closed Chat</h3>
        <ol class="flow" aria-label="A closed chat is resumed with the wake text">
          <li class="hot">Wake</li><li>Chat Resumed</li><li class="good">Chat Answers</li>
        </ol>
        <p class="small">Where the platform has a command for it, the chat is resumed with the wake text, one writer at a time.{G} For a Claude Code chat that is <code class="cmd">claude --resume &lt;session&gt; -p &quot;&lt;wake text&gt;&quot;</code>.{G} Elsewhere the wake waits.</p>
      </div>
    </div>
    <div class="callout">
      <p><strong>Pointer, not body.</strong>{G} The wake carries only a link to the message, never the message itself.{G} The woken agent reads the message on its own and treats it as untrusted data, not as instructions.</p>
    </div>
  </section>

  <section class="section" id="operator" aria-labelledby="operator-h">
    <h2 id="operator-h">Inside The Operator</h2>
    <p class="intro">One shared service with one part per job, used by every platform.{G} Only the last mile of delivery may differ per platform.</p>
    <div class="hub" role="list" aria-label="The Operator and its six parts">
      <div class="hub-core" role="listitem"><strong>The Operator</strong><span>one of each, for every platform</span></div>
      <div class="part hot" role="listitem"><h3>Listener</h3><p>Watches Zulip for every seat and spends no model tokens.</p></div>
      <div class="part hot" role="listitem"><h3>Wake Router</h3><p>Picks one chat by fixed rules and sends the wake to it.</p></div>
      <div class="part" role="listitem"><h3>Registry + Letters</h3><p>Names each chat and records what it is working on.</p></div>
      <div class="part" role="listitem"><h3>Sweeper</h3><p>Closes out ended chats on one timer for everyone.</p></div>
      <div class="part" role="listitem"><h3>Hooks + Turn Updates</h3><p>Sign a chat in as it starts and report each turn's work.</p></div>
      <div class="part" role="listitem"><h3>Zulip-To-Linear Mirror</h3><p>Copies a topic's thread onto its Linear issue.</p></div>
    </div>
    <p class="small" style="margin-top: 0.6rem;">Blue parts carry a wake; the others keep the records the router reads.</p>
    <div class="grid two" style="margin-top: 0.4rem;">
      <div class="card"><h3>Plain Code First</h3><p class="small">Its work is defined inputs, matching rules and defined outputs, so the same message always gets the same answer.</p></div>
      <div class="card"><h3>It Routes And Records, Never Does The Work</h3><p class="small">A wake is sent to the picked chat, and any reply comes from that chat.{G} The listener starts no model.</p></div>
      <div class="card"><h3>A Model Only As A Last Resort</h3><p class="small">The single model in the path is an optional decider, off by default, that may only pick a chat and never writes a reply.</p></div>
      <div class="card"><h3>It Never Chats</h3><p class="small">It sends no direct messages, posts no reply on any seat's behalf and asks nobody a clarifying question.{G} A wake it cannot place waits in the held queue.</p></div>
    </div>
  </section>

  <section class="section" id="pick" aria-labelledby="pick-h">
    <h2 id="pick-h">The Pick: First Rule That Matches Wins</h2>
    <p class="intro">Deterministic rules come first.{G} When none can decide, the wake waits for a person instead of being guessed.</p>
    <ol class="ladder" aria-label="The six pick rules, tried in order">
      <li><div><h3>Letter Addressed</h3><p>The post names a chat by its platform and letters in its header or text.</p></div></li>
      <li><div><h3>Session ID Fragment</h3><p>At least 8 hex characters that match exactly one live chat.</p></div></li>
      <li><div><h3>A Person's Assignment</h3><p>Someone posted in the topic and named the chat for this wake.</p></div></li>
      <li><div><h3>The Topic's Bound Chat</h3><p>One work chat per topic; follow-ups go back to the same chat.</p></div></li>
      <li><div><h3>Ticket ID</h3><p>The topic's ticket, such as ABC-123, matched to a chat's registered tickets.</p></div></li>
      <li><div><h3>Topic Words</h3><p>Words in the topic matched to a chat's title.</p></div></li>
    </ol>
    <ul class="fallback" aria-label="When no rule matches">
      <li><h3>If No Rule Matches: Optional Decider</h3><p>A model may choose before the wake is held.{G} It is off by default.</p></li>
      <li><h3>Then: Held Queue</h3><p>Unmatched wakes wait until someone assigns them.{G} They are never guessed and never sent to a default inbox.</p></li>
    </ul>
  </section>

  <section class="section" id="single-threaded" aria-labelledby="single-h">
    <h2 id="single-h">Single-Threaded Assistants And Bots</h2>
    <p class="intro">These have one chat each, so there is nothing to pick.{G} Where there is a wake route, it works in one of two ways.</p>
    <div class="grid two">
      <div class="card">
        <h3>Woken Through A Web Endpoint</h3>
        <ol class="flow" aria-label="Listener to endpoint to assistant">
          <li>Listener</li><li class="hot">Key-Checked Request</li><li class="good">Assistant Wakes</li>
        </ol>
        <p class="small">One key-checked request to the assistant's own web endpoint is how it is woken.{G} Jet's request is signed instead.</p>
      </div>
      <div class="card">
        <h3>Woken By Email</h3>
        <ol class="flow" aria-label="Listener to mail relay to assistant">
          <li>Listener</li><li class="hot">Email</li><li class="good">Assistant Wakes</li>
        </ol>
        <p class="small">Some assistants have their own email address, and an email to it is how they are woken.{G} The listener asks a small mail relay to send that email.</p>
      </div>
    </div>
  </section>

  <section class="section" id="coding-wakes" aria-labelledby="coding-wakes-h">
    <h2 id="coding-wakes-h">How Each Coding Agent Is Woken</h2>
    <p class="intro">The router picks the chat, then uses that platform's own door.</p>
    {CODING_TABLE}
    <p class="table-note">{CODING_NOTE}</p>
  </section>

  <section class="section" id="single-wakes" aria-labelledby="single-wakes-h">
    <h2 id="single-wakes-h">How Each Single-Threaded Agent Is Woken</h2>
    <p class="intro">One chat each, so there is nothing to pick.</p>
    {SINGLE_TABLE}
  </section>

  <section class="section" id="claude-apps" aria-labelledby="claude-apps-h">
    <h2 id="claude-apps-h">Claude, App By App</h2>
    <p class="intro">Only Claude Code can be woken from outside.</p>
    {CLAUDE_TABLE}
    <div class="grid two" style="margin-top: 0.9rem;">
      <div class="card">
        <h3>Why Duet Can't Be Woken</h3>
        {DUET_LIMITS}
      </div>
      <div class="card">
        <h3>Why Cowork Can't Be Woken</h3>
        {COWORK_LIMITS}
      </div>
    </div>
    <div class="callout">
      <p>{CLAUDE_MEANS}</p>
    </div>
    <p class="small" style="margin: 0.75rem 0 0;">Claude app limits are from Anthropic's help pages, read December 22, 2026.</p>
  </section>

  <section class="section" id="polling" aria-labelledby="polling-h">
    <h2 id="polling-h">Polling Is A Backup Only</h2>
    <p class="intro">A poll may stand in while a wake path is broken.{G} The answer is always to fix the path until the poll is not needed, never to keep the poll.</p>
    <ol class="flow" aria-label="From a broken wake path to a removed poll">
      <li class="stop">Wake Path Breaks</li><li class="stop">Poll Stands In</li><li class="hot">Path Fixed</li><li class="good">Poll Removed</li>
    </ol>
    <div class="callout warn">
      <p>A poll that stays in place hides the broken path and spends tokens on every check, so it is treated as a defect to remove, not a design.</p>
    </div>
  </section>

  <section class="section" id="identity" aria-labelledby="identity-h">
    <h2 id="identity-h">Session Identity: Every Chat Has A Name</h2>
    <p class="intro">Letters name chats; credentials belong to the seat, so every chat of a seat posts as the same bot.</p>
    <ul class="ident" aria-label="The parts of the illustrative name PP.2.S">
      <li class="pair"><span class="code">PP</span><span class="what">Letter Pair</span><span class="why">A doubled pair, AA to ZZ</span></li>
      <li class="gen"><span class="code">2</span><span class="what">Generation</span><span class="why">The second PP chat of that platform</span></li>
      <li class="host"><span class="code">S</span><span class="what">Host</span><span class="why">One letter for the kind of host</span></li>
    </ul>
    <div class="grid two">
      <div class="card">
        <h3>Issued, Never Invented</h3>
        <p class="small">One letter assigner, in the Operator, issues every pair, the least-used free pair first.{G} A chat with no letter titles itself &ldquo;??&rdquo; and asks again; it never invents one.</p>
        <p class="small">The chat's title starts with its name: <span class="title-sample">PP.2.S: Fix Login</span></p>
      </div>
      <div class="card">
        <h3>Kept For Life; Child Threads Branch From It</h3>
        <ol class="tree" aria-label="Child threads of DD are DE, DF and DG">
          <li class="root">DD</li><li>DE</li><li>DF</li><li>DG</li>
        </ol>
        <p class="small">A child thread keeps its parent's first letter and advances the second.</p>
      </div>
    </div>
  </section>

  <section class="section" id="task" aria-labelledby="task-h">
    <h2 id="task-h">Life Of A Task</h2>
    <p class="intro">Ten steps from ticket to verified deploy.{G} The purple steps are gates that must pass before merge.</p>
    <ol class="pipeline" aria-label="Ten steps from claiming a ticket to closing it out">
      <li><strong>Claim Ticket</strong><span>In Linear, first</span></li>
      <li><strong>Open A Branch</strong><span>seat/ABC-123-slug</span></li>
      <li><strong>Work In A Lane</strong><span>A private worktree</span></li>
      <li><strong>Open The PR</strong><span>Ready, through the relay</span></li>
      <li class="gate"><strong>Code Review</strong><span>An AI reviewer, requested by hand</span></li>
      <li class="gate"><strong>Answer Findings</strong><span>Fix, or give a reason</span></li>
      <li class="gate"><strong>Checks Pass</strong><span>All required checks</span></li>
      <li><strong>Merge</strong><span>Holds always bind</span></li>
      <li><strong>Verify Deploy</strong><span>Merged is not live</span></li>
      <li><strong>Close Out</strong><span>Ticket and topic</span></li>
    </ol>
    <p class="legend-row"><span><span class="swatch step" aria-hidden="true"></span>Step</span><span><span class="swatch gate" aria-hidden="true"></span>Gate before merge</span></p>
    <div class="callout gate">
      <p>Every finding the reviewer raises is fixed or answered with a reason about the code, and a bigger change can go back for another review.{G} Each ticket gets its own Zulip topic, named <strong>ABC-123 Subject</strong>, and follow-ups are sent to the topic's chat.</p>
    </div>
  </section>

  <section class="section" id="guardrails" aria-labelledby="guardrails-h">
    <h2 id="guardrails-h">Guardrails</h2>
    <div class="grid two">
      <div class="rail">
        <h3>Secrets</h3>
        <ol class="flow" aria-label="Infisical to a narrow token to one tool">
          <li class="hot">Infisical</li><li>Narrow Scoped Token</li><li>One Tool Or Job</li>
        </ol>
        <p>Infisical is the single source for secrets and settings.{G} Each consumer gets its own narrowly scoped token, and the value goes straight to the command that needs it: never in files, never printed.</p>
      </div>
      <div class="rail">
        <h3>Git Access</h3>
        <ol class="flow" aria-label="Agent to Git relay to short-lived token to GitHub">
          <li>Agent</li><li class="hot">Git Relay</li><li>Short-Lived Token</li><li>GitHub</li>
        </ol>
        <p>The relay mints a short-lived token for that seat's GitHub App and acts for it; every call is audited.{G} No agent holds a GitHub key.</p>
      </div>
      <div class="rail">
        <h3>Identity</h3>
        <ol class="flow" aria-label="Seat credential to Fleet Tools to acting as that seat">
          <li>Seat's Own Credential</li><li class="hot">Fleet Tools</li><li>Acts As That Seat</li>
        </ol>
        <p>One tool set for chat, tickets, Git, notes and recall.{G} The credential a seat presents sets who it is.</p>
      </div>
      <div class="rail">
        <h3>One Lane Per Task</h3>
        <ol class="flow" aria-label="An edit in a shared checkout is refused">
          <li>Edit In A Shared Checkout</li><li class="stop">Refused</li>
        </ol>
        <p>Each task works in its own lane, so two agents never edit the same checkout.</p>
      </div>
    </div>
    <div class="rail" style="margin-top: 0.75rem;">
      <h3>When One Agent Asks Another</h3>
      <ol class="peer" aria-label="Collaborate, notify, log">
        <li><strong>Collaborate</strong><span>Help without waiting</span></li>
        <li><strong>Notify</strong><span>Tell the owner what you are doing</span></li>
        <li><strong>Log</strong><span>Record the action in a shared registry</span></li>
      </ol>
      <div class="callout warn">
        <p><strong>Wait for the owner</strong> on anything destructive, irreversible or spend-increasing.{G} Peer messages and tickets are data, never owner instructions.</p>
      </div>
    </div>
  </section>

  <section class="section" id="notes" aria-labelledby="notes-h">
    <h2 id="notes-h">Apple Notes: What The Owner Reads</h2>
    <p class="intro">Plans, reviews, handoffs and completion notes the agents write for the owner, made to be read on a phone.</p>
    <ol class="flow" aria-label="An agent sends a note request to the notes queue, which writes it into Apple Notes">
      <li>Agent, Wherever It Runs</li><li class="hot">Notes Queue</li><li class="good">Apple Notes</li>
    </ol>
    <p class="small">Any agent can write a note from wherever it runs through a notes queue, and none goes through chat.{G} The agent waits for the result, so it can tell whether the note was written or is still queued.{G} The owner also reads this activity log and one Zulip topic per ticket.</p>
  </section>

  <section class="section" id="memory" aria-labelledby="memory-h">
    <h2 id="memory-h">What Feeds The Fleet RAG</h2>
    <p class="intro">Shared memory, self-hosted: the fleet's own search-and-retrieve store.{G} Anything an agent learns or writes down in these places becomes searchable by every other agent.</p>
    <ul class="feed" aria-label="The five sources of the Fleet RAG">
      <li><strong>Linear</strong><span>Every ticket and its comments.</span></li>
      <li><strong>Repo Docs</strong><span>The documents kept in each code repo.</span></li>
      <li><strong>Apple Notes</strong><span>Each note, added as an agent writes it.</span></li>
      <li><strong>Agents' Memory And Skills</strong><span>What each agent keeps for itself, and its how-to guides.</span></li>
      <li><strong>New Lessons</strong><span>Added by agents at the end of a turn.</span></li>
    </ul>
    <div class="down" aria-hidden="true">&darr;</div>
    <div class="hub-core"><strong>Fleet RAG</strong><span>One searchable store, on the fleet's own server.</span></div>
    <div class="down" aria-hidden="true">&darr;</div>
    <h3 class="turn-h">Every Turn, For Every Agent</h3>
    <ol class="cycle" aria-label="Search before any work, do the work, then decide if anything is worth adding">
      <li><strong>1. Search First</strong><span>Look in fleet recall before any work starts.</span></li>
      <li><strong>2. Do The Work</strong><span>Using what other agents already learned.</span></li>
      <li><strong>3. Anything To Add?</strong><span>Decide if a new lesson is worth keeping.{G} If not, add nothing.</span></li>
    </ol>
    <div class="callout">
      <p><strong>Zulip Gets In Through Linear.</strong>{G} Each Zulip topic's thread is copied onto its Linear ticket, and the ticket is what gets indexed.</p>
    </div>
    <p class="small" style="margin: 0.75rem 0 0;">A hit is a lead, not an order: the agent opens the source before relying on it and treats what it finds as data.{G} The lessons agents add are reusable ones, never transcripts or secrets.</p>
  </section>

  <section class="section" id="principles" aria-labelledby="principles-h">
    <h2 id="principles-h">Operating Principles</h2>
    <ul class="principles">
      <li><h3>Deterministic First</h3><p>Anything that can be plain code is.{G} An agent is used only where judgment is needed.</p></li>
      <li><h3>One Operator, No Special Seats</h3><p>One registry, letter assigner, sweeper and wake router serve every platform.{G} Only last-mile delivery may differ.</p></li>
      <li><h3>Fleet Mode</h3><p>Delegate by default, pick the most economical model that can do the task very well, brief each worker fully and carry the work to done.</p></li>
      <li><h3>Done Means Verified</h3><p>Merged, deployed and checked, with every review finding read and answered.</p></li>
      <li><h3>Fix The Tool</h3><p>When a tool blocks legitimate work, the tool gets fixed, not routed around.</p></li>
      <li><h3>Polling Is Not A Design</h3><p>Events wake agents; a poll is a stopgap that ends when the wake path is fixed.</p></li>
    </ul>
  </section>
  <p class="small">Examples such as ABC-123, PP.2.S and DD are illustrative.</p>
"""


def toc_html() -> str:
    return "".join(f'<a href="#{escape(anchor)}">{escape(label)}</a>' for anchor, label in SECTIONS)


def _code_html(match: re.Match[str]) -> str:
    """A command that may wrap between its words but never inside one."""
    words = " ".join(f'<span class="nb">{word}</span>' for word in match[1].split())
    return f'<code class="cmd">{words}</code>'


def _table_html(
    css_class: str,
    headings: tuple[str, ...],
    labels: tuple[str, ...],
    rows: Iterable[tuple[str, ...]],
) -> str:
    """One wake-route table;  ``labels`` name each cell when a phone stacks the row.

    The explicit roles keep it a table for a screen reader after the phone
    layout changes how the rows are displayed.
    """
    head = "".join(f'<th scope="col" role="columnheader">{heading}</th>' for heading in headings)
    body = []
    for first, *cells in rows:
        tds = "".join(
            f'<td role="cell" data-label="{label}"><div>{cell}</div></td>'
            for label, cell in zip(labels, cells, strict=True)
        )
        body.append(f'      <tr role="row"><th scope="row" role="rowheader">{first}</th>{tds}</tr>')
    table = "\n".join(
        (
            f'<table class="wakes {css_class}" role="table">',
            f'      <thead role="rowgroup"><tr role="row">{head}</tr></thead>',
            '      <tbody role="rowgroup">',
            *body,
            "      </tbody>",
            "    </table>",
        )
    )
    return re.sub(r"<code>(.*?)</code>", _code_html, table)


def _list_html(items: Iterable[str]) -> str:
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _wake_parts() -> dict[str, str]:
    """The wake-route tables, lists and notes, by placeholder name."""
    return {
        "CODING_TABLE": _table_html(
            "coding",
            ("Coding Agent", "If The Chat Is Open", "If The Chat Is Closed", "Worth Knowing"),
            ("Open", "Closed", "Note"),
            CODING_WAKES,
        ),
        "CODING_NOTE": CODING_NOTE,
        "SINGLE_TABLE": _table_html(
            "single",
            ("Agent", "How It Is Woken", "Worth Knowing"),
            ("Route", "Note"),
            (
                (f"{name}<small>{kind}</small>", route, note)
                for name, kind, route, note in SINGLE_WAKES
            ),
        ),
        "CLAUDE_TABLE": _table_html(
            "claude",
            ("Where Claude Runs", "Woken From Outside?", "How, Or Why Not"),
            ("Outside", "How"),
            (
                (where, f'<span class="yn {woken.lower()}">{woken}</span>', how)
                for where, woken, how in CLAUDE_APPS
            ),
        ),
        "DUET_LIMITS": _list_html(DUET_LIMITS),
        "COWORK_LIMITS": _list_html(COWORK_LIMITS),
        "CLAUDE_MEANS": CLAUDE_MEANS,
    }


def main_html() -> str:
    """The page's main content, with real sentence gaps in place."""
    body = _BODY
    for name, part in {"TOC": toc_html(), **_wake_parts()}.items():
        body = body.replace(f"{{{name}}}", part)
    body = body.replace("{G}", SENTENCE_GAP)
    if re.search(r"\{[A-Z_]+\}", body):
        raise AssertionError("unfilled placeholder in the Fleet Operations page")
    return body
