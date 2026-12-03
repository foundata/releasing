# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import hashlib
import io
import json
import os
import subprocess
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

import releasing
from releasing import cli, status, verify
from tests.support import FIXTURES, write_lf

pytestmark = pytest.mark.integration
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_ALLOW_PROTOCOL": "file",
}
PACKAGE = "foundata/identity_from_directory"
REPOSITORY = "foundata/roundcube-plugin-identity-from-directory"
API = "https://packagist.org/api/update-package"
P2 = f"https://repo.packagist.org/p2/{PACKAGE}.json"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE = f"https://api.github.com/repos/{REPOSITORY}/releases/tags/v2.2.1"
TOKEN = "s3cr3t-T0KEN"
ARCHIVE = "identity_from_directory-v2.2.1.tar.gz"
CHANGELOG = f"""# Changelog

## [Unreleased]

- Nothing worth mentioning right now.


## [2.2.1] - 2024-05-13

- All functionality.


[unreleased]: https://github.com/{REPOSITORY}/compare/v2.2.1...HEAD
[2.2.1]: https://github.com/{REPOSITORY}/releases/tag/v2.2.1
"""


class Response(io.BytesIO):
    status = 200
    url = API

    @override
    def __enter__(self) -> "Response":
        return self

    @override
    def __exit__(self, *_: object) -> None:
        self.close()


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *arguments],
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


