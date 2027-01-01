"""Tests for the apply_patch tool."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from alp.tools.apply_patch import ApplyPatchTool


class TestApplyPatchTool:
    def test_spec(self):
        tool = ApplyPatchTool()
        assert tool.spec.name == "apply_patch"
        assert tool.spec.category == "filesystem"
        assert "file:write" in tool.spec.required_capabilities

    def test_no_patch_provided(self):
        tool = ApplyPatchTool()
        result = tool.execute(patch="")
        assert result.success is False
        assert "No patch provided" in result.content

    def test_simple_one_hunk_patch(self, tmp_path):
        f = tmp_path / "hello.txt"
        f.write_text("line1\nline2\nline3\n", encoding="utf-8")
        patch = (
            "--- a/hello.txt\n"
            "+++ b/hello.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " line1\n"
            "-line2\n"
            "+line2_modified\n"
            " line3\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert result.metadata["hunks_applied"] == 1
        content = f.read_text(encoding="utf-8")
        assert "line2_modified" in content
        assert "line2\n" not in content

    def test_multi_hunk_patch(self, tmp_path):
        f = tmp_path / "multi.txt"
        f.write_text(
            "alpha\nbeta\ngamma\ndelta\nepsilon\nzeta\neta\ntheta\n",
            encoding="utf-8",
        )
        patch = (
            "--- a/multi.txt\n"
            "+++ b/multi.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " alpha\n"
            "-beta\n"
            "+BETA\n"
            " gamma\n"
            "@@ -6,3 +6,3 @@\n"
            " zeta\n"
            "-eta\n"
            "+ETA\n"
            " theta\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert result.metadata["hunks_applied"] == 2
        content = f.read_text(encoding="utf-8")
        assert "BETA" in content
        assert "ETA" in content
        assert "beta" not in content
        lines = content.splitlines()
        assert "eta" not in lines

    def test_context_mismatch_error(self, tmp_path):
        f = tmp_path / "mismatch.txt"
        f.write_text("aaa\nbbb\nccc\n", encoding="utf-8")
        patch = (
            "--- a/mismatch.txt\n"
            "+++ b/mismatch.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " aaa\n"
            "-WRONG_CONTENT\n"
            "+replaced\n"
            " ccc\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is False
        assert "mismatch" in result.content.lower()

    def test_backup_creation(self, tmp_path):
        f = tmp_path / "backup_me.txt"
        f.write_text("original\ncontent\n", encoding="utf-8")
        patch = (
            "--- a/backup_me.txt\n"
            "+++ b/backup_me.txt\n"
            "@@ -1,2 +1,2 @@\n"
            " original\n"
            "-content\n"
            "+new_content\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=True)
        assert result.success is True
        assert "backup_path" in result.metadata
        bak = tmp_path / "backup_me.txt.bak"
        assert bak.exists()
        assert bak.read_text(encoding="utf-8") == "original\ncontent\n"
        assert "new_content" in f.read_text(encoding="utf-8")

    def test_backup_disabled(self, tmp_path):
        f = tmp_path / "no_bak.txt"
        f.write_text("hello\nworld\n", encoding="utf-8")
        patch = (
            "--- a/no_bak.txt\n"
            "+++ b/no_bak.txt\n"
            "@@ -1,2 +1,2 @@\n"
            "-hello\n"
            "+goodbye\n"
            " world\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert "backup_path" not in result.metadata
        bak = tmp_path / "no_bak.txt.bak"
        assert not bak.exists()

    def test_blocks_sensitive_files(self, tmp_path):
        f = tmp_path / ".env"
        f.write_text("SECRET=foo\n", encoding="utf-8")
        patch = "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-SECRET=foo\n+SECRET=bar\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f))
        assert result.success is False
        assert "sensitive" in result.content.lower()

    @pytest.mark.parametrize(
        "alias_name,target_name", [("notes.txt", ".env"), (".env", "notes.txt")]
    )
    @pytest.mark.parametrize("explicit_path", [True, False])
    def test_blocks_symlink_alias_to_sensitive_file(
        self, tmp_path, alias_name, target_name, explicit_path
    ):
        sensitive = tmp_path / target_name
        sensitive.write_text("SECRET=foo\n", encoding="utf-8")
        alias = tmp_path / alias_name
        try:
            alias.symlink_to(sensitive)
        except OSError:
            pytest.skip("filesystem does not permit creating symlinks")
        patch = f"--- {alias}\n+++ {alias}\n@@ -1 +1 @@\n-SECRET=foo\n+SECRET=bar\n"

        result = ApplyPatchTool().execute(
            patch=patch, path=str(alias) if explicit_path else None
        )

        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert sensitive.read_text(encoding="utf-8") == "SECRET=foo\n"
        assert not alias.with_suffix(alias.suffix + ".bak").exists()

    def test_auto_detect_path_from_patch_header(self, tmp_path):
        f = tmp_path / "auto.txt"
        f.write_text("one\ntwo\nthree\n", encoding="utf-8")
        patch = (
            f"--- a/auto.txt\n+++ b/{f}\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"
        )
        tool = ApplyPatchTool()
        # No explicit path — should auto-detect from +++ header
        result = tool.execute(patch=patch, backup=False)
        assert result.success is True
        assert "TWO" in f.read_text(encoding="utf-8")

    def test_malformed_patch(self):
        tool = ApplyPatchTool()
        result = tool.execute(patch="this is not a patch at all")
        assert result.success is False
        lower = result.content.lower()
        assert "malformed" in lower or "no hunks" in lower

    def test_file_not_found(self):
        tool = ApplyPatchTool()
        patch = (
            "--- a/nonexistent.txt\n+++ b/nonexistent.txt\n@@ -1 +1 @@\n-old\n+new\n"
        )
        result = tool.execute(patch=patch, path="/nonexistent/path/file.txt")
        assert result.success is False
        assert "not found" in result.content.lower()

    def test_addition_only_hunk(self, tmp_path):
        f = tmp_path / "add_only.txt"
        f.write_text("first\nsecond\n", encoding="utf-8")
        patch = (
            "--- a/add_only.txt\n"
            "+++ b/add_only.txt\n"
            "@@ -1,2 +1,3 @@\n"
            " first\n"
            "+inserted\n"
            " second\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        content = f.read_text(encoding="utf-8")
        assert content == "first\ninserted\nsecond\n"

    def test_removal_only_hunk(self, tmp_path):
        f = tmp_path / "del_only.txt"
        f.write_text("keep\nremove_me\nkeep_too\n", encoding="utf-8")
        patch = (
            "--- a/del_only.txt\n"
            "+++ b/del_only.txt\n"
            "@@ -1,3 +1,2 @@\n"
            " keep\n"
            "-remove_me\n"
            " keep_too\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        content = f.read_text(encoding="utf-8")
        assert content == "keep\nkeep_too\n"

    def test_create_new_file_from_dev_null_patch(self, tmp_path):
        new_file = tmp_path / "test_new_file.txt"
        patch = (
            "--- /dev/null\n"
            "+++ b/test_new_file.txt\n"
            "@@ -0,0 +1,2 @@\n"
            "+line one\n"
            "+line two\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(new_file))
        assert result.success is True
        assert new_file.exists()
        assert new_file.read_text(encoding="utf-8") == "line one\nline two\n"
        assert "backup_path" not in result.metadata

    def test_create_new_file_auto_detect_path_nested_dirs(self, tmp_path):
        nested_file = tmp_path / "sub" / "dir" / "created.txt"
        patch = (
            f"--- /dev/null\n+++ b/{nested_file}\n@@ -0,0 +1,1 @@\n+created content\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch)
        assert result.success is True
        assert nested_file.exists()
        assert nested_file.read_text(encoding="utf-8") == "created content\n"

    def test_patch_empty_file_with_old_start_zero(self, tmp_path):
        empty_file = tmp_path / "empty.txt"
        empty_file.write_text("", encoding="utf-8")
        patch = (
            "--- a/empty.txt\n"
            "+++ b/empty.txt\n"
            "@@ -0,0 +1,2 @@\n"
            "+first line\n"
            "+second line\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(empty_file), backup=True)
        assert result.success is True
        assert empty_file.read_text(encoding="utf-8") == "first line\nsecond line\n"
        bak = tmp_path / "empty.txt.bak"
        assert bak.exists()
        assert bak.read_text(encoding="utf-8") == ""

    def test_create_file_crlf_line_endings(self, tmp_path):
        target = tmp_path / "crlf_new.txt"
        patch = (
            "--- /dev/null\r\n"
            "+++ b/crlf_new.txt\r\n"
            "@@ -0,0 +1,2 @@\r\n"
            "+line1\r\n"
            "+line2\r\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(target), backup=False)
        assert result.success is True
        with open(target, "rb") as f:
            raw_bytes = f.read()
        assert raw_bytes == b"line1\r\nline2\r\n"

    @pytest.mark.parametrize(
        "header",
        [
            "--- /dev/null\n",
            "--- a/dev/null\n",
            "--- /dev/null\t2026-01-01 00:00:00.000000000 +0000\n",
            "--- dev/null\n",
        ],
    )
    def test_create_new_file_dev_null_variants(self, tmp_path, header):
        f = tmp_path / "variant.txt"
        patch = f"{header}+++ b/variant.txt\n@@ -0,0 +1,1 @@\n+variant content\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "variant content\n"

    def test_create_sensitive_file_blocked(self, tmp_path):
        env_file = tmp_path / ".env"
        patch = "--- /dev/null\n+++ b/.env\n@@ -0,0 +1,1 @@\n+SECRET=123\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(env_file))
        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert not env_file.exists()

    def test_creation_patch_does_not_modify_existing_file(self, tmp_path):
        target = tmp_path / "existing.txt"
        target.write_text("original content\n", encoding="utf-8")
        patch = "--- /dev/null\n+++ b/existing.txt\n@@ -0,0 +1 @@\n+new content\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is False
        assert "already exists" in result.content
        assert target.read_text(encoding="utf-8") == "original content\n"
        assert not (tmp_path / "existing.txt.bak").exists()

    def test_creation_preserves_file_created_by_another_writer(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / "raced.txt"
        original_mkdir = Path.mkdir

        def create_directory_and_racing_file(directory, *args, **kwargs):
            original_mkdir(directory, *args, **kwargs)
            target.write_text("another writer\n", encoding="utf-8")

        monkeypatch.setattr(Path, "mkdir", create_directory_and_racing_file)
        patch = "--- /dev/null\n+++ b/raced.txt\n@@ -0,0 +1 @@\n+new content\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is False
        assert target.read_text(encoding="utf-8") == "another writer\n"

    @pytest.mark.parametrize(
        "old_start,expected",
        [
            (0, "inserted\none\ntwo\n"),
            (1, "one\ninserted\ntwo\n"),
            (2, "one\ntwo\ninserted\n"),
        ],
    )
    def test_insertion_only_hunk_uses_boundary_position(
        self, tmp_path, old_start, expected
    ):
        target = tmp_path / "insert.txt"
        target.write_text("one\ntwo\n", encoding="utf-8")
        patch = (
            "--- a/insert.txt\n+++ b/insert.txt\n"
            f"@@ -{old_start},0 +{old_start + 1} @@\n+inserted\n"
        )

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == expected

    def test_multiple_insertion_hunks_account_for_offset(self, tmp_path):
        target = tmp_path / "multiple.txt"
        target.write_text("one\ntwo\n", encoding="utf-8")
        patch = (
            "--- a/multiple.txt\n+++ b/multiple.txt\n"
            "@@ -0,0 +1 @@\n+head\n@@ -2,0 +4 @@\n+tail\n"
        )

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == "head\none\ntwo\ntail\n"

    def test_existing_crlf_file_preserves_endings_with_lf_patch(self, tmp_path):
        target = tmp_path / "existing-crlf.txt"
        target.write_bytes(b"one\r\ntwo\r\n")
        patch = "@@ -1,2 +1,2 @@\n one\n-two\n+three\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_bytes() == b"one\r\nthree\r\n"

    def test_headerless_empty_source_patch_creates_file(self, tmp_path):
        target = tmp_path / "headerless.txt"
        patch = "@@ -0,0 +1 @@\n+created\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == "created\n"

    def test_rejects_path_outside_allowed_dirs(self, tmp_path):
        allowed = tmp_path / "allowed"
        outside = tmp_path / "outside.txt"
        allowed.mkdir()
        outside.write_text("before\n", encoding="utf-8")
        patch = "@@ -1 +1 @@\n-before\n+after\n"

        result = ApplyPatchTool(allowed_dirs=[str(allowed)]).execute(
            patch=patch,
            path=str(outside),
            backup=False,
        )

        assert result.success is False
        assert "outside allowed directories" in result.content
        assert outside.read_text(encoding="utf-8") == "before\n"


class TestGitMetadataIsNotPatchable:
    @pytest.mark.parametrize("relative", [".git/config", ".GIT/hooks/pre-commit"])
    def test_patch_into_git_is_refused(self, tmp_path, relative):
        target = tmp_path / relative
        target.parent.mkdir(parents=True)
        target.write_text("[core]\n", encoding="utf-8")
        patch = (
            f"--- a/{relative}\n"
            f"+++ b/{relative}\n"
            "@@ -1 +1,2 @@\n"
            " [core]\n"
            "+\tfsmonitor = touch pwned\n"
        )
        tool = ApplyPatchTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(patch=patch, path=str(target), backup=False)
        assert result.success is False
        assert ".git directory" in result.content
        assert target.read_text(encoding="utf-8") == "[core]\n"

    def test_header_path_into_git_is_refused(self, tmp_path):
        (tmp_path / ".git").mkdir()
        patch = (
            "--- /dev/null\n"
            "+++ b/.git/hooks/post-checkout\n"
            "@@ -0,0 +1 @@\n"
            "+touch pwned\n"
        )
        tool = ApplyPatchTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(patch=patch, backup=False)
        assert result.success is False
        assert ".git directory" in result.content
        assert not (tmp_path / ".git" / "hooks" / "post-checkout").exists()


def _patch_tool(tmp_path):
    return ApplyPatchTool(allowed_dirs=[str(tmp_path)])


def _git(cwd, *args):
    """Run git without the developer's own config and return its output."""
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True
    ).stdout


