"""Host command execution. The workspace is storage, never a sandbox."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol, cast
from weakref import WeakValueDictionary


def workspace(thread_id: str) -> Path:
    # Keep ordinary IDs readable. Escape path syntax, reserved names and case
    # aliases into a disjoint namespace on case-insensitive filesystems.
    name = thread_id
    if not re.fullmatch(r"[a-z0-9_-]{1,128}", name) or re.fullmatch(
        r"con|prn|aux|nul|com\d|lpt\d", name
    ):
        name = "~" + hashlib.sha256(name.encode()).hexdigest()
    return Path.cwd() / "workspaces" / name


def remove_workspace(thread_id: str) -> None:
    path = workspace(thread_id)
    if path.parent.is_symlink() or path.parent.is_junction():
        raise ValueError("Invalid workspace root")
    if path.is_symlink():
        path.unlink()
    elif path.is_junction():
        path.rmdir()
    elif path.exists():
        shutil.rmtree(path)


def _environment() -> dict[str, str]:
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        bundle = getattr(sys, "_MEIPASS", "")
        compat = str(Path(sys.executable).parent / "compat")
        for key in list(env):
            if key.startswith(("_PYI_", "_MEIPASS", "PYINSTALLER_")) or key in {
                "PYTHONHOME",
                "PYTHONPATH",
                "PYTHONIOENCODING",
                "PYTHONUTF8",
                "PYTHONUNBUFFERED",
            }:
                del env[key]
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env.pop("LD_LIBRARY_PATH_ORIG")
        for key in ("PATH", "LD_LIBRARY_PATH"):
            if key in env:
                entries = [
                    p
                    for p in env[key].split(os.pathsep)
                    if p != compat
                    and not (bundle and (p == bundle or p.startswith(bundle + os.sep)))
                ]
                if entries:
                    env[key] = os.pathsep.join(entries)
                else:
                    del env[key]
    return env


_dll_lock = threading.Lock()


@contextmanager
def _external_libraries() -> Iterator[None]:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        yield
        return
    with _dll_lock:
        kernel = ctypes.windll.kernel32
        previous = ctypes.create_unicode_buffer(32768)
        kernel.GetDllDirectoryW(len(previous), previous)
        if not kernel.SetDllDirectoryW(None):
            raise ctypes.WinError()
        try:
            yield
        finally:
            kernel.SetDllDirectoryW(previous.value or None)


@dataclass(frozen=True)
class ShellInfo:
    path: str
    version: str

    @classmethod
    def detect(cls) -> ShellInfo:
        env = _environment()
        windows = os.name == "nt"
        default_shell = env.get("SHELL", "")
        if sys.platform != "win32" and not default_shell:
            import pwd

            with suppress(KeyError, OSError):
                default_shell = pwd.getpwuid(os.getuid()).pw_shell
        names = (
            ("pwsh.exe", "powershell.exe") if windows else (default_shell, "bash", "sh")
        )
        for name in names:
            path = shutil.which(name, path=env.get("PATH")) if name else None
            if not path:
                continue
            try:
                with _external_libraries():
                    args = (
                        [
                            "-NoProfile",
                            "-NonInteractive",
                            "-Command",
                            "$PSVersionTable.PSVersion.ToString()",
                        ]
                        if windows
                        else ["--version"]
                    )
                    result = subprocess.run(
                        [path, *args],
                        capture_output=True,
                        stdin=subprocess.DEVNULL,
                        env=env,
                        timeout=5,
                        creationflags=0x08000000 if windows else 0,
                    )
                version = (
                    result.stdout.decode(errors="replace").strip()
                    if not result.returncode
                    else ""
                )
                if not version and windows:
                    continue
                if not version and not windows:
                    with _external_libraries():
                        subprocess.run(
                            [path, "-c", "exit 0"],
                            check=True,
                            capture_output=True,
                            env=env,
                            timeout=3,
                        )
                return cls(
                    path, version.splitlines()[0] if version else "version unavailable"
                )
            except (OSError, subprocess.SubprocessError):
                continue
        return cls("", "unavailable")

    def describe(self, thread_id: str) -> str:
        return f"{platform.system()} {platform.machine()}, shell {self.path} ({self.version}), default cwd {workspace(thread_id)}"


class _Capture:
    """Drain continuously, retaining at most one budget per pipe until shared allocation."""

    def __init__(self, limit: int):
        self.limit = limit
        self.head = bytearray()
        self.tail = bytearray()
        self.size = 0

    def drain(self, stream: BinaryIO) -> None:
        with stream:
            while chunk := stream.read(16384):
                self.size += len(chunk)
                count = min(len(chunk), (self.limit + 1) // 2 - len(self.head))
                self.head.extend(chunk[:count])
                self.tail.extend(chunk[count:])
                del self.tail[: max(0, len(self.tail) - self.limit // 2)]

    def render(self, budget: int) -> str:
        if self.size <= budget:
            return (self.head + self.tail).decode("utf-8", "replace")
        first = (budget + 1) // 2
        last = budget // 2
        return (
            self.head[:first].decode("utf-8", "ignore")
            + (self.head + self.tail)[-last:].decode("utf-8", "ignore")
            if last
            else self.head[:first].decode("utf-8", "ignore")
        )


@dataclass
class ShellResult:
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration_ms: int = 0
    timed_out: bool = False
    truncated: bool = False
    error: str | None = None

    def data(self) -> dict[str, object]:
        return {k: v for k, v in asdict(self).items() if k != "error" or v}


class ShellExecutor(Protocol):
    info: ShellInfo

    async def execute(
        self, thread_id: str, command: str, cwd: str | None, timeout: int
    ) -> ShellResult: ...


@contextmanager
def _process(
    info: ShellInfo, command: str, directory: Path
) -> Iterator[subprocess.Popen[bytes]]:
    windows = sys.platform == "win32"
    job: Any = None
    if sys.platform == "win32":
        import win32api
        import win32job

        job = cast(
            Any, win32job.CreateJobObject(None, "")
        )  # pywin32 returns a PyHANDLE
        if job is None:
            raise OSError("Could not create a Windows job")
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(job, kind, limits)
        # Do not let user code spawn a child before job assignment. The gate
        # consumes stdin, leaving EOF for non-interactive tools.
        script = (
            """if ([Console]::ReadLine() -ne 'go') {exit 1}
