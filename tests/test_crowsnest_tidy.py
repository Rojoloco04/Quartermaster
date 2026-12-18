"""The Crow's Nest DM tidies itself: Skip deletes the match, an applied job's
match is edited to say so and its fill's DMs go, a scan's header goes once
every match under it is decided."""

import asyncio
from itertools import count
from types import SimpleNamespace

import discord

from quartermaster.discord_bot import crowsnest

JOB = {"uid": "acme:1", "other_uids": ["acme:2"], "company_name": "Acme", "title": "Firmware Engineer",
       "locations": ["Austin, TX"], "url": "https://jobs.example.com/1", "score": 88, "reason": "Embedded C."}
JOB2 = {**JOB, "uid": "acme:3", "other_uids": [], "title": "Tools Engineer", "score": 80}
_ids = count(100)


class Msg:
    def __init__(self, channel, content, view=None):
        self.id, self.channel, self.content = next(_ids), channel, content
        self.components = [SimpleNamespace(children=list(view.children))] if view else []

    async def edit(self, content=None, view=...):
        self.content = content
        if view is None:
            self.components = []

    async def delete(self):
        self.channel.messages.pop(self.id, None)


class Channel:
    id = 1

    def __init__(self):
        self.messages = {}

    async def fetch_message(self, message_id):
        if message_id not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "gone")
        return self.messages[message_id]

    def get_partial_message(self, message_id):
        return SimpleNamespace(delete=lambda: self._delete(message_id),
                               edit=lambda **kw: self._edit(message_id, **kw))

    async def _delete(self, message_id):
        if message_id not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "gone")
        self.messages.pop(message_id)

    async def _edit(self, message_id, content=None, view=None):
        m = self.messages[message_id]
        m.content = content
        m.components = [SimpleNamespace(children=list(view.children))] if view and view.children else []

    async def history(self, limit=100):
        for m in reversed(list(self.messages.values())[-limit:]):
            yield m

    def texts(self):
        return [m.content for m in self.messages.values()]


class Owner:
    def __init__(self):
        self.dm_channel = Channel()

    async def send(self, content, view=None, files=None):
        m = Msg(self.dm_channel, content, view)
        self.dm_channel.messages[m.id] = m
        return m


class FakeBridge:
    def __init__(self, notices):
        self.notices, self.delivered, self.decided = notices, [], []

    def pending_notices(self):
        return [n for n in self.notices if n.id not in self.delivered]

    def mark_delivered(self, notice_id):
        self.delivered.append(notice_id)

    def decide(self, uid, action):
        self.decided.append((uid, action))
        return "ok"


def _deliver(monkeypatch, owner, settings, *notices):
    fake = FakeBridge(list(notices))
    monkeypatch.setattr(crowsnest, "bridge", fake)
    asyncio.run(crowsnest.deliver(owner, settings))
    return fake


def _settings(tmp_path):
    return SimpleNamespace(db_path=tmp_path / "state.db")


def _match_msg(owner, title):
    return next(m for m in owner.dm_channel.messages.values() if title in m.content)


def _press_skip(owner, settings, msg, uid):
    async def edit_original_response(**kw):
        raise AssertionError("a good skip deletes, it doesn't edit")

    interaction = SimpleNamespace(client=SimpleNamespace(settings=settings), message=msg, channel=owner.dm_channel,
                                  edit_original_response=edit_original_response)
    asyncio.run(crowsnest._skip(interaction, uid))


def test_skip_deletes_the_match_and_the_header_after_the_last(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    fake = _deliver(monkeypatch, owner, settings,
                    SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB, JOB2], "more": {"Acme": 2}}))
    assert len(owner.dm_channel.messages) == 4      # header, two matches, "+2 more"
    _press_skip(owner, settings, _match_msg(owner, "Firmware"), "acme:1")
    assert fake.decided == [("acme:1", "skip")]
    texts = owner.dm_channel.texts()
    assert len(texts) == 3 and not any("Firmware" in t for t in texts) and "new matches" in texts[0]
    _press_skip(owner, settings, _match_msg(owner, "Tools"), "acme:3")
    assert owner.dm_channel.messages == {}           # nothing left waiting: the header and "+K more" went too


