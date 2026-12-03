# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read one credential from a file only its owner can read.

A credential on a command line is visible to every local user, and one in the
environment is inherited by every child process and shows up in an
environment listing. A private file is neither, and whatever names it carries
only a path. The rules match those of the Quay token file and ConClear's, so
one file can serve all of them.
"""

import os
import stat
import sys
from pathlib import Path

MAX_BYTES = 64 * 1024


class SecretFileError(ValueError):
    """The file is missing, unsafe, or does not hold one credential.

    The message names the file and the rule it breaks, never its content.
    """


def read(path: Path, *, what: str = "token file") -> str:
    """Return the one line a private regular file holds.

    The file must not be a symbolic link and, outside Windows, must belong to
    the current user and grant nothing to group or others. One trailing line
    break is allowed; whitespace or a control character anywhere else is not,
    because a credential never contains one and a second line would be sent as
    part of it. ``what`` names the file in messages.

    Raises:
        SecretFileError: The file breaks one of these rules or cannot be read.
    """
    if path.is_symlink():
        raise SecretFileError(f"the {what} {path} must not be a symbolic link")
    # O_NONBLOCK: opening a named pipe would otherwise wait for a writer
    # before the type check below could refuse it. It changes nothing for
    # the regular file that check admits.
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise SecretFileError(f"cannot open the {what} {path}: {exc.strerror}") from exc
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise SecretFileError(f"the {what} {path} is not a regular file")
        if sys.platform != "win32":
            if status.st_uid != os.getuid():
                raise SecretFileError(f"the {what} {path} does not belong to you")
            if stat.S_IMODE(status.st_mode) & 0o077:
                raise SecretFileError(
                    f"the {what} {path} is accessible to others; "
                    "restrict it with chmod 600"
                )
        content = b""
        while len(content) <= MAX_BYTES:
            chunk = os.read(descriptor, MAX_BYTES + 1 - len(content))
            if not chunk:
                break
            content += chunk
    except OSError as exc:
        raise SecretFileError(f"cannot read the {what} {path}: {exc.strerror}") from exc
    finally:
        os.close(descriptor)
    if len(content) > MAX_BYTES:
        raise SecretFileError(f"the {what} {path} is too large for a credential")
    try:
        secret = content.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        # The exception would quote the offending bytes.
        raise SecretFileError(f"the {what} {path} is not UTF-8") from None
    if not secret or any(char.isspace() or ord(char) < 32 for char in secret):
        raise SecretFileError(f"the {what} {path} does not hold one credential")
    return secret
