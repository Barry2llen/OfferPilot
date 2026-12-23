import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from langchain.tools import ToolRuntime
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.tools.shell import shell_tool
from services.chat_history_service import ChatHistoryService
from services.shell import (
    LocalShellExecutor,
    ShellInfo,
    _environment,
    remove_workspace,
    workspace,
)
from utils.tool_outputs import summarize_tool_output

WIN = sys.platform == "win32"


@pytest.fixture(scope="module")
def info():
    return ShellInfo.detect()


@pytest.fixture
def executor(monkeypatch, tmp_path, info):
    monkeypatch.chdir(tmp_path)
    return LocalShellExecutor(info, 256)


async def test_shell_contract_and_history(executor):
    tool = shell_tool(executor, "test")
    assert set(
        convert_to_openai_tool(tool)["function"]["parameters"]["properties"]
    ) == {
        "command",
        "cwd",
        "timeout",
    }
    assert not workspace("test").exists()
    runtime = ToolRuntime(
        state={},
        context=None,
        config={},
        stream_writer=lambda _: None,
        store=None,
        tool_call_id="call1",
    )
    result = await tool.ainvoke(
        {
            "id": "call1",
            "type": "tool_call",
            "name": "shell",
            "args": {"command": "echo 你好", "runtime": runtime},
        }
    )
    assert json.loads(result.content)["stdout"].strip() == "你好"
    history = ChatHistoryService._to_history_message(result)
    assert history.content == summarize_tool_output("shell", result)
    assert history.content["command"] == "echo 你好"
    assert history.content["cwd"] == str(workspace("test"))


async def test_cwd_persistence_and_errors(executor, info, tmp_path):
    assert info.path and info.version
    root = workspace("t")
    assert not root.exists()
    assert (
        await executor.execute("t", "echo foo", "missing", 10)
    ).error == "invalid_cwd"
    sub = root / "中文 文件"
    sub.mkdir()
    first = await executor.execute("t", "echo saved > file.txt", sub.name, 10)
    assert first.exit_code == 0
    second = await LocalShellExecutor(info).execute(
        "t", "cat '中文 文件/file.txt'", None, 10
    )
    assert second.stdout.strip() == "saved"
    assert (
        await executor.execute("other", "echo ok", str(tmp_path), 10)
    ).exit_code == 0
    assert not (workspace("other") / "中文 文件").exists()
    assert (await executor.execute("t", "exit 7", None, 10)).exit_code == 7
    missing = await executor.execute("t", "offerpilot_missing_123", None, 10)
    assert missing.exit_code and missing.stderr
    assert (
        await executor.execute("t", "echo ok", None, 301)
    ).error == "invalid_arguments"
    remove_workspace("t")
    assert not root.exists() and workspace("other").exists()


async def test_both_streams(executor):
    cmd = (
        "[Console]::Write('a'+('b'*200000)+'c'); [Console]::Error.Write('d'+('e'*200000)+'f')"
        if WIN
        else "printf a; head -c 200000 /dev/zero; printf c; { printf d; head -c 200000 /dev/zero; printf f; } >&2"
    )
    res = await executor.execute("t", cmd, None, 15)
    assert res.truncated and not res.timed_out
    assert len(res.stdout) + len(res.stderr) == 256
    assert res.stdout[0] + res.stdout[-1] + res.stderr[0] + res.stderr[-1] == "acdf"


@pytest.mark.parametrize("mode", ["cancel", "timeout", "exit"])
async def test_cleanup(executor, mode):
    command = (
        "Start-Process -NoNewWindow -FilePath (Get-Process -Id $PID).Path -ArgumentList '-NoProfile -Command Start-Sleep 30' -PassThru | Select-Object -ExpandProperty Id | Set-Content pid"
        if WIN
        else "sleep 30 & echo $! > pid"
    )
    if mode != "exit":
        command += "; Start-Sleep 30" if WIN else "; sleep 30"
    task = asyncio.create_task(
        executor.execute("a", command, None, 3 if mode == "timeout" else 15)
    )
    file = workspace("a") / "pid"
    async with asyncio.timeout(12):
        while not file.exists() or not file.stat().st_size:
            if task.done():
                pytest.fail(str(task.result()))
            await asyncio.sleep(0.05)
    pid = int(file.read_text().strip())
    if mode == "cancel":
        queued = asyncio.create_task(executor.execute("a", "echo next", None, 15))
        other = await executor.execute("b", "echo concurrent", None, 15)
        assert other.exit_code == 0 and not queued.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await queued).stdout.strip() == "next"
    else:
        result = await task
        assert result.timed_out == (mode == "timeout")
    if WIN:
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x100000, False, pid)
        if handle:
            assert ctypes.windll.kernel32.WaitForSingleObject(handle, 2000) == 0
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        status = Path(f"/proc/{pid}/stat")
        if status.exists():
            assert status.read_text().split()[2] == "Z"


def test_links(executor, tmp_path):
    external = tmp_path / "outside"
    external.mkdir()
    (external / "keep").touch()
    root = workspace("../../outside")
    assert root.parent == tmp_path / "workspaces"
    root.mkdir(parents=True)
    if WIN:
        import _winapi

        _winapi.CreateJunction(str(external), str(root / "link"))
    else:
        (root / "link").symlink_to(external, target_is_directory=True)
    remove_workspace("../../outside")
    assert (external / "keep").exists() and not root.exists()


def test_bundle_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "internal")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "host")
    monkeypatch.setenv("LD_LIBRARY_PATH", "bundle")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path), "host"]))
    env = _environment()
    assert env["LD_LIBRARY_PATH"] == "host" and env["PATH"] == "host"
    assert (
        "_PYI_APPLICATION_HOME_DIR" not in env
        and os.environ["LD_LIBRARY_PATH"] == "bundle"
    )
