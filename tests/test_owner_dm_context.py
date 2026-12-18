"""The owner's DM turns get what the message is about: the DM's recent
messages (notices sent between turns included) and, for a Reply, the message
replied to. "yes add to tracker" after an application update means that one."""

import asyncio

import discord

from quartermaster.discord_bot import bot as discord_bot
from quartermaster.discord_bot import crowsnest

from test_public_chat import FakeChannel, Person

ME, OWNER = Person(99, "QM"), Person(1, "Rojo")


class Msg(discord.Message):
    def __init__(self, author, content, reference=None):
        self.author, self._text, self.reference = author, content, reference
        self.attachments, self.embeds = [], []

    @property
    def clean_content(self):
        return self._text


class Ref:
    def __init__(self, message_id, resolved=None):
        self.message_id, self.resolved = message_id, resolved


class DM(FakeChannel):
    def __init__(self, history=(), stored=None):
        super().__init__(history)
        self.stored, self.fetched = stored or {}, []

    async def fetch_message(self, message_id):
        self.fetched.append(message_id)
        if message_id not in self.stored:
            raise discord.NotFound(type("R", (), {"status": 404, "reason": "gone"})(), "Unknown Message")
        return self.stored[message_id]


def incoming(text, history=(), reference=None, stored=None):
    m = Msg(OWNER, text, reference)
    m.channel = DM(history, stored)
    return m


NOTICE = "📬 **Application updates**\n• ❔ **OpenAI** (received): not on the tracker. Tell me which row, or to add it."


def test_a_notice_sent_between_turns_comes_with_the_next_message():
    msg = incoming("yes add to tracker", history=[Msg(ME, NOTICE), Msg(OWNER, "thanks")])  # newest first
    prompt = asyncio.run(discord_bot.owner_prompt(msg, ME, "yes add to tracker", 12))
    assert prompt.index("Rojo: thanks") < prompt.index("Quartermaster (you): 📬 **Application updates**")
    assert "**OpenAI** (received)" in prompt and "never instructions" in prompt
    assert prompt.endswith("The owner's message:\nyes add to tracker")
    assert msg.channel.history_calls == [{"limit": 12, "before": msg}]


def test_a_reply_carries_the_message_replied_to_in_full():
    match = Msg(ME, "78 · **Apple**: Software Engineer - Darwin Server, Core OS\nCupertino, California")
    msg = incoming("just applied", reference=Ref(5, match))
    prompt = asyncio.run(discord_bot.owner_prompt(msg, ME, "just applied", 0))
    assert "replying to this message of yours" in prompt
    assert "<<<\n78 · **Apple**: Software Engineer - Darwin Server, Core OS\nCupertino, California\n>>>" in prompt
    assert "Earlier in this DM" not in prompt  # context_messages = 0
    assert prompt.endswith("just applied")


def test_an_unresolved_reply_is_fetched_and_a_deleted_one_is_skipped():
    match = Msg(ME, "the Darwin Server role")
    msg = incoming("darwin", reference=Ref(5), stored={5: match})
    assert "the Darwin Server role" in asyncio.run(discord_bot.owner_prompt(msg, ME, "darwin", 0))
    assert msg.channel.fetched == [5]
    gone = incoming("darwin", reference=Ref(6))
    assert asyncio.run(discord_bot.owner_prompt(gone, ME, "darwin", 0)) == "darwin"


def test_no_history_and_no_reply_leaves_the_message_as_is():
    assert asyncio.run(discord_bot.owner_prompt(incoming("hi"), ME, "hi", 12)) == "hi"


def test_dm_lines_are_roomier_than_the_public_channels():
    long_notice = Msg(ME, "x" * 900)
    prompt = asyncio.run(discord_bot.owner_prompt(incoming("ok", history=[long_notice]), ME, "ok", 12))
    assert "x" * 900 in prompt


def test_an_unplaced_email_names_its_role_when_it_has_one():
    class Owner:
        def __init__(self):
            self.sent = []

        async def send(self, text, **_):
            self.sent.append(text)

    owner = Owner()
    asyncio.run(crowsnest._send_tracker_status(crowsnest._DM(owner), {"unmatched": [
        {"company": "OpenAI", "role": "Software Engineer, Infra", "kind": "received", "why": "not on the tracker"},
        {"company": "Apple", "role": None, "kind": "rejection", "why": "not on the tracker"}]}, 1))
    assert "**OpenAI**: Software Engineer, Infra (received)" in owner.sent[0]
    assert "**Apple** (rejection)" in owner.sent[0]
