"""Holes found by the pre-release review: each test fails without its fix."""

import asyncio
import json
import time

import pytest
from fake import reply

from zerocode.tools import files as file_tools
from zerocode.tools.base import ToolContext, ToolError
from zerocode.tools.files import GrepTool, glob_regex
from zerocode.tools.github import GithubApiTool, classify_gh
from zerocode.tools.shell import classify_command


@pytest.fixture
def ctx(project, tmp_path):
    from zerocode.config import AIConfig

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return ToolContext(project, data, AIConfig())


def categories(needs):
    return [category for category, _ in needs]


# -- gh --------------------------------------------------------------------------------
@pytest.mark.parametrize("args", [
    ["ext", "install", "evil/gh-x"], ["extensions", "list"], ["cs", "ssh"], ["copilot", "x"], ["co", "5"],
    ["my-alias"], ["-R", "a/b", "auth", "token"], ["-u", "x", "auth", "logout"],
    ["pr", "-R", "list", "merge", "5"], ["repo", "deploy-key", "--repo", "o/r", "delete", "1"]])
def test_gh_runs_only_known_commands_in_a_known_order(ctx, args):
    with pytest.raises(ToolError):
        classify_gh(args, ctx)


@pytest.mark.parametrize("args", [
    ["pr", "merge", "3", "--delete-branch"], ["pr", "merge", "3", "-sd"], ["pr", "close", "3", "-d"],
    ["repo", "sync", "--force"], ["repo", "edit", "o/r", "--visibility", "public"],
    ["project", "item-delete", "1"], ["api", "-X", "PATCH", "repos/o/r/git/refs/heads/main", "-F", "force=true"],
    ["api", "graphql", "-f", "query=mutation{deleteRepository(input:{})}"],
    ["api", "graphql", "-F", "query=@q.graphql"]])
def test_gh_changes_that_lose_data_ask_every_time(ctx, args):
    assert "github_delete" in categories(classify_gh(args, ctx)), args


def test_ordinary_gh_changes_are_not_treated_as_destructive(ctx):
    for args in (["pr", "merge", "3", "-s"], ["pr", "create", "-t", "Remove old code", "-b", "d"],
                 ["label", "clone", "o/r"], ["api", "graphql", "-f", "query=mutation{addStar}"]):
        assert categories(classify_gh(args, ctx)) == ["github_write"], args


def test_gh_uploads_from_outside_the_project_need_the_external_permission(ctx, project, tmp_path):
    secret = tmp_path / "id_rsa"
    secret.write_text("k")
    (project / "inside.txt").write_text("x")
    for args in (["gist", "create", str(secret)], ["release", "upload", "v1", f"{secret}#label"],
                 ["release", "create", "v1", str(tmp_path / "id_*")], ["secret", "set", "X", "-f", str(secret)],
                 ["gist", "edit", "abc", "-a", str(secret)], ["ssh-key", "add", str(secret)],
                 ["repo", "create", "x", "--source=.."], ["repo", "clone", "o/r", str(tmp_path / "out")],
                 ["gist", "create", "../id_rsa"]):
        assert "external" in categories(classify_gh(args, ctx)), args
    for args in (["gist", "create", "inside.txt"], ["pr", "list", "--search", "a..b"],
                 ["repo", "clone", "o/r"], ["issue", "create", "-t", "**bold**", "-b", "* item"]):
        assert "external" not in categories(classify_gh(args, ctx)), args
    with pytest.raises(ToolError, match="private"):
        (ctx.data_dir / "credentials.json").write_text("{}")
        classify_gh(["gist", "create", str(ctx.data_dir / "cred*")], ctx)


def test_github_api_force_updates_and_delete_mutations_are_destructive(ctx):
    tool = GithubApiTool()
    for args in ({"method": "PATCH", "path": "/repos/o/r/git/refs/heads/main", "body": {"force": True}},
                 {"method": "POST", "path": "/graphql", "body": {"query": "mutation{deleteRef(input:{})}"}}):
        assert "github_delete" in categories(tool.needs(args, ctx)), args
    safe = {"method": "PATCH", "path": "/repos/o/r/git/refs/heads/main", "body": {"sha": "abc"}}
    assert categories(tool.needs(safe, ctx)) == ["github_write"]


# -- shell --------------------------------------------------------------------------------
@pytest.mark.parametrize("command", [
    "git push -uf origin main", "git push --mirror", "git push --prune origin", "git push origin :old",
    'git push origin "+main"', "git push '-f'", "git push \\\n-f", "git push -d origin x",
    'sh -c "git push -f"', "cd a && git -C b push --force-with-lease", "rm '-rf' build", 'r""m -rf build'])
