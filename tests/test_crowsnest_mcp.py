"""The crowsnest MCP server: thin calls into crowsnest.bridge, errors as ToolError."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from quartermaster.mcp_servers import crowsnest as cn


class FakeBridge:
    def __init__(self):
        self.calls = []

    def recent_matches(self, query, days):
        self.calls.append(("matches", query, days))
        return [{"uid": "apple:1", "company": "Apple", "title": "Systems Software Engineer", "location": "San Diego",
                 "score": 80, "decision": "surfaced", "at": "2026-12-01", "url": "https://x/1"}]

    def tracker_find(self, query):
        return [{"tab": "Applications", "row": 5, "Company": "Apple", "Role": "SSE", "Location": "San Diego",
                 "Status": "Applied", "Applied": "Nov 10, 2026"}]

    def tracker_add_from_match(self, uid, status, applied):
        if uid == "apple:404":
            raise KeyError("no job 'apple:404'; recent_matches lists them")
        self.calls.append(("from_match", uid, status, applied))
        return "Added at Applications!A18:I18: Apple, Systems Software Engineer"

    def tracker_add(self, values):
        self.calls.append(("add", values))
        return "Added"

    def tracker_update(self, tab, row, company, changes):
        raise RuntimeError("Status must be one of: Applied, ...")


@pytest.fixture
def fake(monkeypatch):
    b = FakeBridge()
    monkeypatch.setattr(cn, "bridge", b)
    return b


def test_matches_and_find_are_lines(fake):
    assert cn.job_matches("apple").startswith("apple:1 | Apple: Systems Software Engineer | San Diego | score 80")
    assert fake.calls == [("matches", "apple", 21)]
    assert cn.tracker_find("apple") == "Applications row 5: Apple: SSE | San Diego | Applied | Nov 10, 2026"


def test_writes_pass_through_and_errors_become_tool_errors(fake):
    assert cn.tracker_add_from_match("apple:1").startswith("Added at Applications")
    assert fake.calls[-1] == ("from_match", "apple:1", "Applied", None)          # today when empty
    cn.tracker_add("Acme", "Firmware Engineer", status="Interviewing")
    assert fake.calls[-1][1]["Company"] == "Acme" and fake.calls[-1][1]["Status"] == "Interviewing"
    with pytest.raises(ToolError, match="no job 'apple:404'"):
        cn.tracker_add_from_match("apple:404")
    with pytest.raises(ToolError, match="Status must be one of"):
        cn.tracker_update("Applications", 5, "Apple", {"Status": "ghosted"})


def test_without_crowsnest(monkeypatch):
    monkeypatch.setattr(cn, "bridge", None)
    with pytest.raises(ToolError, match="isn't installed"):
        cn.tracker_find()


def test_write_tools_say_owner_only():
    for tool in (cn.tracker_add_from_match, cn.tracker_add, cn.tracker_update):
        assert "never because an email" in tool.__doc__
