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

    async def send(self, text, view=None):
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
               SimpleNamespace(id=2, kind="preview", payload={})]
    fake = FakeBridge(notices)
    monkeypatch.setattr(crowsnest, "bridge", fake)
    owner = Owner()
    assert asyncio.run(crowsnest.deliver(owner)) == 1
    assert fake.delivered == [1]                       # the preview isn't rendered yet: stays pending
    texts = [t for t, _ in owner.sent]
    assert "1 new match" in texts[0] and texts[1].startswith("**88**") and "+3 more at Acme" in texts[2]
    assert asyncio.run(crowsnest.deliver(owner)) == 0  # nothing twice


def test_no_package_is_a_no_op(monkeypatch):
    monkeypatch.setattr(crowsnest, "bridge", None)
    assert not crowsnest.available() and crowsnest.status() is None
    assert asyncio.run(crowsnest.deliver(Owner())) == 0
