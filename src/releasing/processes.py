# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded execution of the few external programs the release steps drive.

Every call names its executable explicitly, passes no shell, has a timeout and
reports failures with the program's own diagnostics. Secrets are never passed
as arguments: a token reaches a child through the environment only.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from releasing import reporting

TIMEOUT = 600.0
DEFAULT_REMOTE = "origin"
# A command that contacts a remote waits on a network and possibly on
# credentials. Without a bound it blocks for the full local timeout, which
# turns an unreachable forge into a ten-minute hang.
REMOTE_TIMEOUT = 60.0


class ProcessError(RuntimeError):
    """An external program was missing, failed or timed out."""


def executable(name: str) -> Path:
    """Locate a required program in the search path."""
    found = shutil.which(name)
    if found is None:
        raise ProcessError(f"required program not found in PATH: {name}")
    return Path(found)


_SUBCOMMAND = re.compile(r"[a-z][a-z0-9-]*")


def describe(argv: Sequence[str]) -> str:
    """Name an invocation for a diagnostic: the program and its subcommand.

    A resolved executable is an absolute path, and ``git failed`` says less
    than ``git archive failed`` when a release stops. Flags, paths and
    versions are skipped; the first plain word after them is the subcommand.
    """
    name = reporting.program(argv[0])
    for argument in argv[1:]:
        if _SUBCOMMAND.fullmatch(argument):
            return f"{name} {argument}"
    return name


def _story_stream() -> int:
    """The descriptor a child's own output belongs on: ours, standard error.

    A child writing to the caller's standard output would corrupt the one
    thing that must stay clean, such as the changelog section piped into a
    forge tool. Its output is a diagnostic, so it goes to standard error.
    """
    try:
        return sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        return subprocess.DEVNULL


def _run_logged(
    argv: Sequence[str],
    cwd: Path | None,
    environment: Mapping[str, str] | None,
    log: Path,
    timeout: float,
) -> None:
    with (
        log.open("wb") as destination,
        subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=environment,
            stdout=destination,
            stderr=subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
        ) as process,
    ):
        try:
            code = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            # Stop descendants before their parent disappears. Otherwise they
            # can retain the log and, on Windows, lock the temporary checkout.
            try:
                if sys.platform == "win32":
                    stopped = subprocess.run(
                        [
                            str(executable("taskkill")),
                            "/F",
                            "/T",
                            "/PID",
                            str(process.pid),
                        ],
                        stdout=destination,
                        stderr=subprocess.STDOUT,
                        timeout=30,
                        check=False,
                    )
                    if stopped.returncode and process.poll() is None:
                        raise ProcessError(
                            f"cannot stop {describe(argv)} process tree; see {log}"
                        )
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            finally:
                process.kill()
                process.wait()
            raise
        if code:
            raise subprocess.CalledProcessError(code, list(argv))


def run(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: float = TIMEOUT,
    environment: Mapping[str, str] | None = None,
    stdout: Path | None = None,
    log: Path | None = None,
    stream: bool = False,
    echo: bool = False,
) -> str:
    """Run one program and return its standard output.

    ``environment`` adds variables to a copy of the current environment; use it
    for credentials. ``stdout`` writes the output to a file instead of
    capturing it, for archives and other binary output. ``stream`` lets a
    long-running program report to the terminal as it works; its output is
    written to standard error and nothing is returned. ``echo`` narrates the
    command line; set it where the program changes something, not for the
    queries that only read the repository.
    ``log`` writes combined output to a file, retaining diagnostics even on a
    failure or timeout. Logged commands stop their process tree on timeout or
    interruption. It cannot be combined with ``stdout`` or ``stream``.
    """
    if log is not None and (stdout is not None or stream):
        raise ValueError("log cannot be combined with stdout or stream")
    values = None if environment is None else {**os.environ, **environment}
    if echo:
        reporting.command(argv, cwd=cwd)
    try:
        if log is not None:
            _run_logged(argv, cwd, values, log, timeout)
            return ""
        if stream:
            subprocess.run(
                list(argv),
                cwd=cwd,
                env=values,
                stdout=_story_stream(),
                timeout=timeout,
                check=True,
            )
            return ""
        if stdout is not None:
            with stdout.open("wb") as destination:
                subprocess.run(
                    list(argv),
                    cwd=cwd,
                    env=values,
                    stdout=destination,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                    check=True,
                )
            return ""
        result = subprocess.run(
            list(argv),
            cwd=cwd,
            env=values,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace").strip()
        raise ProcessError(
            f"{describe(argv)} failed with status {exc.returncode}"
            + (f":\n{detail}" if detail else "")
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ProcessError(f"{describe(argv)} timed out after {timeout:.0f}s") from exc
    except OSError as exc:
        raise ProcessError(f"cannot run {describe(argv)}: {exc}") from exc
    return result.stdout


def git(
    root: Path,
    *arguments: str,
    timeout: float | None = None,
    stdout: Path | None = None,
    remote: bool = False,
    echo: bool = False,
    environment: Mapping[str, str] | None = None,
) -> str:
    """Run a Git command in ``root`` with the caller's configuration untouched.

    ``remote`` marks a command that contacts the configured remote. Such a
    command runs under a shorter timeout and may not ask for credentials: an
    unreachable or unauthenticated remote has to fail rather than wait for an
    answer nobody is there to give. ``environment`` adds variables for this
    command only, as for ``run``.
    """
    variables = dict(environment or {})
    if remote:
        variables["GIT_TERMINAL_PROMPT"] = "0"
        if "GIT_SSH_COMMAND" not in os.environ:
            # Leave a configured command alone; only supply a batch default.
            variables["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    if timeout is None:
        timeout = REMOTE_TIMEOUT if remote else TIMEOUT
    return run(
        [str(executable("git")), "-C", str(root), *arguments],
        timeout=timeout,
        environment=variables or None,
        stdout=stdout,
        echo=echo,
    )


def remote_for(root: Path) -> str:
    """The remote the checked-out branch tracks, or ``origin``.

    A fork workflow releases to a remote that is not called ``origin``, and a
    command that always asked ``origin`` would answer about the wrong
    repository. A branch without an upstream, a detached HEAD and a branch
    tracking a local one all fall back to the conventional name.
    """
    try:
        upstream = git(
            root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"
        ).strip()
    except ProcessError:
        return DEFAULT_REMOTE
    remote, separator, _ = upstream.partition("/")
    return remote if separator and remote else DEFAULT_REMOTE


def is_checkout(root: Path) -> bool:
    """Whether ``root`` is inside a Git working tree, without invoking Git."""
    current = root.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return True
    return False
