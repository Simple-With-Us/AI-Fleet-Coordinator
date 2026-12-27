# Agent seat logos (fleet daily digest HTML)

Used by `scripts/build-fleet-daily-digest.py` → copied into `site/agent-logos/`
on each build. The HTML page shows these chips **instead of** printing seat
names like `[GROK]` / `[CODEX]` / `[CLAUDE]`.

| File | Seat |
|------|------|
| `grok.svg` | Grok — the **Grok** mark (`Grok-icon.svg` from `~/Code/Icons - Logos`).  NOT the xAI mark; owner-corrected 2026-08-20. |
| `grok-bot.svg` / `grok-bot.png` | Grok Bot — dark-mode invertible vector mark from `codecaps` (with PNG fallback).  Grok Bot is a separate cloud seat from Grok. |
| `xai.svg` | The xAI company mark, kept under an honest name.  Not used for any seat chip. |
| `codex.svg` | Codex (OpenAI mark) |
| `claude.svg` | Claude (Anthropic mark) |
| `cursor.png` | Cursor — the real Cursor app icon (owner-supplied `cursor.png`), not a generic pointer glyph. |
| `ag.svg` / `gemini.svg` | Distinct marks: Antigravity arch from CodeCaps and the Gemini star |
| `deepseek.svg` | DeepSeek |
| `kimi.svg` | Kimi |
| `minimax.png` | MiniMax |
| `muse-assist.png` / `muse-assist.svg` | Muse Assist (`[MA]`) — transparent-background blue "M" mark from `~/Code/Icons-Logos/AI Platforms : Models/Muse_BlueM_TransparentBG.png` |
| `muse.svg` | Muse Code (`[MC]`) — blue loop from BotFleet’s Muse Code provider asset |
| `opencode.svg` / `zcode.svg` / `fx.svg` | Official OpenCode square mark, Z Code provider mark from CodeCaps, and the FX favicon from fx.sh |
| `sentry.svg` | Glyph from the dark wordmark at sentry.io/branding for a light page |
| `monet.svg` | Monet |
| `owner.svg` / `owner.png` | Jay signature (asset kept for future use) |
| `app-st.svg` / `app-st.png` | Socratic Trade — the offset-candlestick mark.  The SVG is transparent; the PNG is the App Store icon (`Socratic.Trade/graphics/asc-app-icon-1024.png`, black plate) for surfaces that need a solid tile. |
| `app-ct.png` / `app-um.png` / `app-dd.png` / `app-ps.png` / `app-ar.png` / `app-cl.png` / `app-bf.png` | Product app icons (CT, UM, DealDex, Personal Site, Autorotate, ContactLogo, BotFleet) |
| `app-hh.png` | Hog Hunter — the current app icon (boar-head silhouette) from `HogHunter/ios/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png`, 256 px (refreshed 2026-11-29; the previous circular-emblem file no longer matched the shipped icon) |
| `app-clutch.svg` | Owner-approved light brain-and-C artwork from Clutch’s public catalog mark, shared by both legends |
| `app-cc.png` | CodeCaps — teal "C-with-cap" mark from `codecaps/assets/icon-1024.png`, 256 px (refreshed 2026-11-29; the previous orange circuit file no longer matched this documented source) |
| `app-fl.png` | FleetLink — the iOS app icon (chain-link + bolt) from `FleetLink/ios/Assets.xcassets/AppIcon.appiconset/icon-1024.png`, 256 px (added 2026-11-29) |
| `app-swu.png` | Simple With Us — the GitHub org avatar (stacked SIMPLE WITH US lockup), 256 px (added 2026-11-29) |
| `instinct.png` | Instinct (Echo / Wise seats) — the wordmark from `~/Code/Icons-Logos/AI Platforms : Models/Instinct.png`, 256 px (added 2026-11-29) |
| `chatgpt.svg` | ChatGPT (Jet seat) — from `~/Code/Icons-Logos/AI Platforms : Models/chatgpt-icon.svg` (added 2026-11-29) |
| `amp.svg` | Amp — the app icon from `~/Code/Icons-Logos/AI Platforms : Models/Amp/amp-app-icon.svg` (added 2026-11-29) |
| `app-afc.png` | Muster / AI Fleet Coordinator — transparent-background M mark cropped from the owner light artwork (`muster/icon-source/light.webp`), 256 px; also the public feed favicon. |
| `app-afc-dark.webp` | Muster — transparent-background M mark cropped from the owner dark artwork (`muster/icon-source/dark.webp`), 256 px; the public feed's dark appearance favicon. |
| `app-mm.png` | Retired 2026-09-30: MiniMax Remote app icon (app superseded by the Harness iOS app); historical only |

Most vendor marks came from `Socratic.Trade/public/model-logos/`; Grok, Grok Bot,
and Cursor are owner-supplied from `~/Code/Icons - Logos/`.

The current platform legend and activity attribution share the generator's table.  Platforms without an authentic local mark use readable text badges.  Instinct's Echo and Wise seats share one platform badge; BotFleet and Grok bot role tags use their existing app marks.

**Mixed extensions are expected.** Grok Bot and Cursor ship as PNG, the rest are
SVG, so never assume `<slug>.svg` — resolve the extension (see `logo_file()` in
`scripts/build-fleet-daily-digest.py`).

**Owner / Jay:** the orange signature is stored as `owner.svg` (PNG embedded) and
`owner.png`, but the daily digest does **not** show an Owner chip. Rows that say
`OWNER ACTION` stay plain text — that label is “needs human follow-up”, not a
coding seat like Grok/Codex/Claude.
