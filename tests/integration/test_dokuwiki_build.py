# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from releasing import artifacts, cli
from tests.support import POSIX_ONLY, write_lf

pytestmark = pytest.mark.integration
DATE = "2024-02-29"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, text=True, capture_output=True, check=True, timeout=60
    ).stdout.strip()


def extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, base: str
) -> Path:
    for key, value in {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_DATE": "2024-03-01T01:00:00+02:00",
    }.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "extension"
    root.mkdir()
    repository = f"foundata/dokuwiki-{kind}-{base}"
    files = {
        ".releasing.toml": f'ecosystem = "dokuwiki"\nrepository = "{repository}"\n',
        ".gitattributes": "/DEVELOPMENT.md export-ignore\n",
        ".github/workflows/test.yml": "# Test\n",
        "_test/example.php": "<?php\n",
        "tests/example.php": "<?php\n",
        "DEVELOPMENT.md": "# Development\n",
        "COPYING": "License\n",
        f"{kind}.info.txt": f"base     {base}\ndate     {DATE}\n",
        "CHANGELOG.md": (
            "# Changelog\n\n## [Unreleased]\n\n"
            f"## [{DATE}]\n\n- First release.\n\n"
            f"[unreleased]: https://github.com/{repository}/compare/{DATE}...HEAD\n"
            f"[{DATE}]: https://github.com/{repository}/releases/tag/{DATE}\n"
        ),
    }
    if kind == "plugin":
        files.update({"action.php": "<?php\n", "deleted.files": "VERSION\n"})
    else:
        files.update(
            {
                "main.php": "<?php\n",
                "VERSION": DATE + "\n",
                ".htaccess": "# Apache\n",
                "user/style.css.dist": "/* style */\n",
            }
        )
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        write_lf(path, text)
    git(root, "init", "-q", "-b", "master")
    git(root, "add", ".")
    git(root, "commit", "-qm", "extension: establish the example")
    return root


@pytest.mark.parametrize(
    "kind,base,shipped",
    [
        ("plugin", "metaheaders", {"action.php", "deleted.files"}),
        (
            "template",
            "mnml-blog",
            {"main.php", "VERSION", ".htaccess", "user/style.css.dist"},
        ),
    ],
)
def test_dokuwiki_build_packages_the_committed_extension(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    base: str,
    shipped: set[str],
) -> None:
    root = extension(tmp_path, monkeypatch, kind, base)
    out = tmp_path / "dist"
    name = f"dokuwiki-{kind}-{base}"
    filename = f"{name}-{DATE}.zip"
    args = ["build", "--project", str(root), "--expect", DATE, "--out"]
    assert cli.main([*args, str(out), "--dry-run"]) == 0
    assert filename in capsys.readouterr().err
    assert not out.exists()
    assert cli.main([*args, str(out)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        str(out / filename),
        str(out / "artifacts.json"),
    ]
    archive = out / filename
    with zipfile.ZipFile(archive) as packed:
        paths = shipped | {"CHANGELOG.md", "COPYING", f"{kind}.info.txt"}
        assert set(packed.namelist()) == {f"{base}/{path}" for path in paths}
        for path in paths:
            assert packed.read(f"{base}/{path}") == (root / path).read_bytes()
        assert {info.date_time for info in packed.infolist()} == {
            (2024, 2, 29, 23, 0, 0)
        }
    manifest = artifacts.load_manifest(out / "artifacts.json")
    assert manifest.repository == f"foundata/{name}"
    assert manifest.version == DATE
    assert manifest.source_revision == git(root, "rev-parse", "HEAD")
    assert manifest.artifacts == (
        artifacts.ManifestEntry(
            filename, artifacts.sha256_file(archive), archive.stat().st_size
        ),
    )
    assert cli.main(["artifacts", "check", str(archive), "--project", str(root)]) == 0
    assert cli.main(["artifacts", "check", str(archive), "--version", DATE]) == 0
    assert git(root, "status", "--porcelain") == ""

    write_lf(root / f"{kind}.info.txt", "uncommitted change\n")
    write_lf(root / ".releasing.toml", "")
    other = tmp_path / "rebuilt"
    assert cli.main([*args, str(other)]) == 0
    assert (other / filename).read_bytes() == archive.read_bytes()


def test_a_committed_version_cannot_disappear_from_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = extension(tmp_path, monkeypatch, "template", "vector")
    write_lf(root / ".gitattributes", "/VERSION export-ignore\n")
    git(root, "commit", "-qam", "template: exclude VERSION")
    out = tmp_path / "dist"
    assert cli.main(["build", "--project", str(root), "--out", str(out)]) == 1
    assert (
        "VERSION: DokuWiki version files cannot be export-ignored"
        in capsys.readouterr().err
    )
    assert not out.exists()


@POSIX_ONLY
def test_dokuwiki_build_refuses_a_symbolic_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = extension(tmp_path, monkeypatch, "plugin", "metaheaders")
    (root / "helper.php").symlink_to("action.php")
    git(root, "add", ".")
    git(root, "commit", "-qm", "plugin: add a link")
    out = tmp_path / "dist"
    assert cli.main(["build", "--project", str(root), "--out", str(out)]) == 1
    assert "helper.php: expected a regular file" in capsys.readouterr().err
    assert not out.exists()
