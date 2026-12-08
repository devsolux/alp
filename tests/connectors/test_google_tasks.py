"""Tests for GoogleTasksConnector: Google Tasks through Google's Tasks MCP server.

The MCP session is replaced with FakeGoogleMcp; no network access is needed.
Payload shapes follow the ``outputSchema`` of ``list_task_lists`` and
``list_tasks`` on ``tasksmcp.googleapis.com``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import alp.connectors.google_tasks as tasks_mod
from alp.connectors.google_mcp import clear_agent_tool_cache
from alp.connectors.google_tasks import GoogleTasksConnector
from alp.connectors.oauth import ReconnectRequiredError
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

_LISTS = {"taskLists": [{"id": "list1", "title": "My Tasks"}, {"id": "list2"}]}
_OPEN = {
    "id": "task1",
    "taskListId": "list1",
    "title": "Review PR #42",
    "description": "Check the auth middleware changes",
    "completed": False,
    "scheduledDate": "2026-11-20",
    "scheduledTime": "09:00",
    "deadlineDate": "2026-11-21",
    "lastModified": "2026-11-18T20:00:00Z",
    "link": "https://tasks.google.com/task/task1",
}
_DONE = {
    "id": "task2",
    "taskListId": "list2",
    "title": "Submit expense report",
    "completed": True,
    "lastModified": "2026-11-17T15:00:00Z",
}


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "google_tasks.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture()
def use_fake(monkeypatch: pytest.MonkeyPatch):
    def install(fake: FakeGoogleMcp) -> FakeGoogleMcp:
        monkeypatch.setattr(tasks_mod, "_tasks_mcp", lambda _path: fake)
        return fake

    return install


def test_registry_and_identity() -> None:
    ConnectorRegistry.register_value("google_tasks", GoogleTasksConnector)
    assert ConnectorRegistry.get("google_tasks") is GoogleTasksConnector
    connector = GoogleTasksConnector()
    assert connector.connector_id == "google_tasks"
    assert connector.display_name == "Google Tasks"
    assert connector.auth_type == "oauth"


def test_agent_tools_are_the_tasks_servers_tools(creds: str, use_fake) -> None:
    clear_agent_tool_cache()
    fake = use_fake(
        FakeGoogleMcp(
            {"create_task": {"id": "t9", "title": "Call Bob"}},
            tools=[
                mcp_tool("list_tasks", read_only=True),
                mcp_tool("create_task", read_only=False),
                mcp_tool("complete_task", read_only=False),
            ],
        )
    )

    tools = {
        t.spec.name: t
        for t in GoogleTasksConnector(credentials_path=creds).agent_tools()
    }

    assert {name: t.writes for name, t in tools.items()} == {
        "gtasks_list_tasks": False,
        "gtasks_create_task": True,
        "gtasks_complete_task": True,
    }
    result = tools["gtasks_create_task"].execute(title="Call Bob")
    assert json.loads(result.content) == {"id": "t9", "title": "Call Bob"}
    assert fake.calls == [("create_task", {"title": "Call Bob"}, False)]
    clear_agent_tool_cache()


def test_agent_tools_need_a_stored_token(tmp_path: Path, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp(tools=[mcp_tool("list_tasks")]))
    connector = GoogleTasksConnector(str(tmp_path / "google_tasks.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0


def test_connection_state_and_disconnect(tmp_path: Path) -> None:
    path = tmp_path / "google_tasks.json"
    connector = GoogleTasksConnector(str(path))
    path.write_text(json.dumps({"client_id": "cid"}))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()


def test_sync_yields_open_and_completed_tasks(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {"list_task_lists": _LISTS, "list_tasks": {"tasks": [_OPEN, _DONE]}}
        )
    )

    docs = list(GoogleTasksConnector(creds).sync())

    assert [d.doc_id for d in docs] == ["google_tasks:task1", "google_tasks:task2"]
    task, done = docs
    assert task.source == "google_tasks"
    assert task.source_id == "task1"
    assert task.doc_type == "task"
    assert task.title == "Review PR #42"
    assert task.timestamp == datetime(2026, 11, 18, 20, 0, tzinfo=UTC)
    assert task.url == "https://tasks.google.com/task/task1"
    assert task.content.splitlines() == [
        "Task: Review PR #42",
        "List: My Tasks",
        "Status: open",
        "Scheduled: 2026-11-20 09:00",
        "Deadline: 2026-11-21",
        "Notes: Check the auth middleware changes",
    ]
    assert task.metadata == {
        "task_list": "My Tasks",
        "task_list_id": "list1",
        "status": "needsAction",
        "due": "2026-11-21",
        "deadline_date": "2026-11-21",
        "scheduled_date": "2026-11-20",
    }
    # A list without a title is shown as Google's default list name.
    assert done.metadata["task_list"] == "Tasks"
    assert done.metadata["status"] == "completed"
    assert done.metadata["due"] == ""
    assert done.url is None
    assert "Status: completed" in done.content

    assert fake.args_of("list_task_lists") == [{"pageSize": 100}]
    assert fake.args_of("list_tasks") == [{"filter": {"state": "ALL"}, "pageSize": 100}]
    assert fake.closed is True


def test_sync_skips_deleted_and_id_less_tasks(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "list_task_lists": _LISTS,
                "list_tasks": {
                    "tasks": [{**_OPEN, "deleted": True}, {"title": "no id"}, _DONE]
                },
            }
        )
    )

    docs = list(GoogleTasksConnector(creds).sync())

    assert [d.source_id for d in docs] == ["task2"]


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 11, 18, 0, 0, tzinfo=UTC),
        datetime(2026, 11, 18, 3, 0, tzinfo=timezone(timedelta(hours=3))),
    ],
)
def test_sync_since_drops_tasks_modified_before_it(
    creds: str, use_fake, since: datetime
) -> None:
    use_fake(
        FakeGoogleMcp(
            {"list_task_lists": _LISTS, "list_tasks": {"tasks": [_OPEN, _DONE]}}
        )
    )

    docs = list(GoogleTasksConnector(creds).sync(since=since))

    assert [d.source_id for d in docs] == ["task1"]


def test_sync_accepts_a_naive_local_since(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {"list_task_lists": _LISTS, "list_tasks": {"tasks": [_OPEN, _DONE]}}
        )
    )
    since = datetime(2026, 11, 18, 12, 0)

    docs = list(GoogleTasksConnector(creds).sync(since=since))

    assert [d.source_id for d in docs] == ["task1"]


def test_sync_pages_and_reports_the_cursor_after_each_page(
    creds: str, use_fake
) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_task_lists": _LISTS,
                "list_tasks": [
                    {"tasks": [_OPEN], "nextPageToken": "t2"},
                    {"tasks": [_DONE]},
                ],
            }
        )
    )
    connector = GoogleTasksConnector(creds)
    cursors = []

    for _doc in connector.sync(cursor="t1"):
        cursors.append(connector.sync_status().cursor)

    assert cursors == [None, "t2"]
    assert connector.sync_status().cursor is None
    assert connector.sync_status().items_synced == 2
    assert [a.get("pageToken") for a in fake.args_of("list_tasks")] == ["t1", "t2"]


def test_auth_errors_stop_the_sync(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {"list_task_lists": ReconnectRequiredError("Google Tasks", "expired")}
        )
    )

    with pytest.raises(ReconnectRequiredError):
        list(GoogleTasksConnector(creds).sync())


def test_rest_api_helpers_are_gone() -> None:
    for name in ("_TASKS_API_BASE", "_tasks_api_get"):
        assert not hasattr(tasks_mod, name), name