def test_submitted_edits_the_match_and_clears_the_fill(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB], "more": {}}))
    match = _match_msg(owner, "Firmware")
    match.content += "\n✅ Filling Acme: Firmware Engineer. The preview comes next."   # what Apply's press left
    _deliver(monkeypatch, owner, settings,
             SimpleNamespace(id=2, kind="needs_you", payload={
                 "application_id": 7, "uid": "acme:1", "company_name": "Acme", "title": "T", "reason": "SAT?",
                 "after_submit": False, "questions": [{"field": "q", "label": "SAT score", "options": []}]}),
             SimpleNamespace(id=3, kind="preview", payload={
                 "application_id": 7, "uid": "acme:1", "preview_no": 1, "company_name": "Acme", "title": "T",
                 "fields": [{"label": "Name", "value": "Ada", "source": "answers"}], "screenshots": []}))
    assert len(owner.dm_channel.messages) == 5
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=4, kind="result", payload={
        "application_id": 7, "uid": "acme:1", "company_name": "Acme", "title": "Firmware Engineer", "ok": True,
        "message": "Submitted."}))
    [left] = owner.dm_channel.messages.values()      # no header, no questions, no preview, no result DM
    assert left is match and left.components == []
    assert left.content.startswith("**88** · **Acme**: Firmware Engineer") and "Filling" not in left.content
    assert left.content.splitlines()[-1].startswith("✅ **Applied** · ")


def test_applied_by_hand_marks_a_merged_req_too(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings,
             SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB, JOB2], "more": {}}))
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=2, kind="applied", payload={
        "uid": "acme:2", "applied": "2026-12-17", "application_ids": [], "by_hand": True}))   # an other_uid
    match = _match_msg(owner, "Firmware")
    assert match.content.endswith("✅ **Applied by hand** · Dec 17") and match.components == []
    assert len(owner.dm_channel.messages) == 3       # Tools still waits, so the header stays


def test_a_match_sent_before_recording_is_found_by_its_button(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, None, SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB], "more": {}}))
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=2, kind="applied", payload={
        "uid": "acme:1", "application_ids": [], "by_hand": True}))
    assert _match_msg(owner, "Firmware").content.splitlines()[-1].startswith("✅ **Applied by hand**")


def test_a_result_with_nothing_to_edit_is_sent(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=1, kind="result", payload={
        "application_id": 9, "uid": "acme:9", "company_name": "Acme", "title": "T", "ok": True,
        "message": "Submitted."}))
    assert owner.dm_channel.texts() == ["✅ **Acme**: T\nSubmitted."]
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=2, kind="result", payload={
        "application_id": 9, "uid": "acme:9", "company_name": "Acme", "title": "T", "ok": False,
        "message": "The form changed."}))
    assert owner.dm_channel.texts()[-1].startswith("⚠️ **Acme**")


GLOBEX = [{**JOB, "uid": f"globex:{i}", "other_uids": [], "company_name": "Globex", "title": f"Firmware Engineer {i}",
          "score": 90 - i, "url": f"https://jobs.example.com/globex/{i}"} for i in range(1, 8)]


def _press_in_group(owner, settings, msg, uid, action):
    interaction = SimpleNamespace(client=SimpleNamespace(settings=settings), message=msg, channel=owner.dm_channel)
    asyncio.run(crowsnest._decide_in_group(interaction, settings, uid, action))


def _buttons(msg):
    return [c.custom_id for row in msg.components for c in row.children if getattr(c, "custom_id", None)]


def test_a_busy_company_is_grouped_five_to_a_message(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings,
             SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB, *GLOBEX], "more": {}}))
    texts = owner.dm_channel.texts()
    assert len(texts) == 4                              # header, Acme alone, Globex 1-5, Globex 6-7
    assert texts[1].startswith("**88** · **Acme**")    # under COMPACT_AT: the usual message
    first = next(m for m in owner.dm_channel.messages.values() if m.content.startswith("🏢 **Globex**"))
    assert "**1** · **89** Firmware Engineer 1" in first.content and "Firmware Engineer 6" not in first.content
    assert len(_buttons(first)) == 20 and "cn:fav:globex:3" in _buttons(first)   # Apply, Skip, Closed, star x5


