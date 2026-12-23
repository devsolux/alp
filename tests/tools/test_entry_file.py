"""Editing entries of MEMORY.md and USER.md, the same for both tools."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from alp.tools.memory_manage import MemoryManageTool
from alp.tools.user_profile_manage import UserProfileManageTool

NOTES = "# Notes\n\n- likes tea\n- lives in Rome\n- Romeo is a cat\n"


@pytest.fixture(params=[MemoryManageTool, UserProfileManageTool])
def tool_class(request):
    return request.param


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "NOTES.md"
    path.write_text(NOTES, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "params",
    [
        {"action": "remove"},
        {"action": "remove", "entry": "  "},
        {"action": "remove", "entry": None},
        {"action": "update", "new_entry": "X"},
        {"action": "update", "entry": "likes tea"},
        {"action": "update", "entry": "likes tea", "new_entry": "\n"},
        {"action": "add", "entry": " "},
    ],
)
def test_empty_entry_is_refused(tool_class, notes, params):
    result = tool_class(notes).execute(**params)
    assert result.success is False
    assert "cannot be empty" in result.content
    assert notes.read_text(encoding="utf-8") == NOTES


def test_remove_takes_only_the_whole_entry(tool_class, notes):
    result = tool_class(notes).execute(action="remove", entry="lives in Rome")
    assert result.success is True
    expected = "# Notes\n\n- likes tea\n- Romeo is a cat\n"
    assert notes.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("params", [{"action": "remove"}, {"action": "update"}])
def test_part_of_an_entry_changes_nothing_and_lists_the_matches(
    tool_class, notes, params
):
    result = tool_class(notes).execute(entry="Rome", new_entry="Paris", **params)
    assert result.success is False
    assert "Entry not found: Rome" in result.content
    assert "2 entries contain" in result.content
    assert "- lives in Rome\n- Romeo is a cat" in result.content
    assert notes.read_text(encoding="utf-8") == NOTES


def test_unknown_entry_is_not_found(tool_class, notes):
    result = tool_class(notes).execute(action="remove", entry="plays chess")
    assert result.success is False
    assert result.content == "Entry not found: plays chess"


def test_update_replaces_the_whole_entry(tool_class, notes):
    # The bullet may be part of what the model copies from ``read``.
    result = tool_class(notes).execute(
        action="update", entry="- lives in Rome", new_entry="- lives in Paris"
    )
    assert result.success is True
    assert notes.read_text(encoding="utf-8") == NOTES.replace("Rome\n", "Paris\n")


def test_identical_copies_are_one_entry(tool_class, notes):
    tool = tool_class(notes)
    tool.execute(action="add", entry="likes tea")
    result = tool.execute(action="remove", entry="likes tea")
    assert result.success is True
    assert "2 copies" in result.content
    assert "likes tea" not in notes.read_text(encoding="utf-8")


def test_entry_of_several_lines_is_removed_whole(tool_class, notes):
    tool = tool_class(notes)
    entry = "ships on Friday\nafter the review\n\nand the demo"
    assert tool.execute(action="add", entry=entry).success
    assert tool.execute(action="remove", entry="ships on Friday").success is False
    assert tool.execute(action="remove", entry=entry).success
    assert notes.read_text(encoding="utf-8") == NOTES


def test_plain_line_is_an_entry_and_a_heading_is_not(tool_class, notes):
    notes.write_text("# Me\nBackend engineer\nBerlin\n", encoding="utf-8")
    tool = tool_class(notes)
    assert tool.execute(action="remove", entry="Backend engineer").success
    assert tool.execute(action="remove", entry="# Me").success is False
    assert notes.read_text(encoding="utf-8") == "# Me\nBerlin\n"


def test_missing_file_is_reported(tool_class, tmp_path):
    result = tool_class(tmp_path / "none.md").execute(action="remove", entry="x")
    assert result.success is False
    assert "file does not exist" in result.content


def test_symlinked_file_stays_a_symlink(tool_class, notes, tmp_path):
    link = tmp_path / "link.md"
    link.symlink_to(notes)
    assert tool_class(link).execute(action="add", entry="new fact").success
    assert link.is_symlink()
    assert notes.read_text(encoding="utf-8") == NOTES + "- new fact\n"


def test_parallel_adds_keep_every_entry(tool_class, notes):
    def add(number: int) -> None:
        # Each call uses its own tool, as concurrent runs do.
        tool_class(notes).execute(action="add", entry=f"fact {number}")

    threads = [threading.Thread(target=add, args=(i,)) for i in range(30)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = notes.read_text(encoding="utf-8").splitlines()
    assert sorted(line for line in lines if "fact" in line) == sorted(
        f"- fact {i}" for i in range(30)
    )


def test_adds_from_two_processes_keep_every_entry(notes):
    script = (
        "import sys\n"
        "from alp.tools.memory_manage import MemoryManageTool\n"
        "tool = MemoryManageTool(sys.argv[1])\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "for i in range(50):\n"
        "    assert tool.execute(action='add', entry=f'{sys.argv[2]}{i}').success\n"
    )
    source_root = Path(__file__).resolve().parents[2] / "src"
    env = {**os.environ, "PYTHONPATH": str(source_root)}
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(notes), name],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for name in ("a", "b")
    ]
    try:
        for process in processes:
            assert process.stdout.readline() == "ready\n"
        for process in processes:
            process.stdin.write("go\n")
            process.stdin.flush()
        for process in processes:
            process.communicate(timeout=60)
            assert process.returncode == 0
    finally:
        for process in processes:
            process.kill()
            process.wait()
    lines = notes.read_text(encoding="utf-8").splitlines()
    added = {f"- {name}{i}" for name in ("a", "b") for i in range(50)}
    assert added <= set(lines)
