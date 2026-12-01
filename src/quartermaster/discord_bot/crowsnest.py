"""Crow's Nest DMs: job matches, fill previews, questions, and results.

Crow's Nest (a separate, private package) finds and scores job postings,
fills applications in its own browser, and files notices; this module only
renders them and relays the button presses back through ``crowsnest.bridge``.
It is optional: if the package isn't installed in this venv, everything here
is a no-op. Nothing personal lives on this side: notices arrive at run time
from Crow's Nest and go straight to the owner's DMs; this repo has only the
rendering.

Six kinds of notice:
- ``matches``: one DM per job, Apply / Skip / Open.
- ``preview``: the filled form (screenshots + every field and its value),
  Submit / Cancel. Submit is the second yes: Crow's Nest clicks the form's
  submit control only after it. The button carries the preview number, so a
  press on an older preview is refused.
- ``needs_you``: required questions the answers file didn't cover, each with a
  select menu (choices) or an Answer button that opens a text box; or, after
  Submit, a CAPTCHA / emailed code to finish by hand in the browser tab.
- ``result``: submitted, or why not.
- ``board_health``: a job board stopped answering (or returns nothing), or
  came back. Sent once per change, not every scan.
- ``tracker_status``: the nightly status mail moved tracker rows (an
  interview, a rejection), and the emails it couldn't place.

Buttons and selects are ``DynamicItem``s keyed in ``custom_id``, so a press
still works after the bot restarts (a plain ``View`` forgets its buttons).
Delivery follows the held-DM rule: nothing is sent before ``digest.hour``; a
notice stays pending in Crow's Nest until it's sent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re

import discord

log = logging.getLogger(__name__)

try:  # optional: pip install -e <path to crowsnest> into this venv
    from crowsnest import bridge
except ImportError:  # pragma: no cover - depends on the install
    bridge = None

LIMIT = 1900


def available() -> bool:
    return bridge is not None


def _chunks(lines: list[str], limit: int = LIMIT) -> list[str]:
    """Lines packed into messages under Discord's limit (a long line is cut)."""
    out: list[str] = []
    cur = ""
    for line in lines:
        line = line[:limit]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def _files(paths) -> list[discord.File]:
    return [discord.File(p) for p in (paths or []) if p and os.path.isfile(p)][:10]


def _is_owner(interaction: discord.Interaction) -> bool:
    owner = getattr(interaction.client, "settings", None)
    return owner is None or interaction.user.id == owner.discord_owner_id


async def _relay(interaction: discord.Interaction, fn, *args, mark: str = "") -> None:
    """Run a bridge call off the event loop; append its line to the DM and drop the buttons."""
    try:
        result = await asyncio.to_thread(fn, *args)
    except Exception as exc:  # noqa: BLE001 - say it failed rather than leave the button dead
        log.exception("crowsnest %s%r failed", getattr(fn, "__name__", fn), args)
        result = f"⚠️ Couldn't record that: {exc}"
    content = interaction.message.content if interaction.message else ""
    await interaction.edit_original_response(content=f"{content}\n{mark}{result}"[-2000:], view=None)


# ---------------------------------------------------------------- matches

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
    return "\n".join(lines)[:LIMIT]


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
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await _relay(interaction, bridge.decide, self.uid, self.action,
                     mark="✅ " if self.action == "apply" else "⏭️ ")


