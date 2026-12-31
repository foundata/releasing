# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify the download and directory entry against a pushed tag and a stub forge."""

import io
import json
import os
import subprocess
import urllib.error
import urllib.request
from dataclasses import replace
from email.message import Message
from pathlib import Path

import pytest

from releasing import artifacts, build, cli, fetch
from tests.support import write_lf

pytestmark = pytest.mark.integration
REPOSITORY = "foundata/dokuwiki-plugin-example"
DATE = "2024-02-29"
ZIP = f"dokuwiki-plugin-example-{DATE}.zip"
WEB = f"https://github.com/{REPOSITORY}"
RELEASES = f"https://api.github.com/repos/{REPOSITORY}/releases"
DOWNLOAD = f"{WEB}/releases/download/{DATE}/{ZIP}"
CHANGELOG = f"""# Changelog

## [Unreleased]

- Nothing worth mentioning right now.


## [{DATE}]

- First release.


[unreleased]: {WEB}/compare/{DATE}...HEAD
[{DATE}]: {WEB}/releases/tag/{DATE}
"""


class Response(io.BytesIO):
    status = 200


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, value in {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_ALLOW_PROTOCOL": "file",
        "GH_TOKEN": "api-test-only",
    }.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "plugin"
    root.mkdir()

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            check=True,
            timeout=60,
            text=True,
        )

    write_lf(root / "plugin.info.txt", f"base example\ndate {DATE}\n")
    write_lf(root / "CHANGELOG.md", CHANGELOG)
    write_lf(
        root / ".releasing.toml",
        f'repository = "{REPOSITORY}"\necosystem = "dokuwiki"\ncontact = "dev@example.org"\n',
    )
    remote = str(tmp_path / "remote.git")
    git("init", "--bare", remote)
    git("init", "-b", "main")
    git("add", ".")
    git("commit", "-m", "plugin: introduce the extension")
    build.build(root, out=tmp_path / "dist", expect=DATE)
    git("remote", "add", "origin", remote)
    git("tag", "-a", DATE, "-m", f"version {DATE}")
    git("push", "-u", "origin", "main", f"refs/tags/{DATE}")
    return root


def manifest(project: Path) -> Path:
    return project.parent / "dist" / "artifacts.json"


@pytest.fixture
def responses(project: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    archive = manifest(project).with_name(ZIP)
    attachments = [
        {"name": ZIP, "digest": f"sha256:{artifacts.sha256_file(archive)}"},
        {
            "name": "artifacts.json",
            "digest": f"sha256:{artifacts.sha256_file(manifest(project))}",
        },
    ]
    content = {
        f"{RELEASES}/tags/{DATE}": json.dumps({"assets": attachments}).encode(),
        f"{RELEASES}/latest": json.dumps({"tag_name": DATE}).encode(),
        DOWNLOAD: archive.read_bytes(),
    }
    # Verification only needs the manifest locally.
    archive.unlink()

    def urlopen(request: urllib.request.Request, timeout: float) -> Response:
        assert timeout == fetch.TIMEOUT
        url = request.full_url
        assert request.get_header("User-agent") == fetch.user_agent("dev@example.org")
        if url == DOWNLOAD:
            assert not request.has_header("Authorization")
        else:
            assert request.get_header("Authorization") == "Bearer api-test-only"
        if url not in content:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        return Response(content[url])

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return content


def run(project: Path, *args: str) -> int:
    return cli.main([*args, "--project", str(project)])


def test_published_zip_supplies_the_directory_fields_only_when_verified(
    project: Path, responses: dict[str, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(manifest(project))
    assert run(project, "verify", path, "--version", DATE) == 0
    assert capsys.readouterr().out == f"lastupdate : {DATE}\ndownloadurl: {DOWNLOAD}\n"
    del responses[DOWNLOAD]
    assert run(project, "status", DATE, "--manifest", path) == 0
    output = capsys.readouterr().out
    assert f"manifest records {ZIP}" in output
    assert "with the validated files" in output
    assert "this ecosystem publishes nothing" not in output


@pytest.mark.parametrize(
    ("url", "content", "problem"),
    [
        (f"{RELEASES}/tags/{DATE}", b'{"assets":[]}', "not attached"),
        (f"{RELEASES}/latest", b'{"tag_name":"older"}', "older as latest"),
        (DOWNLOAD, None, "HTTP 404"),
        (DOWNLOAD, b"wrong bytes", "differs from the validated ZIP"),
        (DOWNLOAD, b"!" * 65537, "exceeds the validated size"),
    ],
    ids=["missing-asset", "older-tag", "unavailable", "wrong-bytes", "too-large"],
)
def test_a_failed_check_withholds_the_directory_fields(
    project: Path,
    responses: dict[str, bytes],
    capsys: pytest.CaptureFixture[str],
    url: str,
    content: bytes | None,
    problem: str,
) -> None:
    if content is None:
        del responses[url]
    else:
        responses[url] = content
    assert run(project, "verify", str(manifest(project))) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert problem in output.err
    if "not attached" in problem:
        assert run(project, "status", DATE, "--manifest", str(manifest(project))) == 1
        assert "problem  forge release" in capsys.readouterr().out


def test_a_release_needs_the_manifest_for_the_tagged_revision(
    project: Path, responses: dict[str, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    path = manifest(project)
    assert run(project, "verify") == 1
    assert "manifest" in capsys.readouterr().err
    assert run(project, "status", DATE) == 1
    assert "unknown  release ZIP" in capsys.readouterr().out
    assert run(project, "verify", str(path), "--version", "2024-02-28") == 1
    assert "2024-02-28" in capsys.readouterr().err
    original = artifacts.load_manifest(path)
    write_lf(path, artifacts.dump_manifest(replace(original, source_revision="f" * 40)))
    assert run(project, "verify", str(path)) == 1
    assert "built from" in capsys.readouterr().err
    write_lf(
        path, artifacts.dump_manifest(replace(original, repository="wrong/plugin"))
    )
    assert run(project, "status", DATE, "--offline", "--manifest", str(path)) == 1
    assert "problem  release ZIP" in capsys.readouterr().out
