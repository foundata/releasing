# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Export a committed source tree, owning only the temporary Git archive."""

import os
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from releasing import processes, reporting
from releasing.config import (
    PYPROJECT,
    STANDALONES,
    ConfigError,
    ReleaseConfig,
    load_release_config,
)

# The mode Git records for a symbolic link.
_SYMLINK = "120000"


class BuildError(RuntimeError):
    """The revision cannot be exported, prepared or built."""

    # Keep the public exception name in tracebacks and serialized exceptions.
    __module__ = "releasing.build"


def export(
    root: Path, revision: str, destination: Path, *, archive: Path | None = None
) -> None:
    """Extract ``revision`` of the repository at ``root`` into ``destination``.

    The caller owns the destination, including any partial extraction left by
    a failure. This function owns and cleans up only its temporary archive.
    ``archive`` keeps the tar ``git archive`` writes at that path instead, for
    a caller that packs the same members again; the caller owns that file.
    """
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="releasing-export-") as value:
        tar = Path(value) / "source.tar" if archive is None else archive
        reporting.phase(f"Exporting {revision[:12]} into a temporary directory")
        # A release is a commit, so two machines exporting it must produce the
        # same bytes. git archive applies core.autocrlf and core.eol, which
        # Git for Windows sets to convert by default, and the difference
        # reaches the published artifact. Neither is the repository's
        # decision, so both are switched off here; an eol attribute the
        # repository declares still wins and still applies. The same goes for
        # attributes the machine declares, in the file core.attributesFile
        # names or Git's default for it and in the system-wide file: an
        # export-ignore there would drop files from the artifact.
        # $GIT_DIR/info/attributes still applies; Git has no switch for it.
        # tar.umask decides the modes git archive writes, and one that masks
        # the owner's execute bit makes an executable an ordinary file; Git's
        # default 0002 keeps every bit a member's mode is told apart by.
        processes.git(
            root,
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
            "-c",
            f"core.attributesFile={os.devnull}",
            "-c",
            "tar.umask=0002",
            "archive",
            "--format=tar",
            revision,
            stdout=tar,
            environment={"GIT_ATTR_NOSYSTEM": "1"},
            echo=True,
        )
        try:
            with tarfile.open(tar, mode="r:") as stream:
                members = stream.getmembers()
                for member in members:
                    _safe_member(member.name)
                    if member.issym() or member.islnk():
                        continue
                    if not (member.isfile() or member.isdir()):
                        raise BuildError(f"unsupported archive member {member.name}")
                stream.extractall(destination, members=members, filter="tar")
        except (OSError, tarfile.TarError) as exc:
            raise BuildError(f"cannot extract the exported revision: {exc}") from exc


def committed_config(root: Path, revision: str, exported: Path) -> ReleaseConfig:
    """Load the declaration ``revision`` commits, for its export at ``exported``.

    The declaration is read from the commit rather than from the export:
    ``export-ignore`` decides what an archive ships, and a project may keep its
    declaration out of it. The files the declaration names are still checked
    in the export.
    """
    names = (PYPROJECT, *STANDALONES)
    listing = processes.git(root, "ls-tree", "-z", revision, "--", *names)
    committed: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="releasing-declaration-") as value:
        blob = Path(value) / "blob"
        for entry in filter(None, listing.split("\0")):
            details, _, name = entry.partition("\t")
            mode, kind, identifier = details.split()
            if kind != "blob" or name not in names:
                continue
            if mode == _SYMLINK:
                # A link may name a file outside the revision, even outside
                # the repository, and the release would follow whatever it
                # holds; the declaration must be the commit's own file.
                raise ConfigError(
                    f"{name} at {revision[:12]} is a symbolic link; the release "
                    "declaration must be a regular file"
                )
            processes.git(root, "cat-file", "blob", identifier, stdout=blob)
            committed[name] = blob.read_bytes()
    return load_release_config(exported, committed=committed)


def _safe_member(name: str) -> None:
    member = PurePosixPath(name)
    if (
        "\x00" in name
        or "\\" in name
        or member.is_absolute()
        or any(part in {"", ".", ".."} for part in member.parts)
    ):
        raise BuildError(f"unsafe archive member {name!r}")
