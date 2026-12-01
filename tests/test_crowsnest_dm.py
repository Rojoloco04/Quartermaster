"""The Crow's Nest match DM: rendering, delivery order, and the no-package case."""

import asyncio
from types import SimpleNamespace

import pytest

from quartermaster.discord_bot import crowsnest

JOB = {"uid": "acme:1", "company_name": "Acme", "title": "Firmware Engineer", "locations": ["Austin, TX", "Seattle, WA"],
       "url": "https://jobs.example.com/1", "score": 88, "reason": "Embedded C, early career.", "level": "new grad",
       "posted_base": "$120K-$150K", "other_uids": []}


class FakeBridge:
    def __init__(self, notices):
        self.notices, self.delivered = notices, []

    def pending_notices(self):
        return [n for n in self.notices if n.id not in self.delivered]

    def mark_delivered(self, notice_id):
        self.delivered.append(notice_id)


class Owner:
    def __init__(self):
        self.sent = []

    async def send(self, text, view=None, files=None):
        self.sent.append((text, view))


def test_render_has_score_company_meta_and_reason():
    text = crowsnest.render(JOB)
    assert text.startswith("**88** · **Acme**: Firmware Engineer")
    assert "Austin, TX / Seattle, WA · new grad · $120K-$150K" in text and "Embedded C" in text


def test_view_has_apply_skip_and_link():
    async def build():
        return crowsnest.view_for(JOB)

    view = asyncio.run(build())
    ids = [getattr(c, "custom_id", None) for c in view.children]
    assert "cn:apply:acme:1" in ids and "cn:skip:acme:1" in ids
    assert any(getattr(c, "url", None) == JOB["url"] for c in view.children)


def test_deliver_sends_matches_and_marks_them(monkeypatch):
    notices = [SimpleNamespace(id=1, kind="matches", payload={"jobs": [JOB], "more": {"Acme": 3}}),
               SimpleNamespace(id=2, kind="someday", payload={})]
    fake = FakeBridge(notices)
    monkeypatch.setattr(crowsnest, "bridge", fake)
    owner = Owner()
    assert asyncio.run(crowsnest.deliver(owner)) == 1
    assert fake.delivered == [1]                       # an unknown kind stays pending
    texts = [t for t, _ in owner.sent]
    assert "1 new match" in texts[0] and texts[1].startswith("**88**") and "+3 more at Acme" in texts[2]
    assert asyncio.run(crowsnest.deliver(owner)) == 0  # nothing twice


def test_no_package_is_a_no_op(monkeypatch):
    monkeypatch.setattr(crowsnest, "bridge", None)
    assert not crowsnest.available() and crowsnest.status() is None
    assert asyncio.run(crowsnest.deliver(Owner())) == 0


PREVIEW = {"application_id": 7, "preview_no": 2, "company_name": "Acme", "title": "Firmware Engineer",
           "url": "https://jobs.example.com/1", "changed": False, "expires_at": "2026-12-02T10:00",
           "fields": [{"label": "First Name", "value": "Ada", "source": "answers"},
                      {"label": "Why Acme?", "value": "Line one.\nLine two.", "source": "drafted"},
                      {"label": "Employed here before?", "value": "No", "source": "owner"}],
           "empty": ["Cover Letter"], "screenshots": ["/nonexistent.png"]}


def test_preview_shows_every_field_and_flags_drafted():
    text = "\n".join(crowsnest.render_preview(PREVIEW))
    assert "**First Name**: Ada" in text and "> Line one." in text and "> Line two." in text
    assert "**Why Acme?** · ✍️ *drafted*" in text and "*you answered*" in text
    assert "Left empty: Cover Letter" in text and "Nothing is sent until you press Submit" in text


def test_preview_buttons_carry_the_preview_number():
    async def build():
        return crowsnest.preview_view(PREVIEW)

    ids = [getattr(c, "custom_id", None) for c in asyncio.run(build()).children]
    assert "cn:submit:7:2" in ids and "cn:cancel:7:2" in ids


def test_questions_get_a_select_or_a_text_box():
    async def build():
        return (crowsnest.question_view(7, {"field": "question_1", "options": ["Yes", "No"]}),
                crowsnest.question_view(7, {"field": "question_2", "options": []}))

    choice, text = asyncio.run(build())
    assert choice.children[0].custom_id == "cn:pick:7:question_1" and len(choice.children[0].item.options) == 2
    assert text.children[0].custom_id == "cn:ask:7:question_2"


def test_deliver_preview_needs_you_and_result(monkeypatch):
    notices = [SimpleNamespace(id=1, kind="preview", payload=PREVIEW),
               SimpleNamespace(id=2, kind="needs_you", payload={
                   "application_id": 7, "company_name": "Acme", "title": "T", "reason": "Required: SAT",
                   "after_submit": False, "questions": [{"field": "q", "label": "SAT score", "options": []}]}),
               SimpleNamespace(id=3, kind="result", payload={"company_name": "Acme", "title": "T", "ok": True,
                                                             "message": "Submitted."})]
    fake = FakeBridge(notices)
    monkeypatch.setattr(crowsnest, "bridge", fake)
    owner = Owner()
    assert asyncio.run(crowsnest.deliver(owner)) == 3 and fake.delivered == [1, 2, 3]
    texts = [t for t, _ in owner.sent]
    assert texts[0].startswith("📝 **Ready to submit**") and owner.sent[0][1] is not None   # no files: no image DM
    assert any("❓ **SAT score**" in t for t in texts) and texts[-1].startswith("✅ **Acme**")


def test_deliver_board_health(monkeypatch):
    fake = FakeBridge([SimpleNamespace(id=4, kind="board_health", payload={
        "down": [{"company": "acme", "name": "Acme", "problem": "0 jobs 2 scans in a row"}],
        "recovered": [{"company": "globex", "name": "Globex"}]})])
    monkeypatch.setattr(crowsnest, "bridge", fake)
    owner = Owner()
    assert asyncio.run(crowsnest.deliver(owner)) == 1 and fake.delivered == [4]
    [(text, _)] = owner.sent
    assert "**Acme** is down: 0 jobs 2 scans in a row" in text and "**Globex** is back" in text


def test_deliver_tracker_status(monkeypatch):
    fake = FakeBridge([SimpleNamespace(id=5, kind="tracker_status", payload={
        "updated": [{"company": "Stripe", "role": "SWE", "old": "Applied", "new": "Interviewing",
                     "subject": "Next steps"}],
        "unmatched": [{"company": "Apple", "kind": "rejection", "why": "not on the tracker", "subject": "Update"}]})])
    monkeypatch.setattr(crowsnest, "bridge", fake)
    owner = Owner()
    assert asyncio.run(crowsnest.deliver(owner)) == 1
    [(text, _)] = owner.sent
    assert "**Stripe**: SWE: Applied → **Interviewing**" in text and "**Apple** (rejection): not on the tracker" in text
