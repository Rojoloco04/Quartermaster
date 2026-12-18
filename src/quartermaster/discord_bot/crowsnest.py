"""Crow's Nest DMs: job matches, fill previews, questions, and results.

Crow's Nest (a separate, private package) finds and scores job postings,
fills applications in its own browser, and files notices; this module only
renders them and relays the button presses back through ``crowsnest.bridge``.
It is optional: if the package isn't installed in this venv, everything here
is a no-op. Nothing personal lives on this side: notices arrive at run time
from Crow's Nest and go straight to the owner's DMs; this repo has only the
rendering.

Seven kinds of notice:
- ``matches``: one DM per job, Apply / Skip / Closed / ⭐ / Open (Closed: the
  posting was already taken down; removed like Skip, never read as a no. ⭐:
  a strong match, with an optional reason; kept for learning, decides nothing).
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
- ``applied``: the owner applied by hand and said so in chat; nothing is
  sent, the match DM is edited (below).

The DM keeps itself tidy (the owner's call, 2026-12-17: what stays is the
matches still waiting and the jobs applied to). Each message is recorded in
state.db (``crowsnest_messages``) by what it's about. Skip deletes the match.
An applied job, Submit gone through or applied by hand, keeps its match
edited to say so (no buttons) and loses that fill's screenshots, previews and
questions; the result isn't sent separately. A scan's header and "+K more"
line go once every match under them is decided.

Buttons and selects are ``DynamicItem``s keyed in ``custom_id``, so a press
still works after the bot restarts (a plain ``View`` forgets its buttons).
Delivery follows the held-DM rule: nothing is sent before ``digest.hour``; a
notice stays pending in Crow's Nest until it's sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import date

import discord

from .. import db

log = logging.getLogger(__name__)

try:  # optional: pip install -e <path to crowsnest> into this venv
    from crowsnest import bridge
except ImportError:  # pragma: no cover - depends on the install
    bridge = None

LIMIT = 1900
HISTORY = 300   # DMs searched for a match sent before messages were recorded
_STATUS_MARKS = ("✅", "⏭️", "⚠️", "📨", "✖️")   # lines _relay appends under a DM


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


class DecideButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cn:(?P<action>apply|skip|gone):(?P<uid>.+)"):
    """Apply, Skip or Closed for one job. Only the owner can press (it's their DM anyway).
    Closed ("gone") is for a posting already taken down: removed like Skip, but
    not counted as a no. In a grouped message ``label`` numbers it ("Apply 2")
    and ``row`` puts it on its job's row."""

    LABELS = {"apply": "Apply", "skip": "Skip", "gone": "Closed"}

    def __init__(self, action: str, uid: str, label: str | None = None, row: int | None = None):
        style = discord.ButtonStyle.success if action == "apply" else discord.ButtonStyle.secondary
        super().__init__(discord.ui.Button(label=label or self.LABELS[action], style=style,
                                           custom_id=f"cn:{action}:{uid}"[:100]), row=row)
        self.action, self.uid = action, uid

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(match["action"], match["uid"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        settings = getattr(interaction.client, "settings", None)
        if interaction.message is not None and _group_items(settings, interaction.message.id):
            await _decide_in_group(interaction, settings, self.uid, self.action)
            return
        if self.action in ("skip", "gone"):
            await _skip(interaction, self.uid, self.action)
            return
        await _relay(interaction, bridge.decide, self.uid, self.action, mark="✅ ")


async def _skip(interaction: discord.Interaction, uid: str, action: str = "skip") -> None:
    """Skip or Closed: recorded, then the match is deleted (and its scan's header, if it was the last)."""
    try:
        await asyncio.to_thread(bridge.decide, uid, action)
    except Exception as exc:  # noqa: BLE001 - say it failed rather than leave the button dead
        log.exception("crowsnest decide(%r, %r) failed", uid, action)
        content = interaction.message.content if interaction.message else ""
        await interaction.edit_original_response(content=f"{content}\n⚠️ Couldn't record that: {exc}"[-2000:],
                                                 view=None)
        return
    settings = getattr(interaction.client, "settings", None)
    msg = interaction.message
    if msg is None:
        return
    batches = _batches_of(settings, [msg.id])
    try:
        await msg.delete()
    except discord.NotFound:
        pass
    _forget(settings, msg.id)
    for batch in batches:
        await _tidy_batch(interaction.channel, settings, batch)


# ---------------------------------------------------------------- grouped matches
#
# A company with COMPACT_AT or more matches in one scan (the biggest employers
# post dozens) gets one message per GROUP_SIZE jobs instead of one each: two lines
# a job and a row of numbered buttons (Discord allows five rows). Skip takes
# the job out of the message, Apply and applied write a line under it; the
# message is re-rendered from state.db each time and goes once it's empty.

COMPACT_AT = 3
GROUP_SIZE = 5
REASON_CHARS = 110


def _compact_lines(n: int, job: dict) -> str:
    meta = " · ".join(x for x in (" / ".join((job.get("locations") or [])[:2]), job.get("level"),
                                  job.get("posted_base")) if x)
    reason = job.get("reason") or ""
    if len(reason) > REASON_CHARS:
        reason = reason[:REASON_CHARS].rstrip() + "…"
    sub = " · ".join(x for x in (meta, reason) if x)
    return f"**{n}** · **{job['score']}** {job['title']}" + (f"\n-# {sub}" if sub else "")


def render_group(items: list[tuple]) -> str:
    """``items``: (pos, job, status line or None[, star reason or None]), in order."""
    lines = [f"🏢 **{items[0][1]['company_name']}**"]
    for pos, job, status, *rest in items:
        lines.append(_compact_lines(pos + 1, job))
        if rest and rest[0] is not None:
            lines.append(_star_line(rest[0]))
        if status:
            lines.append(status)
    return "\n".join(lines)[:2000]


def group_view(items: list[tuple]) -> discord.ui.View:
    """Apply / Skip / Closed / ⭐ / Open on one row per job still waiting on a decision."""
    view = discord.ui.View(timeout=None)
    for row, (pos, job, status, *_) in enumerate(items):
        if status:
            continue
        n = pos + 1
        view.add_item(DecideButton("apply", job["uid"], label=f"Apply {n}", row=row))
        view.add_item(DecideButton("skip", job["uid"], label=f"Skip {n}", row=row))
        view.add_item(DecideButton("gone", job["uid"], label=f"Closed {n}", row=row))
        view.add_item(FavoriteButton(job["uid"], label=f"⭐ {n}", row=row))
        if job.get("url"):
            view.add_item(discord.ui.Button(label=f"Open {n}", style=discord.ButtonStyle.link, url=job["url"],
                                            row=row))
    return view


class FavoriteModal(discord.ui.Modal):
    def __init__(self, uid: str):
        super().__init__(title="Favorite")
        self.uid = uid
        self.why = discord.ui.TextInput(label="Why is it a favorite? (optional)", style=discord.TextStyle.paragraph,
                                        required=False, max_length=500,
                                        placeholder="The team, the work, the pay... anything that made it stand out")
        self.add_item(self.why)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await _star(interaction, self.uid, str(self.why.value or "").strip())


class FavoriteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cn:fav:(?P<uid>.+)"):
    """⭐: a strong match. Opens a box for an optional reason."""

    def __init__(self, uid: str, label: str | None = None, row: int | None = None):
        super().__init__(discord.ui.Button(label=label or "⭐", style=discord.ButtonStyle.primary,
                                           custom_id=f"cn:fav:{uid}"[:100]), row=row)
        self.uid = uid

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        return cls(match["uid"])

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return _is_owner(interaction)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(FavoriteModal(self.uid))


def _star_line(why: str | None) -> str:
    return "⭐ **Favorite**" + (f": {why}" if why else "")


async def _star(interaction: discord.Interaction, uid: str, why: str) -> None:
    """Record the star, then show it under the job (Apply / Skip stay)."""
    try:
        await asyncio.to_thread(bridge.favorite, uid, why)
    except Exception as exc:  # noqa: BLE001 - say it failed rather than pretend
        log.exception("crowsnest favorite(%r) failed", uid)
        await interaction.followup.send(f"⚠️ Couldn't save the favorite: {exc}", ephemeral=True)
        return
    settings = getattr(interaction.client, "settings", None)
    msg = interaction.message
    if msg is None:
        return
    if _group_items(settings, msg.id):
        _q(settings, "UPDATE crowsnest_messages SET fav = ? WHERE message_id = ? AND item = ? AND job IS NOT NULL",
           (why, msg.id, uid))
        await _refresh_group(interaction.channel, settings, msg.id)
        return
    lines = [line for line in (msg.content or "").splitlines() if not line.startswith("⭐")]
    keep = next((i for i, line in enumerate(lines) if line.startswith(_STATUS_MARKS)), len(lines))
    lines.insert(keep, _star_line(why))       # above any status line, so an applied edit keeps it
    await msg.edit(content="\n".join(lines)[:2000])


def view_for(job: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(DecideButton("apply", job["uid"]))
    view.add_item(DecideButton("skip", job["uid"]))
    view.add_item(DecideButton("gone", job["uid"]))
    view.add_item(FavoriteButton(job["uid"]))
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


# ---------------------------------------------------------------- keeping the DM tidy

def _q(settings, sql: str, args: tuple = ()) -> list[tuple]:
    """One statement on Quartermaster's state.db; nothing without settings (tests, no db)."""
    path = getattr(settings, "db_path", None)
    if path is None:
        return []
    try:
        with db.session(path) as conn:
            return [tuple(r) for r in conn.execute(sql, args).fetchall()]
    except Exception:  # noqa: BLE001 - tidying is best effort; the DM itself already went
        log.exception("crowsnest_messages: %s failed", sql.split()[0])
        return []


def _record(settings, msg, key: str, batch: str | None = None) -> None:
    if getattr(msg, "id", None) is None or getattr(msg, "channel", None) is None:
        return
    _q(settings, "INSERT OR IGNORE INTO crowsnest_messages (message_id, channel_id, key, batch, sent_at)"
                 " VALUES (?, ?, ?, ?, ?)", (msg.id, msg.channel.id, key, batch, db.utcnow()))


def _forget(settings, message_id: int) -> None:
    _q(settings, "DELETE FROM crowsnest_messages WHERE message_id = ?", (message_id,))


def _batches_of(settings, message_ids: list[int]) -> list[str]:
    marks = ",".join("?" * len(message_ids))
    return [r[0] for r in _q(settings, f"SELECT DISTINCT batch FROM crowsnest_messages WHERE message_id IN ({marks})"
                                       " AND batch IS NOT NULL", tuple(message_ids))] if message_ids else []


class _DM:
    """The owner's DM for one delivery: sends, and records what each message is about."""

    def __init__(self, owner, settings=None):
        self.owner, self.settings = owner, settings

    async def send(self, content: str, *, keys: tuple[str, ...] = (), batch: str | None = None, **kw):
        msg = await self.owner.send(content, **kw)
        for key in keys:
            _record(self.settings, msg, key, batch)
        return msg

    async def channel(self):
        """The DM channel (for editing and deleting), or None when the owner can't give one."""
        found = getattr(self.owner, "dm_channel", None)
        if found is None and hasattr(self.owner, "create_dm"):
            found = await self.owner.create_dm()
        return found


async def _delete(channel, settings, key: str) -> None:
    """Delete every recorded DM under ``key`` (a fill's, or a scan's header)."""
    for (message_id,) in _q(settings, "SELECT message_id FROM crowsnest_messages WHERE key = ?", (key,)):
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.warning("couldn't delete Crow's Nest DM %s (%s)", message_id, key)
            continue
        _forget(settings, message_id)


async def _tidy_batch(channel, settings, batch: str) -> None:
    """A scan's header and "+K more" line, once no match under them waits on a decision."""
    if channel is None or _q(settings, "SELECT 1 FROM crowsnest_messages WHERE batch = ? AND done = 0 LIMIT 1",
                             (batch,)):
        return
    await _delete(channel, settings, batch)


async def _match_messages(channel, settings, uid: str) -> list:
    """The match DM(s) for a job: recorded ones, else (sent before recording
    began) the recent DM still carrying this job's Apply button."""
    found = []
    for (message_id,) in _q(settings, "SELECT DISTINCT message_id FROM crowsnest_messages WHERE key = ?",
                            (f"job:{uid}",)):
        try:
            found.append(await channel.fetch_message(message_id))
        except discord.NotFound:
            _forget(settings, message_id)
    if found or not hasattr(channel, "history"):
        return found
    want = f"cn:apply:{uid}"[:100]
    async for msg in channel.history(limit=HISTORY):
        if any(getattr(c, "custom_id", None) == want
               for row in (msg.components or []) for c in getattr(row, "children", [])):
            return [msg]
    return []


def _record_job(settings, msg, job: dict, batch: str, pos: int) -> None:
    """A grouped message's job: one row per uid (merged reqs too), its render data on its own."""
    if getattr(msg, "id", None) is None or getattr(msg, "channel", None) is None:
        return
    for uid in [job["uid"], *(job.get("other_uids") or [])]:
        _q(settings, "INSERT OR IGNORE INTO crowsnest_messages (message_id, channel_id, key, batch, sent_at, item,"
                     " pos, job) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
           (msg.id, msg.channel.id, f"job:{uid}", batch, db.utcnow(), job["uid"], pos,
            json.dumps(job) if uid == job["uid"] else None))


def _group_items(settings, message_id: int) -> list[tuple[int, dict, str | None, str | None]]:
    """A grouped message's jobs still in it, or [] for any other message:
    (pos, job, status, star reason or None)."""
    return [(pos, json.loads(job), status, fav) for pos, job, status, fav in
            _q(settings, "SELECT pos, job, status, fav FROM crowsnest_messages WHERE message_id = ? AND job IS NOT NULL"
                         " ORDER BY pos", (message_id,))]


async def _refresh_group(channel, settings, message_id: int) -> None:
    """Re-render a grouped message from state.db; delete it once no job is left."""
    items = _group_items(settings, message_id)
    target = channel.get_partial_message(message_id)
    try:
        if items:
            await target.edit(content=render_group(items), view=group_view(items))
            return
        await target.delete()
    except discord.NotFound:
        pass
    _forget(settings, message_id)


async def _decide_in_group(interaction: discord.Interaction, settings, uid: str, action: str) -> None:
    """Apply / Skip pressed in a grouped message: only that job's lines change."""
    msg = interaction.message
    try:
        line, ok = await asyncio.to_thread(bridge.decide, uid, action), True
    except Exception as exc:  # noqa: BLE001 - say it failed rather than leave the button dead
        log.exception("crowsnest decide(%r, %r) failed", uid, action)
        line, ok = f"⚠️ Couldn't record that: {exc}", False
    if ok and action in ("skip", "gone"):
        batches = _batches_of(settings, [msg.id])
        _q(settings, "DELETE FROM crowsnest_messages WHERE message_id = ? AND item = ?", (msg.id, uid))
        await _refresh_group(interaction.channel, settings, msg.id)
        for batch in batches:
            await _tidy_batch(interaction.channel, settings, batch)
        return
    _q(settings, "UPDATE crowsnest_messages SET status = ? WHERE message_id = ? AND item = ? AND job IS NOT NULL",
       (f"✅ {line}" if ok else line, msg.id, uid))
    await _refresh_group(interaction.channel, settings, msg.id)


def _base(content: str) -> str:
    """A match DM without the status lines pressed buttons appended."""
    lines = []
    for line in (content or "").splitlines():
        if line.startswith(_STATUS_MARKS):
            break
        lines.append(line)
    return "\n".join(lines)


def _day(iso: str | None = None) -> str:
    d = date.fromisoformat(iso[:10]) if iso else date.today()
    return f"{d:%b} {d.day}"


async def _mark_applied(dm: _DM, uid: str, line: str, apps: list[int]) -> bool:
    """Clear the fills' DMs, then edit the match to ``line`` with no buttons.
    False when there's no match DM to edit (too old, or deleted)."""
    channel = await dm.channel()
    if channel is None:
        return False
    for app in apps:
        await _delete(channel, dm.settings, f"app:{app}")
    edited = []
    for message_id, item in _q(dm.settings, "SELECT DISTINCT message_id, item FROM crowsnest_messages"
                                            " WHERE key = ? AND item IS NOT NULL", (f"job:{uid}",)):
        _q(dm.settings, "UPDATE crowsnest_messages SET done = 1 WHERE message_id = ? AND item = ?", (message_id, item))
        _q(dm.settings, "UPDATE crowsnest_messages SET status = ? WHERE message_id = ? AND item = ? AND job IS NOT NULL",
           (line, message_id, item))
        await _refresh_group(channel, dm.settings, message_id)
        edited.append(message_id)
    if edited:
        for batch in _batches_of(dm.settings, edited):
            await _tidy_batch(channel, dm.settings, batch)
        return True
    for msg in await _match_messages(channel, dm.settings, uid):
        try:
            await msg.edit(content=f"{_base(msg.content)}\n{line}"[:2000], view=None)
        except discord.HTTPException:
            log.warning("couldn't edit the Crow's Nest match DM for %s", uid)
            continue
        edited.append(msg.id)
        _q(dm.settings, "UPDATE crowsnest_messages SET done = 1 WHERE message_id = ?", (msg.id,))
    for batch in _batches_of(dm.settings, edited):
        await _tidy_batch(channel, dm.settings, batch)
    return bool(edited)


# ---------------------------------------------------------------- delivery

async def _send_matches(dm: _DM, p: dict, notice_id) -> None:
    jobs = p.get("jobs", [])
    batch = f"batch:{notice_id}"
    await dm.send(f"🔭 **Crow's Nest**: {len(jobs)} new match{'es' if len(jobs) != 1 else ''}", keys=(batch,))
    by_company: dict[str, list[dict]] = {}
    for job in jobs:                       # best first, so companies come in order of their best match
        by_company.setdefault(job["company_name"], []).append(job)
    for company_jobs in by_company.values():
        if len(company_jobs) >= COMPACT_AT:
            for start in range(0, len(company_jobs), GROUP_SIZE):
                items = [(pos, job, None) for pos, job in enumerate(company_jobs[start:start + GROUP_SIZE])]
                msg = await dm.send(render_group(items), view=group_view(items))
                for pos, job, _ in items:
                    _record_job(dm.settings, msg, job, batch, pos)
            continue
        for job in company_jobs:
            uids = [job["uid"], *(job.get("other_uids") or [])]
            await dm.send(render(job), view=view_for(job), keys=tuple(f"job:{u}" for u in uids), batch=batch)
    more = p.get("more") or {}
    if more:
        await dm.send("-# " + ", ".join(f"+{k} more at {c}" for c, k in more.items())
                      + " (held by the weekly limit; `cn held` lists them)", keys=(batch,))


def _app_key(p: dict) -> tuple[str, ...]:
    return (f"app:{p['application_id']}",) if p.get("application_id") is not None else ()


async def _send_preview(dm: _DM, p: dict, notice_id) -> None:
    files = _files(p.get("screenshots"))
    if files:
        await dm.send(f"📝 **{p['company_name']}**: the filled form", files=files, keys=_app_key(p))
    parts = render_preview(p)
    for part in parts[:-1]:
        await dm.send(part, keys=_app_key(p))
    await dm.send(parts[-1], view=preview_view(p), keys=_app_key(p))


async def _send_needs_you(dm: _DM, p: dict, notice_id) -> None:
    head = f"🙋 **{p['company_name']}**: {p['title']}\n{p.get('reason', '')}"
    await dm.send(head[:LIMIT], files=_files((p.get("screenshots") or [])[:2]), keys=_app_key(p))
    if p.get("after_submit"):
        return   # finish it in the browser tab; the result DM follows
    for q in p.get("questions", []):
        await dm.send(f"❓ **{q['label']}**"[:LIMIT], view=question_view(p["application_id"], q), keys=_app_key(p))


async def _send_result(dm: _DM, p: dict, notice_id) -> None:
    """Submitted: the match DM says so and the fill's DMs go. Sent as its own
    DM only when it failed, or when there's no match DM left to edit."""
    if p.get("ok") and p.get("uid"):
        apps = [p["application_id"]] if p.get("application_id") is not None else []
        if await _mark_applied(dm, p["uid"], f"✅ **Applied** · {_day()} · sent by Crow's Nest", apps):
            return
    mark = "✅" if p.get("ok") else "⚠️"
    await dm.send(f"{mark} **{p['company_name']}**: {p['title']}\n{p.get('message', '')}"[:LIMIT],
                  files=_files([p.get("screenshot")]))


async def _send_applied(dm: _DM, p: dict, notice_id) -> None:
    """Applied by hand (logged from chat, which already said so): only the edit."""
    if not await _mark_applied(dm, p["uid"], f"✅ **Applied by hand** · {_day(p.get('applied'))}",
                               list(p.get("application_ids") or [])):
        log.info("no match DM to mark applied for %s", p["uid"])


async def _send_board_health(dm: _DM, p: dict, notice_id) -> None:
    lines = ["🩺 **Crow's Nest boards**"]
    lines += [f"⚠️ **{b['name']}** is down: {b['problem']}" for b in p.get("down", [])]
    lines += [f"✅ **{b['name']}** is back" for b in p.get("recovered", [])]
    for part in _chunks(lines):
        await dm.send(part)


async def _send_tracker_status(dm: _DM, p: dict, notice_id) -> None:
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
        await dm.send(part)


SENDERS = {"matches": _send_matches, "preview": _send_preview, "needs_you": _send_needs_you,
           "result": _send_result, "board_health": _send_board_health, "tracker_status": _send_tracker_status,
           "applied": _send_applied}


async def deliver(owner: discord.abc.Messageable, settings=None) -> int:
    """Send every pending notice; mark each delivered once fully sent.
    ``settings`` (its state.db) lets the DM tidy itself; without it nothing is recorded."""
    if bridge is None:
        return 0
    dm = _DM(owner, settings)
    sent = 0
    for notice in await asyncio.to_thread(bridge.pending_notices):
        send = SENDERS.get(str(notice.kind))
        if send is None:
            log.warning("crowsnest notice %s: unknown kind %r, left pending", notice.id, notice.kind)
            continue
        await send(dm, notice.payload, notice.id)
        await asyncio.to_thread(bridge.mark_delivered, notice.id)
        sent += 1
        log.info("delivered crowsnest %s notice %s", notice.kind, notice.id)
    return sent


DYNAMIC_ITEMS = (DecideButton, FavoriteButton, SubmitButton, AnswerSelect, AnswerButton)


def status() -> str | None:
    if bridge is None:
        return None
    try:
        return bridge.status()
    except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
        return f"crowsnest: status failed ({exc})"
