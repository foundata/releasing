# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import threading
from pathlib import Path

import pytest

from releasing import _secret_file
from tests.support import POSIX_ONLY

SECRET = "maintainer:s3cr3t-T0KEN"


@pytest.fixture
def secret_file(tmp_path: Path) -> Path:
    path = tmp_path / "packagist.token"
    path.write_bytes(SECRET.encode() + b"\n")
    path.chmod(0o600)
    return path


def test_the_secret_is_read_without_its_line_ending(secret_file: Path) -> None:
    assert _secret_file.read(secret_file) == SECRET


@pytest.mark.parametrize(
    "content",
    [b"", b"\n", b"maintainer: s3cr3t\n", b"one\ntwo\n", b"a\x00b", b"s3cr3t\xff"],
)
def test_a_file_without_exactly_one_credential_is_refused_without_quoting_it(
    tmp_path: Path, content: bytes
) -> None:
    path = tmp_path / "packagist.token"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(_secret_file.SecretFileError, match="token file") as refused:
        _secret_file.read(path)
    assert "s3cr3t" not in str(refused.value)
    assert refused.value.__cause__ is None


def test_a_missing_or_oversized_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(_secret_file.SecretFileError, match="cannot open the token"):
        _secret_file.read(tmp_path / "absent")
    path = tmp_path / "packagist.token"
    path.write_bytes(b"x" * (_secret_file.MAX_BYTES + 1))
    path.chmod(0o600)
    with pytest.raises(_secret_file.SecretFileError, match="too large"):
        _secret_file.read(path)


def test_messages_name_the_file_as_the_caller_calls_it(tmp_path: Path) -> None:
    with pytest.raises(_secret_file.SecretFileError, match="the credential file"):
        _secret_file.read(tmp_path / "absent", what="credential file")


@POSIX_ONLY
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o602, 0o660])
def test_a_file_others_may_use_is_refused(secret_file: Path, mode: int) -> None:
    secret_file.chmod(mode)
    with pytest.raises(_secret_file.SecretFileError, match="chmod 600") as refused:
        _secret_file.read(secret_file)
    assert "s3cr3t" not in str(refused.value)


@POSIX_ONLY
def test_a_link_or_a_directory_is_refused(tmp_path: Path, secret_file: Path) -> None:
    link = tmp_path / "link.token"
    link.symlink_to(secret_file)
    with pytest.raises(_secret_file.SecretFileError, match="symbolic link"):
        _secret_file.read(link)
    directory = tmp_path / "directory.token"
    directory.mkdir(mode=0o700)
    with pytest.raises(_secret_file.SecretFileError, match="not a regular file"):
        _secret_file.read(directory)


@POSIX_ONLY
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    pipe = tmp_path / "packagist.token"
    # Windows has no os.mkfifo; POSIX_ONLY skips the test there.
    make_fifo = getattr(os, "mkfifo")  # noqa: B009
    make_fifo(pipe, 0o600)
    outcome: list[BaseException] = []

    def attempt() -> None:
        try:
            _secret_file.read(pipe)
        except BaseException as exc:  # handed to the test thread
            outcome.append(exc)

    # A daemon thread: a read that waits for a writer must fail the test,
    # not keep the test run from ending.
    reader = threading.Thread(target=attempt, daemon=True)
    reader.start()
    reader.join(timeout=10)
    assert not reader.is_alive(), "reading a named pipe waited for a writer"
    assert len(outcome) == 1
    assert isinstance(outcome[0], _secret_file.SecretFileError)
    assert "not a regular file" in str(outcome[0])


@POSIX_ONLY
def test_a_file_of_another_user_is_refused(
    monkeypatch: pytest.MonkeyPatch, secret_file: Path
) -> None:
    monkeypatch.setattr(os, "getuid", lambda: secret_file.stat().st_uid + 1)
    with pytest.raises(_secret_file.SecretFileError, match="does not belong to you"):
        _secret_file.read(secret_file)