@pytest.fixture
def plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Composer package whose release tag v2.2.1 is on its remote."""
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("PACKAGIST_TOKEN_PATH", raising=False)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    root = tmp_path / "plugin"
    root.mkdir()
    write_lf(root / "README.md", "# Plugin\n")
    write_lf(root / "CHANGELOG.md", CHANGELOG)
    write_lf(
        root / "composer.json",
        json.dumps({"name": PACKAGE, "version": "v2.2.1"}, indent=4) + "\n",
    )
    write_lf(
        root / "releasing.toml",
        f'repository = "{REPOSITORY}"\necosystem = "composer"\n',
    )
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "plugin: establish the example")
    git(root, "remote", "add", "origin", str(remote))
    git(root, "tag", "-a", "v2.2.1", "-m", "version 2.2.1")
    git(root, "push", "-q", "-u", "origin", "main", "refs/tags/v2.2.1")
    return root


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


def listing(reference: str) -> bytes:
    """The recorded Packagist metadata, with v2.2.1 at ``reference``."""
    document = json.loads(
        (FIXTURES / "packagist" / "identity_from_directory.json").read_text(
            encoding="utf-8"
        )
    )
    document["packages"][PACKAGE][0]["source"]["reference"] = reference
    return json.dumps(document).encode()


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Packagist and the forge, answering from what the test puts here.

    The forge release carries the archive ``manifest`` records, with its digest.
    """
    state: dict[str, Any] = {
        "requests": [],
        "p2": b"{}",
        "post": 202,
        "assets": [{"name": ARCHIVE, "digest": "sha256:" + "b" * 64}],
    }

    def urlopen(request: Any, timeout: float = 0) -> Response:
        state["requests"].append(request)
        if request.full_url == API:
            if state["post"] != 202:
                body = {"status": "error", "message": f"Invalid credentials {TOKEN}"}
                raise urllib.error.HTTPError(
                    API,
                    state["post"],
                    "Refused",
                    Message(),
                    io.BytesIO(json.dumps(body).encode()),
                )
            response = Response(b'{"status": "success", "jobs": ["1a2b3c"]}')
            response.status = 202
            return response
        if request.full_url == P2:
            return Response(state["p2"])
        if request.full_url == RELEASE:
            document = {"tag_name": "v2.2.1", "assets": state["assets"]}
            return Response(json.dumps(document).encode())
        assert request.full_url == LATEST
        return Response(b'{"tag_name": "v2.2.1"}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(verify, "sleep", lambda seconds: None)
    return state


def manifest(directory: Path, revision: str) -> Path:
    path = directory / "artifacts.json"
    write_lf(
        path,
        json.dumps(
            {
                "repository": REPOSITORY,
                "version": "2.2.1",
                "sourceRevision": revision,
                "artifacts": [{"filename": ARCHIVE, "sha256": "b" * 64}],
            }
        ),
    )
    return path


def attach_manifest(services: dict[str, Any], path: Path) -> None:
    """Attach the manifest beside the archive, as forge release-create does."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    services["assets"].append({"name": "artifacts.json", "digest": f"sha256:{digest}"})


def token_file(directory: Path) -> Path:
    path = directory / "packagist.token"
    path.write_bytes(f"maintainer:{TOKEN}\n".encode())
    path.chmod(0o600)
    return path


def test_publish_notifies_packagist_without_reading_the_files(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PACKAGIST_TOKEN_PATH", str(token_file(tmp_path)))
    path = manifest(tmp_path, head(plugin))

    assert cli.main(["publish", str(path), "--project", str(plugin)]) == 0

    (request,) = services["requests"]
    assert json.loads(request.data) == {
        "repository": f"https://github.com/{REPOSITORY}"
    }
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == f"» POST {API} → 202\n» Published 2.2.1 to packagist\n"


@pytest.mark.parametrize("named", [True, False])
def test_a_dry_run_shows_the_notification_and_sends_nothing(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: bool,
) -> None:
    if named:
        monkeypatch.setenv("PACKAGIST_TOKEN_PATH", str(token_file(tmp_path)))
    path = manifest(tmp_path, head(plugin))

    result = cli.main(["publish", str(path), "--project", str(plugin), "--dry-run"])

    assert result == 0
    assert services["requests"] == []
    output = capsys.readouterr()
    assert output.out == ""
    user = "maintainer" if named else "USERNAME"
    assert output.err.endswith(
        f"» Would send POST {API} with Authorization: Bearer {user}:******** and "
        f'{{"repository": "https://github.com/{REPOSITORY}"}}\n'
        "» Would publish 2.2.1 to packagist\n"
    )
    assert ("WARNING: PACKAGIST_TOKEN_PATH is unset" in output.err) is not named
    assert TOKEN not in output.err


def test_publish_without_a_token_file_warns_and_refuses(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = manifest(tmp_path, head(plugin))

    assert cli.main(["publish", str(path), "--project", str(plugin)]) == 1

    assert services["requests"] == []
    output = capsys.readouterr()
    assert "WARNING: PACKAGIST_TOKEN_PATH is unset" in output.err
    assert "Error: PACKAGIST_TOKEN_PATH is unset" in output.err


def test_a_refused_notification_never_shows_the_token(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PACKAGIST_TOKEN_PATH", str(token_file(tmp_path)))
    services["post"] = 403
    path = manifest(tmp_path, head(plugin))

    assert cli.main(["publish", str(path), "--project", str(plugin)]) == 1

    output = capsys.readouterr()
    assert "did not accept the credential (HTTP 403): Invalid credentials ********" in (
        output.err
    )
    assert TOKEN not in output.out + output.err


@pytest.mark.parametrize("with_manifest", [False, True])
def test_verify_compares_packagist_with_the_pushed_tag(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    with_manifest: bool,
) -> None:
    revision = head(plugin)
    services["p2"] = listing(revision)
    arguments = ["--version", "2.2.1"]
    if with_manifest:
        path = manifest(tmp_path, revision)
        attach_manifest(services, path)
        arguments = [str(path)]

    assert cli.main(["verify", *arguments, "--project", str(plugin)]) == 0

    output = capsys.readouterr()
    assert output.out == ""
    # With a manifest, the forge release serves the archive it records.
    assets = (
        f"» GET {RELEASE} → 200\n"
        "» Verified the github release v2.2.1 carries the validated files\n"
        if with_manifest
        else ""
    )
    assert output.err == (
        f"» Verified origin has v2.2.1 at {revision[:12]}\n"
        f"» GET {P2} → 200\n"
        f"» Verified packagist lists {PACKAGE} v2.2.1 at {revision[:12]}\n"
        + assets
        + f"» GET {LATEST} → 200\n"
        "» Verified github reports v2.2.1 as the latest release\n"
    )


@pytest.mark.parametrize(
    "assets, problem",
    [
        ([], f"{ARCHIVE}: not attached"),
        (
            [{"name": ARCHIVE, "digest": "sha256:" + "c" * 64}],
            f"{ARCHIVE}: attached digest differs from the validated file",
        ),
        (
            [
                {"name": ARCHIVE, "digest": "sha256:" + "b" * 64},
                {"name": "other.zip", "digest": "sha256:" + "d" * 64},
            ],
            "other.zip: attached but not in the manifest",
        ),
    ],
)
def test_verify_fails_when_the_forge_release_carries_other_files(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    assets: list[dict[str, str]],
    problem: str,
) -> None:
    services["p2"] = listing(head(plugin))
    services["assets"] = assets

    path = manifest(tmp_path, head(plugin))

    assert cli.main(["verify", str(path), "--project", str(plugin)]) == 1

    error = capsys.readouterr().err
    assert "the github release v2.2.1 carries other files than were validated" in (
        error
    )
    assert f"  {problem}\n" in error
    assert LATEST not in [request.full_url for request in services["requests"]]


@pytest.mark.parametrize("attached", ["missing", "altered", "undigested"])
@pytest.mark.parametrize("command", ["verify", "status"])
def test_the_attached_manifest_is_checked_like_its_files(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    attached: str,
    command: str,
) -> None:
    monkeypatch.setattr(status, "sleep", lambda seconds: None)
    revision = head(plugin)
    services["p2"] = listing(revision)
    path = manifest(tmp_path, revision)
    if attached != "missing":
        digest = "sha256:" + "e" * 64 if attached == "altered" else None
        services["assets"].append({"name": "artifacts.json", "digest": digest})
    arguments = (
        ["verify", str(path)]
        if command == "verify"
        else ["status", "2.2.1", "--manifest", str(path)]
    )

    assert cli.main([*arguments, "--project", str(plugin)]) == 1

    output = capsys.readouterr()
    problem = {
        "missing": "artifacts.json: not attached",
        "altered": "artifacts.json: attached digest differs from the validated file",
        "undigested": "artifacts.json: the forge reports no SHA-256",
    }[attached]
    assert problem in output.err + output.out


def test_verify_fails_when_packagist_lists_another_commit(
    plugin: Path, services: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    services["p2"] = listing("c" * 40)

    assert cli.main(["verify", "--version", "2.2.1", "--project", str(plugin)]) == 1

    output = capsys.readouterr()
    assert f"packagist lists {PACKAGE} v2.2.1 at cccccccccccc" in output.err
    assert LATEST not in [request.full_url for request in services["requests"]]


def test_verify_fails_when_the_artifacts_came_from_another_commit(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = manifest(tmp_path, "c" * 40)

    assert cli.main(["verify", str(path), "--project", str(plugin)]) == 1

    assert "the artifacts were built from cccccccccccc" in capsys.readouterr().err
    assert services["requests"] == []


def test_verify_needs_the_tag_on_the_remote(
    plugin: Path, services: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    git(plugin, "push", "-q", "origin", ":refs/tags/v2.2.1")

    assert cli.main(["verify", "--version", "2.2.1", "--project", str(plugin)]) == 1

    assert "v2.2.1 is not on origin; push it first" in capsys.readouterr().err
    assert services["requests"] == []


def test_status_shows_what_packagist_lists_in_the_index_row(
    plugin: Path, services: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    revision = head(plugin)
    services["p2"] = listing(revision)

    assert cli.main(["status", "2.2.1", "--project", str(plugin)]) == 0

    output = capsys.readouterr()
    assert (
        f"ok       index          packagist lists {PACKAGE} v2.2.1 at {revision[:12]}"
        in output.out
    )
    assert output.out.endswith("v2.2.1: released\n")


@pytest.mark.parametrize("contact", [None, "releases@example.com"])
def test_every_request_names_the_declared_contact(
    plugin: Path,
    tmp_path: Path,
    services: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    contact: str | None,
) -> None:
    # The declaration's contact is how a service reaches whoever releases; a
    # project that declares none sends no address.
    if contact is not None:
        with (plugin / "releasing.toml").open("a", encoding="utf-8") as file:
            file.write(f'contact = "{contact}"\n')
    monkeypatch.setenv("PACKAGIST_TOKEN_PATH", str(token_file(tmp_path)))
    monkeypatch.setattr(status, "sleep", lambda seconds: None)
    revision = git(plugin, "rev-parse", "v2.2.1^{commit}").strip()
    services["p2"] = listing(revision)
    path = manifest(tmp_path, revision)
    attach_manifest(services, path)
    project = ["--project", str(plugin)]

    assert cli.main(["publish", str(path), *project]) == 0
    assert cli.main(["verify", str(path), *project]) == 0
    assert cli.main(["status", "2.2.1", "--manifest", str(path), *project]) == 0

    agents = {
        (request.full_url, request.get_header("User-agent"))
        for request in services["requests"]
    }
    product = f"foundata-releasing/{releasing.__version__}"
    expected = product if contact is None else f"{product} (mailto={contact})"
    assert agents == {(url, expected) for url in (API, P2, RELEASE, LATEST)}