def test_skip_and_apply_change_only_that_job(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    fake = _deliver(monkeypatch, owner, settings,
                    SimpleNamespace(id=1, kind="matches", payload={"jobs": GLOBEX[:3], "more": {}}))
    group = next(m for m in owner.dm_channel.messages.values() if m.content.startswith("🏢"))
    _press_in_group(owner, settings, group, "globex:2", "skip")
    assert fake.decided == [("globex:2", "skip")]
    assert "Firmware Engineer 2" not in group.content and "**3** · **87** Firmware Engineer 3" in group.content
    assert "cn:apply:globex:2" not in _buttons(group) and "cn:apply:globex:1" in _buttons(group)
    _press_in_group(owner, settings, group, "globex:1", "apply")
    assert "✅ ok" in group.content and "cn:apply:globex:1" not in _buttons(group)
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=2, kind="applied", payload={
        "uid": "globex:1", "applied": "2026-12-17", "application_ids": [], "by_hand": True}))
    assert "✅ **Applied by hand** · Dec 17" in group.content and "✅ ok" not in group.content
    assert len(owner.dm_channel.messages) == 2           # header still: job 3 waits
    _press_in_group(owner, settings, group, "globex:3", "skip")
    assert list(owner.dm_channel.messages.values()) == [group]   # header gone, the applied job stays
    assert group.content.count("Firmware Engineer") == 1


def test_a_group_with_nothing_left_is_deleted(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings,
             SimpleNamespace(id=1, kind="matches", payload={"jobs": GLOBEX[:3], "more": {}}))
    group = next(m for m in owner.dm_channel.messages.values() if m.content.startswith("🏢"))
    for uid in ("globex:1", "globex:2", "globex:3"):
        _press_in_group(owner, settings, group, uid, "skip")
    assert owner.dm_channel.messages == {}


def test_closed_removes_the_job_like_skip(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    fake = _deliver(monkeypatch, owner, settings,
                    SimpleNamespace(id=1, kind="matches", payload={"jobs": GLOBEX[:3], "more": {}}))
    group = next(m for m in owner.dm_channel.messages.values() if m.content.startswith("🏢"))
    assert "cn:gone:globex:1" in _buttons(group)
    _press_in_group(owner, settings, group, "globex:1", "gone")
    assert fake.decided == [("globex:1", "gone")] and "Firmware Engineer 1" not in group.content


def _star(owner, settings, msg, uid, why):
    sent = []

    async def followup(text, **kw):
        sent.append(text)

    interaction = SimpleNamespace(client=SimpleNamespace(settings=settings), message=msg, channel=owner.dm_channel,
                                  followup=SimpleNamespace(send=followup))
    asyncio.run(crowsnest._star(interaction, uid, why))
    return sent


class StarBridge(FakeBridge):
    def favorite(self, uid, why=""):
        self.starred = (uid, why)
        return "Favorite"


def test_a_star_shows_under_its_job_and_the_buttons_stay(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=1, kind="matches", payload={"jobs": GLOBEX[:3], "more": {}}))
    fake = StarBridge([])
    monkeypatch.setattr(crowsnest, "bridge", fake)
    group = next(m for m in owner.dm_channel.messages.values() if m.content.startswith("🏢"))
    assert _star(owner, settings, group, "globex:2", "Real RTOS work") == []
    assert fake.starred == ("globex:2", "Real RTOS work")
    lines = group.content.splitlines()
    assert lines[lines.index(next(x for x in lines if "Firmware Engineer 2" in x)) + 2] == "⭐ **Favorite**: Real RTOS work"
    assert "cn:apply:globex:2" in _buttons(group)          # a star decides nothing


def test_a_star_on_a_single_match_survives_the_applied_edit(tmp_path, monkeypatch):
    owner, settings = Owner(), _settings(tmp_path)
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB], "more": {}}))
    monkeypatch.setattr(crowsnest, "bridge", StarBridge([]))
    match = _match_msg(owner, "Firmware")
    _star(owner, settings, match, "acme:1", "")
    assert match.content.splitlines()[-1] == "⭐ **Favorite**"
    _deliver(monkeypatch, owner, settings, SimpleNamespace(id=2, kind="applied", payload={
        "uid": "acme:1", "applied": "2026-12-17", "application_ids": [], "by_hand": True}))
    assert match.content.splitlines()[-2:] == ["⭐ **Favorite**", "✅ **Applied by hand** · Dec 17"]
