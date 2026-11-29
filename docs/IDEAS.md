# Ideas

Possible additions, in no order, built when one is wanted, with enough design
detail to build from. And what was considered and rejected, so it isn't
re-proposed. What exists is in `CLAUDE.md`; what changed when is in git.

## Capture

- **Voice capture**: a voice memo sent to Discord is transcribed and filed to
  `inbox/`. The lowest-friction capture path.

## The digest

- **More event sources.** Ticketmaster carries few raves and EDM nights, car
  meets or cultural festivals; those sell on Dice, Resident Advisor and
  Eventbrite. The most promising first step is Bandsintown's artist events API:
  every tour date of each top artist, wherever it's ticketed. Verify its terms
  and access before building.
- **Refine the interest profile** from reactions to what the digest shows.

### Travel deals, in cash and points

Flights from the home airport worth taking, priced in cash **and** in the
owner's credit card points, so the digest can say which way to pay.

**Sources** (checked 2026-11-29; flight APIs churn, so check again before
building):
- **Amadeus Self-Service is gone**: decommissioned 2026-07-17, keys disabled;
  only the Enterprise API remains, under a commercial agreement. Kiwi's Tequila
  is partner-only. Neither is an option.
- **Cash fares: SerpApi's Google Flights API** (and its Google Travel Explore
  API: cheapest destinations from an airport). Free plan 250 searches a month,
  50 an hour; $25/month for 1,000. 250 is about 8 a day, enough for a short
  route watchlist plus one Explore query, not for scanning everywhere.
- **Award seats: seats.aero Pro** ($9.99/month or $99.99/year) includes a
  personal API key, non-commercial only, up to 1,000 calls a day: cached award
  availability across ~20+ mileage programs, live search on any route.
  United (`united`), Aeroplan (`aeroplan`), Flying Blue and Virgin Atlantic
  (`virginatlantic`) are among its sources; JetBlue and Southwest weren't
  confirmed. Check its program list and that the home airport's routes are
  cached before paying.
- **Free fallback**: Google Flights' own price-tracking emails, read from Gmail
  (the digest already reads mail). No API at all, but only for routes tracked
  by hand in Google Flights, and only cash prices.

**Points.** Which card currency the owner holds, its transfer partners and
ratios, and its travel portal's rate are vault config, not code (personal,
and they change). Chase Ultimate Rewards, for example, transfers 1:1 to most
airline partners (United, Aeroplan, Flying Blue, Virgin Atlantic, British
Airways, Iberia, Aer Lingus, JetBlue, Southwest, Emirates, Singapore), so an
award in any of those programs costs that many points. Code, not the model,
works the comparison:
- cents per point = (cash fare - award taxes and fees) / miles, per award
  found on the same route and dates;
- the card's travel portal as the floor (for Chase, about 1-1.5¢ a point,
  and the rate changed in 2025-26: read the owner's current terms, don't
  hard-code one);
- a digest line like "HOME to SFO, Mar 14-17: $318 cash, or 12.5k points
  via United + $11 (2.4¢/pt, beats the portal)".
- No bank logins, so the **points balance is hand-kept** in the vault, and a
  pick never assumes more points than that.
- Transfers are one-way and instant-ish but not reversible: the digest
  suggests, it never says "transfer now" as if certain. Award space changes
  hourly; each line carries the time it was seen.

**Shape**: a route watchlist and an "anywhere cheap" Explore query in config
(home airport, months, max price, max cents-per-point floor), a collector
beside the event ones, new finds only (same "offered once" rules as events),
mutable by route id. The model only picks, as with events.

## Discord

- **More for friends who talk to the bot.** Anything more means *adding*
  capabilities to the public profile's empty tool list, never removing access
  from a privileged agent.
- **Satisfactory from guild channels.** It has no in-game whisper to prove a
  link with, so control would be owner-only or by a Discord role.
- **Voice playback**: needs `PyNaCl` and ffmpeg. Voice *moderation* already
  works; it is a different API.

## Around the house

- **Restock tracker** for food and snacks: what's running low, with links only.
- **A `/budget` command** in Discord. Links and summaries only: no bank logins,
  nothing that moves money.

## Once there's a home server

- **Jellyfin**: streaming with NVENC hardware transcoding.
- **Jellyfin notifications**: a plain webhook that posts to a channel. **No
  agent, no vault, no model cost.** Routing it through the agent would only add
  a path to the vault that has no reason to exist.
- **Game servers on the server** instead of this PC.
- **The bot in Docker** there. Not on this PC: a Linux container would split
  the shared session and need its own Claude login.

## Considered and rejected

- **An unattended dev runner** working the queue overnight (worktree, shell,
  push, PR). Built, then removed: an agent with a shell and a repo-wide GitHub
  token running unsupervised. The queue is worked in Claude Code with the owner
  present instead. Revisit only with a sandbox and a single-repo token.
- **restic** to a second drive. The vault's git remote already keeps every
  version off this machine; what isn't in it is rebuildable (`state.db`) or
  re-creatable (`.env`, OAuth tokens via `qm auth`).
- **Uptime Kuma.** It would run on the PC it watches, so it misses the main
  failure (the PC down); the supervisor already restarts the bot and the
  dashboard shows its heartbeat. If an out-of-band alert is ever wanted, a
  hosted dead-man's switch (healthchecks.io, the bot pinging it) covers the PC
  being off too.
- **n8n.** The Agent SDK owns tool use and a scheduler owns timing; keeping n8n
  would mean two things that both "run jobs on a timer", with workflows locked
  in a database instead of versioned.
- **Two-way Notion sync.** Notion is authored by a human; the vault mirrors it one
  way. The only writes back are proposals the owner confirms in Discord, plus the one
  page the agent owns. No merge logic, so no conflict bugs.
- **Nightly reflection / auto-distilled memory.** Deferred rather than rejected. A
  folder plus a facts file covers most of the value; add distillation when
  hand-curation becomes a chore.
- **Wishlist price checks.** Built (JSON-LD `Product` prices from each linked
  page, drops in the digest), then removed: most links never read. Best Buy
  blocks non-browser clients, Shopify stores rate-limit them, others publish
  no JSON-LD, and getting past that means posing as a browser. Per-retailer
  parsers or APIs would break or need keys for a handful of items.
- **Card offers and card travel deals.** Merchant offers and the card's travel
  portal deals are only shown after logging in to the issuer, and there are no
  bank logins here. The owner unsubscribes from issuer marketing mail, so
  there's nothing to read in Gmail either.
- **Real-time sync between Discord and the terminal.** Turn-level sync via the
  shared session covers it; live mirroring needs a relay process that can silently
  die.
- **Weather in the digest.** The owner checks an app; a text forecast wasn't
  worth the tokens.
- **A weekly digest by default.** The owner prefers it daily;
  `--digest-cadence weekly` stays as an option.
- **HSA and receipt tracking.** The owner is building it as a separate project.
- **Inconsistent tags in Notion hygiene.** The workspace has one database
  row and no multi-select tags, and the mirror keeps no properties. Add it if
  that changes.
- **Local GPU work, for now**: lecture transcription (whisper.cpp) and
  semantic search over the vault (Ollama embeddings + `sqlite-vec`, fused
  with FTS5). Grep is enough until the vault has a few hundred notes.
  **Local generation** was evaluated and rejected: the Agent SDK bills
  against the subscription, and an 8GB card caps local models at 7-9B.
