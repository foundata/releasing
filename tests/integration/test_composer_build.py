# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import gzip
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from releasing.artifacts import load_manifest, sha256_file
from tests.support import POSIX_ONLY, captured, write_lf

pytestmark = pytest.mark.integration
REPOSITORY = "foundata/roundcube-plugin-identity-from-directory"
PACKAGE = "foundata/identity_from_directory"
PREFIX = "identity_from_directory"
ARCHIVE = f"{PREFIX}-v2.3.0.tar.gz"
# The commit's own time, which every header in the archive must carry.
COMMITTED = "2024-05-14T01:33:52+02:00"
COMMITTED_EPOCH = 1715643232
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_AUTHOR_DATE": COMMITTED,
    "GIT_COMMITTER_DATE": COMMITTED,
}
README = "# Plugin\n\nSee [the guide](./doc/guide.md).\n"
CHANGELOG = f"""# Changelog

## [Unreleased]

- Nothing worth mentioning right now.


## [2.3.0] - 2026-12-03

- All functionality.


[unreleased]: https://github.com/{REPOSITORY}/compare/v2.3.0...HEAD
[2.3.0]: https://github.com/{REPOSITORY}/releases/tag/v2.3.0
"""
# Members as git archive orders a tree, below the directory the build adds.
MEMBERS = [
    f"{PREFIX}",
    f"{PREFIX}/.releasing.toml",
    f"{PREFIX}/CHANGELOG.md",
    f"{PREFIX}/README.md",
    f"{PREFIX}/bin",
    f"{PREFIX}/bin/tool.sh",
    f"{PREFIX}/composer.json",
    f"{PREFIX}/doc",
    f"{PREFIX}/doc/guide.md",
    f"{PREFIX}/{PREFIX}.php",
]


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *arguments],
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


def release(
    cwd: Path, *arguments: str, env: dict[str, str] | None = None, **kwargs: Any
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-m", "releasing", *arguments],
        cwd=cwd,
        env={**os.environ, **GIT_ENV, **(env or {})},
        capture_output=True,
        timeout=300,
        check=False,
        **kwargs,
    )


def composer_json(**fields: str) -> str:
    document = {"name": PACKAGE, "version": "v2.3.0", "type": "roundcube-plugin"}
    return json.dumps({**document, **fields}, indent=4) + "\n"


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    root = tmp_path / "plugin"
    (root / "doc").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / "tests" / "Unit").mkdir(parents=True)
    write_lf(root / "composer.json", composer_json())
    write_lf(root / "CHANGELOG.md", CHANGELOG)
    write_lf(root / "README.md", README)
    write_lf(root / "doc" / "guide.md", "# Guide\n")
    write_lf(root / "bin" / "tool.sh", "#!/bin/sh\n")
    write_lf(root / f"{PREFIX}.php", "<?php\n")
    write_lf(root / "DEVELOPMENT.md", "# Development\n")
    write_lf(root / "tests" / "Unit" / "PluginTest.php", "<?php\n")
    write_lf(
        root / ".gitattributes",
        ".git* export-ignore\nDEVELOPMENT.md export-ignore\n/tests export-ignore\n",
    )
    write_lf(
        root / ".releasing.toml",
        f'repository = "{REPOSITORY}"\necosystem = "composer"\n',
    )
    if sys.platform != "win32":
        (root / "bin" / "tool.sh").chmod(0o755)
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    git(root, "add", ".")
    # Windows has no executable bit to add; the index records it either way.
    git(root, "update-index", "--chmod=+x", "bin/tool.sh")
    git(root, "commit", "-q", "-m", "plugin: establish the example")
    return root


def members(archive: Path) -> list[str]:
    with tarfile.open(archive) as stream:
        return stream.getnames()


