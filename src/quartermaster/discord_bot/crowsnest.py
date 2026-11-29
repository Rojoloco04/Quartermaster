"""Crow's Nest job matches, DM'd to the owner with Apply / Skip buttons.

Crow's Nest (a separate, private package) finds and scores job postings and
files notices; this module only renders them and relays the button presses
back through ``crowsnest.bridge``. It is optional: if the package isn't
installed in this venv, everything here is a no-op. Nothing personal lives on
this side: a notice is titles, companies, links, scores and a one-line reason.

Buttons are ``DynamicItem``s keyed by the job id in ``custom_id``, so a press
still works after the bot restarts (a plain ``View`` forgets its buttons).
Delivery follows the held-DM rule: nothing is sent before ``digest.hour``; a
notice stays pending in Crow's Nest until it's sent, so night ones go out in
the morning.
"""

from __future__ import annotations

import asyncio
import logging
import re

import discord

log = logging.getLogger(__name__)

try:  # optional: pip install -e <path to crowsnest> into this venv
    from crowsnest import bridge
except ImportError:  # pragma: no cover - depends on the install
    bridge = None


def available() -> bool:
    return bridge is not None


def render(job: dict) -> str:
    """One match as DM text. ``job`` is one entry of a MATCHES notice's ``jobs``."""
    head = f"**{job['score']}** · **{job['company_name']}**: {job['title']}"
    meta = " · ".join(x for x in (" / ".join(job.get("locations") or []), job.get("level"),
                                  job.get("posted_base")) if x)
    lines = [head]
    if meta:
        lines.append(meta)
    if job.get("reason"):
        lines.append(f"-# {job['reason']}")
    return "\n".join(lines)[:1900]


class DecideButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cn:(?P<action>apply|skip):(?P<uid>.+)"):
    """Apply or Skip for one job. Only the owner can press (it's their DM anyway)."""

    def __init__(self, action: str, uid: str):
        style = discord.ButtonStyle.success if action == "apply" else discord.ButtonStyle.secondary
        super().__init__(discord.ui.Button(label=action.title(), style=style, custom_id=f"cn:{action}:{uid}"[:100]))
        self.action, self.uid = action, uid

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(match["action"], match["uid"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        owner = getattr(interaction.client, "settings", None)
        return owner is None or interaction.user.id == owner.discord_owner_id

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        try:
            result = await asyncio.to_thread(bridge.decide, self.uid, self.action)
        except Exception as exc:  # noqa: BLE001 - say it failed rather than leave the button dead
            log.exception("crowsnest decide %s %s failed", self.action, self.uid)
            result = f"⚠️ Couldn't record that: {exc}"
        content = interaction.message.content if interaction.message else ""
        mark = "✅" if self.action == "apply" else "⏭️"
        await interaction.edit_original_response(content=f"{content}\n{mark} {result}", view=None)


def view_for(job: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(DecideButton("apply", job["uid"]))
    view.add_item(DecideButton("skip", job["uid"]))
    if job.get("url"):
        view.add_item(discord.ui.Button(label="Open", style=discord.ButtonStyle.link, url=job["url"]))
    return view


async def deliver(owner: discord.abc.Messageable) -> int:
    """Send every pending MATCHES notice; mark each delivered once fully sent.
    Other kinds (fill previews, needs-you) aren't rendered yet and stay pending."""
    if bridge is None:
        return 0
    sent = 0
    for notice in await asyncio.to_thread(bridge.pending_notices):
        if notice.kind != "matches":
            continue
        jobs = notice.payload.get("jobs", [])
        await owner.send(f"🔭 **Crow's Nest**: {len(jobs)} new match{'es' if len(jobs) != 1 else ''}")
        for job in jobs:
            await owner.send(render(job), view=view_for(job))
        more = notice.payload.get("more") or {}
        if more:
            await owner.send("-# " + ", ".join(f"+{k} more at {c}" for c, k in more.items())
                             + " (held by the weekly limit; `cn held` lists them)")
        await asyncio.to_thread(bridge.mark_delivered, notice.id)
        sent += 1
        log.info("delivered crowsnest notice %s (%d jobs)", notice.id, len(jobs))
    return sent


def status() -> str | None:
    if bridge is None:
        return None
    try:
        return bridge.status()
    except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
        return f"crowsnest: status failed ({exc})"