[Console]::OutputEncoding = $OutputEncoding = [Text.UTF8Encoding]::new($false)
"""
            + command
            + """
if (!$?) { if ($LASTEXITCODE) {exit $LASTEXITCODE}; exit 1 }
"""
        )
        args = [
            info.path,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ]
    else:
        args = [info.path, "-c", command]
    with _external_libraries():
        proc = subprocess.Popen(
            args,
            cwd=directory,
            env=_environment(),
            stdin=subprocess.PIPE if windows else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=not windows,
            creationflags=0x08000000 if windows else 0,
        )
    try:
        if sys.platform == "win32":
            handle = win32api.OpenProcess(0x0101, False, proc.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                win32api.CloseHandle(handle)
            assert proc.stdin
            with proc.stdin:
                proc.stdin.write(b"go\r\n")
        yield proc
    finally:
        if sys.platform == "win32":
            if job is not None:
                job.Close()
        else:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        if proc.poll() is None:
            proc.kill()
        proc.wait()


class LocalShellExecutor:
    def __init__(self, info: ShellInfo, limit: int = 32768):
        self.info = info
        self.limit = limit
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def execute(
        self, thread_id: str, command: str, cwd: str | None, timeout: int
    ) -> ShellResult:
        async with self._locks.setdefault(thread_id, asyncio.Lock()):
            stop = threading.Event()
            task = asyncio.create_task(
                asyncio.to_thread(self._run, thread_id, command, cwd, timeout, stop)
            )
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                stop.set()
                result = await asyncio.shield(task)
                raise ShellCancelled(result) from exc

    def _run(
        self,
        thread_id: str,
        command: str,
        cwd: str | None,
        timeout: int,
        stop: threading.Event,
    ) -> ShellResult:
        started = time.monotonic()
        result = ShellResult()
        out, err = _Capture(self.limit), _Capture(self.limit)
        root = workspace(thread_id)
        directory = root / (cwd or ".")
        try:
            if not 1 <= timeout <= 300 or not command.strip():
                return ShellResult(error="invalid_arguments")
            if not self.info.path:
                return ShellResult(error="shell_unavailable")
            if any(p.is_symlink() or p.is_junction() for p in (root.parent, root)):
                return ShellResult(error="invalid_workspace")
            root.mkdir(exist_ok=True, parents=True)
            if not directory.is_dir():
                return ShellResult(error="invalid_cwd", stderr=str(directory))
            if stop.is_set():
                return ShellResult(error="cancelled")
            with _process(self.info, command, directory) as proc:
                assert proc.stdout and proc.stderr
                readers = [
                    threading.Thread(target=c.drain, args=(s,), daemon=True)
                    for c, s in ((out, proc.stdout), (err, proc.stderr))
                ]
                for reader in readers:
                    reader.start()
                while proc.poll() is None:
                    if stop.wait(0.025):
                        result.error = "cancelled"
                        break
                    if time.monotonic() - started >= timeout:
                        result.timed_out = True
                        result.error = "timeout"
                        break
                result.exit_code = proc.returncode
            for reader in readers:
                reader.join(timeout=0.5)
            budget = min(out.size, max((self.limit + 1) // 2, self.limit - err.size))
            result.stdout = out.render(budget)
            result.stderr = err.render(self.limit - budget)
            result.truncated = out.size + err.size > self.limit
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result.error = "launch_failed"
            result.stderr = str(exc)
        result.duration_ms = round((time.monotonic() - started) * 1000)
        return result


class ShellCancelled(asyncio.CancelledError):
    def __init__(self, result: ShellResult):
        self.result = result
        super().__init__()


__all__ = [
    "LocalShellExecutor",
    "ShellCancelled",
    "ShellExecutor",
    "ShellInfo",
    "ShellResult",
    "remove_workspace",
    "workspace",
]