def test_a_composer_build_packs_the_revision_below_one_directory(
    plugin: Path,
) -> None:
    out = plugin.parent / "dist"

    result = release(plugin, "build", "--out", str(out), "--expect", "2.3.0")

    assert result.returncode == 0, result.stderr
    assert captured(result.stdout).splitlines() == [
        str(out / ARCHIVE),
        str(out / f"{ARCHIVE}.sha256"),
        str(out / "artifacts.json"),
    ]
    narration = captured(result.stderr)
    assert "Skipped preparing the README" in narration
    assert f"Built {ARCHIVE} from " in narration
    # export-ignore keeps the development files out, and every member lies
    # below the one directory.
    assert members(out / ARCHIVE) == MEMBERS
    with tarfile.open(out / ARCHIVE) as stream:
        packed = stream.extractfile(f"{PREFIX}/README.md")
        assert packed is not None
        # Packagist renders the repository's README; the archive keeps it as is.
        assert packed.read() == README.encode()
        document = stream.extractfile(f"{PREFIX}/composer.json")
        assert document is not None
        assert json.loads(document.read())["name"] == PACKAGE
    assert (out / f"{ARCHIVE}.sha256").read_bytes() == (
        f"{sha256_file(out / ARCHIVE)}  {ARCHIVE}\n".encode()
    )
    manifest = load_manifest(out / "artifacts.json")
    assert manifest.source_revision == git(plugin, "rev-parse", "HEAD").strip()
    assert (manifest.repository, manifest.version) == (REPOSITORY, "2.3.0")
    assert [(entry.filename, entry.size) for entry in manifest.artifacts] == [
        (ARCHIVE, (out / ARCHIVE).stat().st_size),
        (f"{ARCHIVE}.sha256", (out / f"{ARCHIVE}.sha256").stat().st_size),
    ]
    verified = release(plugin, "artifacts", "verify", str(out / "artifacts.json"))
    assert verified.returncode == 0, verified.stderr
    assert git(plugin, "status", "--porcelain") == ""