def view_for(job: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(DecideButton("apply", job["uid"]))
    view.add_item(DecideButton("skip", job["uid"]))
    if job.get("url"):
        view.add_item(discord.ui.Button(label="Open", style=discord.ButtonStyle.link, url=job["url"]))
    return view


# ---------------------------------------------------------------- preview

def render_preview(p: dict) -> list[str]:
    """The filled form as text: every field and the value put in it. Anything
    the model wrote is marked drafted and shown in full."""
    lines = [f"📝 **Ready to submit** · **{p['company_name']}**: {p['title']}"]
    if p.get("changed"):
        lines.append("⚠️ The form changed after the last preview. This is what it holds now.")
    for f in p.get("fields", []):
        source = f.get("source")
        tag = " · ✍️ *drafted*" if source == "drafted" else " · *you answered*" if source == "owner" else ""
        value = f.get("value") or ""
        if "\n" in value or len(value) > 120:
            lines.append(f"**{f['label']}**{tag}")
            lines += [f"> {v}" for v in value.splitlines() if v.strip()]
        else:
            lines.append(f"**{f['label']}**: {value}{tag}")
    if p.get("empty"):
        lines.append("-# Left empty: " + ", ".join(p["empty"]))
    lines.append(f"-# Nothing is sent until you press Submit. Preview {p.get('preview_no')}"
                 + (f", open until {p['expires_at'].replace('T', ' ')} UTC." if p.get("expires_at") else "."))
    return _chunks(lines)


class SubmitButton(discord.ui.DynamicItem[discord.ui.Button],
                   template=r"cn:(?P<action>submit|cancel):(?P<app>\d+):(?P<preview>\d+)"):
    """The second yes. ``preview`` pins the press to the preview it was shown on."""

    def __init__(self, action: str, app: int, preview: int):
        style = discord.ButtonStyle.danger if action == "submit" else discord.ButtonStyle.secondary
        super().__init__(discord.ui.Button(label=action.title(), style=style,
                                           custom_id=f"cn:{action}:{app}:{preview}"))
        self.action, self.app, self.preview = action, int(app), int(preview)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(match["action"], int(match["app"]), int(match["preview"]))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await _relay(interaction, bridge.submit, self.app, self.action == "submit", self.preview,
                     mark="📨 " if self.action == "submit" else "✖️ ")


def preview_view(p: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(SubmitButton("submit", p["application_id"], p.get("preview_no") or 0))
    view.add_item(SubmitButton("cancel", p["application_id"], p.get("preview_no") or 0))
    if p.get("url"):
        view.add_item(discord.ui.Button(label="Posting", style=discord.ButtonStyle.link, url=p["url"]))
    return view


# ---------------------------------------------------------------- needs-you

class AnswerSelect(discord.ui.DynamicItem[discord.ui.Select], template=r"cn:pick:(?P<app>\d+):(?P<field>.+)"):
    """A required choice question: pick the option; Crow's Nest keeps it for next time."""

    def __init__(self, app: int, field: str, options: list[str] | None = None):
        opts = [discord.SelectOption(label=o[:100], value=o[:100]) for o in (options or [])[:25]] or \
            [discord.SelectOption(label="(options expired)", value="-")]
        super().__init__(discord.ui.Select(custom_id=f"cn:pick:{app}:{field}"[:100], placeholder="Choose…",
                                           options=opts))
        self.app, self.field = int(app), field

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Select, match: re.Match[str], /):
        return cls(int(match["app"]), match["field"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or []
        await interaction.response.defer()
        if not values or values[0] == "-":
            return
        await _relay(interaction, bridge.answer, self.app, self.field, values[0], mark=f"✅ {values[0]}: ")


class AnswerModal(discord.ui.Modal):
    def __init__(self, app: int, field: str, question: str):
        super().__init__(title="Crow's Nest question")
        self.app, self.field = app, field
        self.text = discord.ui.TextInput(label=(question or "Answer")[:45], style=discord.TextStyle.paragraph,
                                         placeholder=question[:100] if len(question) > 45 else None,
                                         max_length=2000)
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await _relay(interaction, bridge.answer, self.app, self.field, str(self.text.value), mark="✅ ")


class AnswerButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cn:ask:(?P<app>\d+):(?P<field>.+)"):
    """A required free-text question: opens a text box."""

    def __init__(self, app: int, field: str):
        super().__init__(discord.ui.Button(label="Answer", style=discord.ButtonStyle.primary,
                                           custom_id=f"cn:ask:{app}:{field}"[:100]))
        self.app, self.field = int(app), field

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(int(match["app"]), match["field"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        content = interaction.message.content if interaction.message else ""
        question = re.sub(r"^❓\s*", "", content.splitlines()[0] if content else "").strip("* ")
        await interaction.response.send_modal(AnswerModal(self.app, self.field, question))


def question_view(app: int, q: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    if q.get("options") and len(q["options"]) <= 25:
        view.add_item(AnswerSelect(app, q["field"], q["options"]))
    else:
        view.add_item(AnswerButton(app, q["field"]))
    return view


# ---------------------------------------------------------------- delivery

async def _send_matches(owner, p: dict) -> None:
    jobs = p.get("jobs", [])
    await owner.send(f"🔭 **Crow's Nest**: {len(jobs)} new match{'es' if len(jobs) != 1 else ''}")
    for job in jobs:
        await owner.send(render(job), view=view_for(job))
    more = p.get("more") or {}
    if more:
        await owner.send("-# " + ", ".join(f"+{k} more at {c}" for c, k in more.items())
                         + " (held by the weekly limit; `cn held` lists them)")


async def _send_preview(owner, p: dict) -> None:
    files = _files(p.get("screenshots"))
    if files:
        await owner.send(f"📝 **{p['company_name']}**: the filled form", files=files)
    parts = render_preview(p)
    for part in parts[:-1]:
        await owner.send(part)
    await owner.send(parts[-1], view=preview_view(p))


async def _send_needs_you(owner, p: dict) -> None:
    head = f"🙋 **{p['company_name']}**: {p['title']}\n{p.get('reason', '')}"
    await owner.send(head[:LIMIT], files=_files((p.get("screenshots") or [])[:2]))
    if p.get("after_submit"):
        return   # finish it in the browser tab; the result DM follows
    for q in p.get("questions", []):
        await owner.send(f"❓ **{q['label']}**"[:LIMIT], view=question_view(p["application_id"], q))


async def _send_result(owner, p: dict) -> None:
    mark = "✅" if p.get("ok") else "⚠️"
    await owner.send(f"{mark} **{p['company_name']}**: {p['title']}\n{p.get('message', '')}"[:LIMIT],
                     files=_files([p.get("screenshot")]))


async def _send_board_health(owner, p: dict) -> None:
    lines = ["🩺 **Crow's Nest boards**"]
    lines += [f"⚠️ **{b['name']}** is down: {b['problem']}" for b in p.get("down", [])]
    lines += [f"✅ **{b['name']}** is back" for b in p.get("recovered", [])]
    for part in _chunks(lines):
        await owner.send(part)


async def _send_tracker_status(owner, p: dict) -> None:
    lines = ["📬 **Application updates**"]
    for u in p.get("updated", []):
        lines.append(f"• **{u['company']}**: {u['role']}: {u.get('old') or '(empty)'} → **{u['new']}**"
                     f"\n-# {u.get('subject', '')}")
    for u in p.get("unmatched", []):
        role = f": {u['role']}" if u.get("role") else ""
        lines.append(f"• ❔ **{u['company']}**{role} ({u['kind']}): {u.get('why', '')}. "
                     "Tell me which row, or to add it."
                     f"\n-# {u.get('subject', '')}")
    for part in _chunks(lines):
        await owner.send(part)


SENDERS = {"matches": _send_matches, "preview": _send_preview, "needs_you": _send_needs_you,
           "result": _send_result, "board_health": _send_board_health, "tracker_status": _send_tracker_status}


async def deliver(owner: discord.abc.Messageable) -> int:
    """Send every pending notice; mark each delivered once fully sent."""
    if bridge is None:
        return 0
    sent = 0
    for notice in await asyncio.to_thread(bridge.pending_notices):
        send = SENDERS.get(str(notice.kind))
        if send is None:
            log.warning("crowsnest notice %s: unknown kind %r, left pending", notice.id, notice.kind)
            continue
        await send(owner, notice.payload)
        await asyncio.to_thread(bridge.mark_delivered, notice.id)
        sent += 1
        log.info("delivered crowsnest %s notice %s", notice.kind, notice.id)
    return sent


DYNAMIC_ITEMS = (DecideButton, SubmitButton, AnswerSelect, AnswerButton)


def status() -> str | None:
    if bridge is None:
        return None
    try:
        return bridge.status()
    except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
        return f"crowsnest: status failed ({exc})"