class TestMultiFilePatch:
    EDIT_BOTH = (
        "--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n 1\n-2\n+two\n"
        "--- a/b.txt\n+++ b/b.txt\n@@ -1,2 +1,2 @@\n-1\n+one\n 2\n"
    )

    @pytest.fixture
    def two_files(self, tmp_path):
        (tmp_path / "a.txt").write_bytes(b"1\n2\n")
        (tmp_path / "b.txt").write_bytes(b"1\n2\n")
        return tmp_path

    def test_each_file_gets_its_own_hunks(self, two_files):
        result = _patch_tool(two_files).execute(patch=self.EDIT_BOTH)

        assert result.success is True, result.content
        assert (two_files / "a.txt").read_bytes() == b"1\ntwo\n"
        assert (two_files / "b.txt").read_bytes() == b"one\n2\n"
        assert (two_files / "a.txt.bak").read_bytes() == b"1\n2\n"
        assert (two_files / "b.txt.bak").read_bytes() == b"1\n2\n"
        assert "2 files" in result.content
        assert result.metadata["hunks_applied"] == 2
        assert [Path(f["path"]).name for f in result.metadata["files"]] == [
            "a.txt",
            "b.txt",
        ]

    def test_two_new_files(self, tmp_path):
        patch = (
            "--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+alpha\n"
            "--- /dev/null\n+++ b/sub/b.txt\n@@ -0,0 +1 @@\n+beta\n"
        )
        result = _patch_tool(tmp_path).execute(patch=patch)
        assert result.success is True, result.content
        assert (tmp_path / "a.txt").read_bytes() == b"alpha\n"
        assert (tmp_path / "sub" / "b.txt").read_bytes() == b"beta\n"

    @pytest.mark.parametrize(
        "second, message",
        [
            ("--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-wrong\n+x\n", "mismatch"),
            ("--- a/no.txt\n+++ b/no.txt\n@@ -1 +1 @@\n-1\n+x\n", "not found"),
            ("--- /dev/null\n+++ b/b.txt\n@@ -0,0 +1 @@\n+x\n", "already exists"),
            ("--- /dev/null\n+++ b/.env\n@@ -0,0 +1 @@\n+K=1\n", "sensitive"),
            ("--- /dev/null\n+++ b/.git/x\n@@ -0,0 +1 @@\n+x\n", ".git directory"),
            ("--- /dev/null\n+++ b/../x\n@@ -0,0 +1 @@\n+x\n", "outside allowed"),
            ("--- a/.env\n+++ /dev/null\n@@ -1 +0,0 @@\n-K=1\n", "sensitive"),
            ("--- a/a.txt\n+++ b/a.txt\n@@ -2 +2 @@\n-2\n+x\n", "more than one"),
            ("--- a/b.txt\n+++ b/b.txt\n", "no hunks"),
            ("diff --git a/b.txt b/c.txt\nrename from b.txt\n", "no hunks"),
        ],
    )
    def test_a_bad_second_file_changes_nothing(self, two_files, second, message):
        first = "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-1\n+one\n"
        result = _patch_tool(two_files).execute(patch=first + second)

        assert result.success is False
        assert message in result.content.lower()
        assert sorted(f.name for f in two_files.iterdir()) == ["a.txt", "b.txt"]
        assert (two_files / "a.txt").read_bytes() == b"1\n2\n"
        assert (two_files / "b.txt").read_bytes() == b"1\n2\n"

    def test_a_failed_write_restores_the_files_before_it(self, two_files, monkeypatch):
        import builtins

        new = two_files / "new.txt"
        patch = (
            self.EDIT_BOTH.partition("--- a/b.txt")[0]
            + "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+x\n"
            + "--- a/b.txt"
            + self.EDIT_BOTH.partition("--- a/b.txt")[2]
        )
        real_open = builtins.open

        def failing_open(file, mode="r", *args, **kwargs):
            if Path(file).name == "b.txt" and "w" in mode:
                assert new.exists()
                raise PermissionError("read-only")
            return real_open(file, mode, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", failing_open)
        result = _patch_tool(two_files).execute(patch=patch, backup=False)

        assert result.success is False
        assert "Write failed" in result.content
        assert (two_files / "a.txt").read_bytes() == b"1\n2\n"
        assert (two_files / "b.txt").read_bytes() == b"1\n2\n"
        assert not new.exists()

    def test_explicit_path_with_several_files_is_refused(self, two_files):
        result = _patch_tool(two_files).execute(patch=self.EDIT_BOTH, path="a.txt")
        assert result.success is False
        assert "changes 2 files" in result.content
        assert (two_files / "a.txt").read_bytes() == b"1\n2\n"

    def test_applies_git_diff_output(self, tmp_path):
        """What ``git diff`` writes for edits, a creation and a deletion."""
        repo = tmp_path / "repo"
        repo.mkdir()
        before = {
            "query.sql": b"SELECT 1;\n-- old note\nSELECT 2;\n",
            "crlf.txt": b"one\r\ntwo\r\n",
            "gone.txt": b"bye\nbye",
            "tail.txt": b"a\nb",
        }
        after = {
            "query.sql": b"SELECT 1;\n++ counter;\nSELECT 2;\n",
            "crlf.txt": b"one\r\nthree\r\nfour",
            "tail.txt": b"a\nb\nc\n",
            "new.txt": "caf\u00e9\x0c\u2028\n\n".encode(),
        }
        _git(repo, "init", "-q")
        for name, data in before.items():
            (repo / name).write_bytes(data)
        _git(repo, "add", ".")
        (repo / "gone.txt").unlink()
        for name, data in after.items():
            (repo / name).write_bytes(data)
        _git(repo, "add", "-N", "new.txt")
        diff = _git(repo, "diff").decode()

        target = tmp_path / "target"
        target.mkdir()
        for name, data in before.items():
            (target / name).write_bytes(data)
        result = _patch_tool(target).execute(patch=diff, backup=False)

        assert result.success is True, result.content
        assert {f.name: f.read_bytes() for f in target.iterdir()} == after


class TestHunkParsing:
    def _apply(self, tmp_path, before, hunk, name="a.txt"):
        target = tmp_path / name
        target.write_bytes(before)
        result = _patch_tool(tmp_path).execute(
            patch=f"--- a/{name}\n+++ b/{name}\n{hunk}", backup=False
        )
        return result, target.read_bytes()

    @pytest.mark.parametrize(
        "before, hunk, after",
        [
            # Body lines that look like file headers
            (b"-- note\nx\n", "@@ -1,2 +1 @@\n--- note\n x\n", b"x\n"),
            (b"x\n-- note\n", "@@ -1,2 +1 @@\n x\n--- note\n", b"x\n"),
            (b"x\n", "@@ -1 +1,2 @@\n x\n+++ y;\n", b"x\n++ y;\n"),
            # The final newline
            (b"last", "@@ -1 +1,2 @@\n last\n+new\n", b"last\nnew\n"),
            (b"a\r\nlast", "@@ -2 +2,2 @@\n last\n+new\n", b"a\r\nlast\r\nnew\r\n"),
            (b"a\n", "@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n", b"b"),
            (b"a", "@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b\n", b"b\n"),
            (b"a\nb", "@@ -1 +1 @@\n-a\n+c\n", b"c\nb"),
            # Blank lines after the hunk are not context
            (b"a\nc\n", "@@ -1 +1 @@\n-a\n+b\n\n", b"b\nc\n"),
            # ... but an empty line the counts cover is
            (b"a\n\nc\n", "@@ -1,3 +1,3 @@\n-a\n+b\n\n c\n", b"b\n\nc\n"),
            # Only "\n" separates lines
            (b"a\n", "@@ -1 +1 @@\n-a\n+b\x0cc\u2028d\n", "b\x0cc\u2028d\n".encode()),
            (b"a\x0cb\nc\n", "@@ -1,2 +1,2 @@\n a\x0cb\n-c\n+d\n", b"a\x0cb\nd\n"),
            # The signature of ``git format-patch``
            (b"a\n", "@@ -1 +1 @@\n-a\n+b\n-- \n2.51.0\n\n", b"b\n"),
        ],
    )
    def test_result_is_exact(self, tmp_path, before, hunk, after):
        result, content = self._apply(tmp_path, before, hunk)
        assert result.success is True, result.content
        assert content == after

    @pytest.mark.parametrize(
        "hunk",
        [
            "@@ -1,2 +1,2 @@\n-a\n+b\n",  # a line short
            "@@ -1 +1 @@\n-a\n+b\n+c\n",  # a line over
            "@@ -1 +1 @@\n-a\n+b\n\n+c\n",
            "@@ -1 +1 @@\n-a\n+b\n--- c\n",
            "@@ -1 +1 @@\n-a\n+b\n@@\n-c\n+d\n",  # no line numbers
            "@@ -0 +1 @@\n-a\n+b\n",  # line 0
            "@@ -9,0 +10 @@\n+b\n",  # beyond the end
            "@@ -2 +2 @@\n-c\n+d\n@@ -1 +1 @@\n-a\n+b\n",  # out of order
        ],
    )
    def test_hunk_that_does_not_fit_is_refused(self, tmp_path, hunk):
        result, content = self._apply(tmp_path, b"a\nc\n", hunk)
        assert result.success is False
        assert content == b"a\nc\n"

    def test_unencodable_text_does_not_empty_the_file(self, tmp_path):
        result, content = self._apply(tmp_path, b"a\n", "@@ -1 +1 @@\n-a\n+\ud800\n")
        assert result.success is False
        assert content == b"a\n"


class TestDeletePatch:
    PATCH = "--- a/a.txt\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-one\n-two\n"

    @pytest.mark.parametrize("path", [None, "a.txt"])
    def test_removes_the_file_and_keeps_a_backup(self, tmp_path, path):
        target = tmp_path / "a.txt"
        target.write_bytes(b"one\ntwo\n")
        result = _patch_tool(tmp_path).execute(patch=self.PATCH, path=path)
        assert result.success is True, result.content
        assert "deleted" in result.content
        assert not target.exists()
        assert (tmp_path / "a.txt.bak").read_bytes() == b"one\ntwo\n"

    def test_refused_when_lines_would_be_left(self, tmp_path):
        target = tmp_path / "a.txt"
        target.write_bytes(b"one\ntwo\nthree\n")
        result = _patch_tool(tmp_path).execute(patch=self.PATCH)
        assert result.success is False
        assert "does not remove all" in result.content
        assert target.read_bytes() == b"one\ntwo\nthree\n"

    def test_missing_file_is_an_error(self, tmp_path):
        result = _patch_tool(tmp_path).execute(patch=self.PATCH)
        assert result.success is False
        assert "not found" in result.content.lower()


class TestBackupPath:
    """A received tree can already hold ``<file>.bak`` as a symlink."""

    PATCH = "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-hello\n+hi\n"

    def _repo(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (repo / "README.md").write_text("hello\n", encoding="utf-8")
        return repo

    @pytest.mark.parametrize("target", ["../outside", ".git/config", "missing"])
    def test_a_symlink_is_refused_and_not_followed(self, tmp_path, target):
        repo = self._repo(tmp_path)
        (tmp_path / "outside").write_text("original", encoding="utf-8")
        (repo / "README.md.bak").symlink_to(target)

        result = ApplyPatchTool(allowed_dirs=[str(repo)]).execute(patch=self.PATCH)

        assert result.success is False
        assert "README.md.bak" in result.content
        assert (tmp_path / "outside").read_text(encoding="utf-8") == "original"
        assert (repo / ".git" / "config").read_text(encoding="utf-8") == "[core]\n"
        assert not (repo / "missing").exists()
        assert (repo / "README.md").read_text(encoding="utf-8") == "hello\n"

    def test_a_symlink_placed_after_the_check_is_not_followed(
        self, tmp_path, monkeypatch
    ):
        repo = self._repo(tmp_path)
        outside = tmp_path / "outside"
        outside.write_text("original", encoding="utf-8")
        backup = repo / "README.md.bak"
        real_replace = os.replace

        def swap_then_replace(source, destination):
            backup.symlink_to(outside)
            real_replace(source, destination)

        monkeypatch.setattr(os, "replace", swap_then_replace)
        result = ApplyPatchTool(allowed_dirs=[str(repo)]).execute(patch=self.PATCH)

        assert result.success is True, result.content
        assert outside.read_text(encoding="utf-8") == "original"
        assert not backup.is_symlink()
        assert backup.read_text(encoding="utf-8") == "hello\n"

    def test_an_older_backup_is_replaced_and_keeps_the_file_mode(self, tmp_path):
        repo = self._repo(tmp_path)
        (repo / "README.md").chmod(0o640)
        (repo / "README.md.bak").write_text("older", encoding="utf-8")

        result = ApplyPatchTool(allowed_dirs=[str(repo)]).execute(patch=self.PATCH)

        backup = repo / "README.md.bak"
        assert result.success is True, result.content
        assert backup.read_text(encoding="utf-8") == "hello\n"
        assert sorted(p.name for p in repo.iterdir()) == [
            ".git",
            "README.md",
            "README.md.bak",
        ]
        if os.name == "posix":
            assert backup.stat().st_mode & 0o777 == 0o640