def test_the_archive_carries_nothing_from_the_machine_that_packed_it(
    plugin: Path, tmp_path: Path
) -> None:
    first = tmp_path / "first"
    assert release(plugin, "build", "--out", str(first)).returncode == 0
    # Another machine: another temporary directory, another umask and a Git
    # configuration that asks git archive for other modes.
    configuration = tmp_path / "gitconfig"
    write_lf(configuration, "[tar]\n\tumask = 0077\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    second = tmp_path / "second"
    result = release(
        plugin,
        "build",
        "--out",
        str(second),
        env={"GIT_CONFIG_GLOBAL": str(configuration), "TMPDIR": str(elsewhere)},
        **({} if sys.platform == "win32" else {"umask": 0o077}),
    )
    assert result.returncode == 0, result.stderr

    for name in (ARCHIVE, f"{ARCHIVE}.sha256"):
        assert (first / name).read_bytes() == (second / name).read_bytes()
    raw = (first / ARCHIVE).read_bytes()
    # The gzip header names no file and carries the commit time.
    assert raw[:3] == b"\x1f\x8b\x08"
    assert raw[3] == 0
    assert int.from_bytes(raw[4:8], "little") == COMMITTED_EPOCH
    with tarfile.open(first / ARCHIVE) as stream:
        headers = stream.getmembers()
        assert stream.pax_headers == {
            "comment": git(plugin, "rev-parse", "HEAD").strip()
        }
    assert {
        (info.mtime, info.uid, info.gid, info.uname, info.gname) for info in headers
    } == {(COMMITTED_EPOCH, 0, 0, "root", "root")}
    modes = {info.name: info.mode for info in headers}
    assert modes[PREFIX] == modes[f"{PREFIX}/doc"] == 0o775
    assert modes[f"{PREFIX}/bin/tool.sh"] == 0o775
    assert modes[f"{PREFIX}/composer.json"] == 0o664
    # The bytes inside the compression are those of the tar, nothing else.
    with gzip.open(first / ARCHIVE) as stream:
        assert stream.read().endswith(b"\0" * 1024)


@POSIX_ONLY
def test_a_tar_umask_that_masks_the_owner_keeps_the_executable_bit(
    plugin: Path, tmp_path: Path
) -> None:
    # git archive writes (0777 or 0666) & ~tar.umask, so a tar.umask with the
    # 0100 bit would leave nothing that tells an executable apart.
    first = tmp_path / "first"
    assert release(plugin, "build", "--out", str(first)).returncode == 0
    configuration = tmp_path / "gitconfig"
    write_lf(configuration, "[tar]\n\tumask = 0177\n")
    second = tmp_path / "second"
    result = release(
        plugin,
        "build",
        "--out",
        str(second),
        env={"GIT_CONFIG_GLOBAL": str(configuration)},
    )
    assert result.returncode == 0, result.stderr

    with tarfile.open(second / ARCHIVE) as stream:
        assert stream.getmember(f"{PREFIX}/bin/tool.sh").mode == 0o775
    assert (first / ARCHIVE).read_bytes() == (second / ARCHIVE).read_bytes()


@pytest.mark.parametrize(
    "name, declaration",
    [
        (".releasing.toml", ""),
        ("releasing.toml", ""),
        ("pyproject.toml", "[tool.releasing]\n"),
    ],
)
def test_a_declaration_kept_out_of_the_archive_still_declares_the_release(
    plugin: Path, tmp_path: Path, name: str, declaration: str
) -> None:
    # A project may count its declaration among the repository mechanics that
    # export-ignore keeps out of the archive. The declaration is read from
    # the commit, so config check, build and tag create agree.
    git(plugin, "rm", "-q", ".releasing.toml")
    write_lf(
        plugin / name,
        declaration + f'repository = "{REPOSITORY}"\necosystem = "composer"\n',
    )
    with (plugin / ".gitattributes").open("a", encoding="utf-8", newline="\n") as file:
        file.write(f"/{name} export-ignore\n")
    git(plugin, "add", ".")
    git(plugin, "commit", "-q", "-m", "release: keep the declaration out of archives")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(plugin, "remote", "add", "origin", str(remote))
    git(plugin, "push", "-q", "-u", "origin", "main")
    out = tmp_path / "dist"

    checked = release(plugin, "config", "check")
    built = release(plugin, "build", "--out", str(out), "--expect", "2.3.0")
    tagged = release(
        plugin,
        "tag",
        "create",
        "2.3.0",
        "--offline",
        "--manifest",
        str(out / "artifacts.json"),
    )

    assert checked.returncode == 0, checked.stderr
    assert f"{name}: valid release declaration\n" in captured(checked.stdout)
    assert built.returncode == 0, built.stderr
    assert members(out / ARCHIVE) == [
        member for member in MEMBERS if member != f"{PREFIX}/.releasing.toml"
    ]
    assert (tagged.returncode, tagged.stdout) == (0, b"v2.3.0\n"), tagged.stderr


def test_attributes_the_machine_declares_change_no_member(
    plugin: Path, tmp_path: Path
) -> None:
    attributes = tmp_path / "attributes"
    write_lf(attributes, "README.md export-ignore\n/doc export-ignore\n")
    configuration = tmp_path / "gitconfig"
    write_lf(configuration, f"[core]\n\tattributesFile = {attributes.as_posix()}\n")
    out = tmp_path / "dist"

    result = release(
        plugin,
        "build",
        "--out",
        str(out),
        env={"GIT_CONFIG_GLOBAL": str(configuration)},
    )

    assert result.returncode == 0, result.stderr
    assert members(out / ARCHIVE) == MEMBERS


def test_a_declared_archive_prefix_names_the_directory_and_the_file(
    plugin: Path,
) -> None:
    write_lf(
        plugin / ".releasing.toml",
        f'repository = "{REPOSITORY}"\necosystem = "composer"\n'
        'archive-prefix = "identity-plugin"\n',
    )
    git(plugin, "commit", "-qam", "release: name the archive directory")
    out = plugin.parent / "dist"

    result = release(plugin, "build", "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in out.iterdir()) == [
        "artifacts.json",
        "identity-plugin-v2.3.0.tar.gz",
        "identity-plugin-v2.3.0.tar.gz.sha256",
    ]
    assert members(out / "identity-plugin-v2.3.0.tar.gz") == [
        name.replace(PREFIX, "identity-plugin", 1) for name in MEMBERS
    ]


def test_a_composer_dry_run_names_the_archive_and_writes_nothing(
    plugin: Path,
) -> None:
    out = plugin.parent / "dist"

    result = release(plugin, "build", "--out", str(out), "--dry-run")

    assert result.returncode == 0, result.stderr
    assert f"Would pack {git(plugin, 'rev-parse', 'HEAD')[:12]} below {PREFIX}/" in (
        captured(result.stderr)
    )
    assert result.stdout == b""
    assert not out.exists()


@pytest.mark.parametrize(
    "document, expect, error",
    [
        (composer_json(name="Foundata/Plugin"), "2.3.0", "states no package name"),
        (composer_json(version="v2.3.1"), "2.3.0", "expected 2.3.0, sites state 2.3.1"),
    ],
)
def test_a_composer_json_that_does_not_name_this_release_is_refused(
    plugin: Path, document: str, expect: str, error: str
) -> None:
    write_lf(plugin / "composer.json", document)
    git(plugin, "commit", "-qam", "composer: change the package")
    out = plugin.parent / "dist"

    result = release(plugin, "build", "--out", str(out), "--expect", expect)

    assert result.returncode == 1
    assert error in captured(result.stderr)
    assert b"Traceback" not in result.stderr
    assert not out.exists()


@POSIX_ONLY
def test_a_composer_build_refuses_a_symbolic_link(plugin: Path) -> None:
    (plugin / "doc" / "latest.md").symlink_to("guide.md")
    git(plugin, "add", ".")
    git(plugin, "commit", "-qm", "doc: point at the guide")
    out = plugin.parent / "dist"

    result = release(plugin, "build", "--out", str(out))

    assert result.returncode == 1
    assert captured(result.stderr).endswith(
        "Error: doc/latest.md: a Composer archive holds regular files and "
        "directories only, not links or special files\n"
    )
    assert not out.exists()