def test_force_and_delete_commands_are_destructive_however_written(ctx, command):
    assert "destructive" in categories(classify_command(command, ctx)), command


@pytest.mark.parametrize("command", [
    "git push", "git push -u origin main", "git push origin main:main", "git log --follow -- f; git push",
    "echo push -f", "git commit -m 'fix push -f handling'"])
def test_ordinary_pushes_are_not_destructive(ctx, command):
    assert "destructive" not in categories(classify_command(command, ctx)), command


@pytest.mark.parametrize("command", [
    "cat <<EOF >/etc/x\ndon't\nEOF", "cat <<EOF >../x\ndon't\nEOF", "cd ..;ls\n# it's", "cat ${PWD}/../x"])
def test_paths_outside_the_project_are_seen_even_when_quoting_is_odd(ctx, command):
    assert "external" in categories(classify_command(command, ctx)), command


# -- searching -------------------------------------------------------------------------------
async def test_a_runaway_pattern_is_stopped_and_the_app_keeps_running(ctx, project, monkeypatch):
    (project / "a.txt").write_text("a" * 60 + "!\n")
    monkeypatch.setattr(file_tools, "GREP_TIMEOUT", 2)
    ticks = 0

    async def clock():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.1)
            ticks += 1

    timer = asyncio.create_task(clock())
    started = time.monotonic()
    with pytest.raises(ToolError, match="did not finish"):
        await GrepTool().run({"pattern": "^(a+)+$"}, ctx)
    timer.cancel()
    assert time.monotonic() - started < 10 and ticks >= 10  # the event loop was never blocked


async def test_grep_reads_non_utf8_files_and_says_what_it_skipped(ctx, project, monkeypatch):
    (project / "latin.txt").write_bytes(b"caf\xe9 needle\n")
    (project / "big.txt").write_text("needle\n" * 100)
    (project / "blob.bin").write_bytes(b"needle\0")
    monkeypatch.setattr(file_tools, "MAX_READ", 200)
    result = await GrepTool().run({"pattern": "needle"}, ctx)
    assert "latin.txt:1:" in result.output
    assert "Not searched (files): 1 larger than 0 MB, 1 binary." in result.output
    for name, why in (("big.txt", "larger than"), ("blob.bin", "binary")):
        with pytest.raises(ToolError, match=why):
            await GrepTool().run({"pattern": "needle", "path": name}, ctx)


def test_file_patterns_with_too_many_wildcards_are_refused():
    with pytest.raises(ToolError):
        glob_regex("*a*a*a*a*a*a*a*b")
    assert glob_regex("**/**/**/*.py").match("a/b/c.py")
    assert glob_regex("src/**/*_test.{js,ts}").match("src/x/y_test.ts")


# -- the agent loop ------------------------------------------------------------------------
async def test_goal_mode_does_not_loop_on_replies_that_are_cut_off_and_empty(harness):
    h = harness([reply("", finish="length")] * 50, mode="goal")
    assert await h.run() == "done"
    assert len(h.fake.requests) <= 3
    assert any("output limit without writing" in n["text"] for n in h.of("notice"))


async def test_goal_mode_continues_long_output_but_not_forever(harness):
    h = harness([reply("more ", finish="length")] * 100, mode="goal")
    assert await h.run() == "done" and len(h.fake.requests) == 21


async def test_a_saved_key_typed_into_the_chat_is_not_stored(harness):
    h = harness([reply("ok")])
    h.secrets.set("tavily", "tvly-abcdefghijklmnop")
    await h.run("use tvly-abcdefghijklmnop please")
    stored = json.dumps([m.data for m in h.store.messages(h.session.id)]) + h.session.title
    assert "abcdefghijklmnop" not in stored and "[redacted]" in stored
    assert "abcdefghijklmnop" not in json.dumps(h.fake.requests)


def test_a_data_folder_with_a_common_name_does_not_block_unrelated_full_paths(ctx, tmp_path):
    other = tmp_path / "other" / "data"  # the fixture's data folder is also called "data"
    assert "external" in categories(classify_command(f"cat {other}/x", ctx))
    for command in (f"cat {ctx.data_dir}/credentials.json", "cd ..; cat data/credentials.json"):
        with pytest.raises(ToolError, match="private"):
            classify_command(command, ctx)
