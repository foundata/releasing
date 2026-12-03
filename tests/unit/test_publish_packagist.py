# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest
from typing_extensions import override

from releasing import processes, publish, reporting
from releasing.artifacts import Manifest, ManifestEntry
from tests.support import POSIX_ONLY

USER = "maintainer"
TOKEN = "s3cr3t-T0KEN"
CREDENTIAL = f"{USER}:{TOKEN}"
API = "https://packagist.org/api/update-package"
REPOSITORY_URL = "https://github.com/foundata/roundcube-plugin-identity-from-directory"
PLAN = publish.PublishPlan(
    index="packagist", version="2.2.1", uploads=(), repository_url=REPOSITORY_URL
)


class Response(io.BytesIO):
    status = 202
    url = API

    @override
    def __enter__(self) -> "Response":
        return self

    @override
    def __exit__(self, *_: object) -> None:
        self.close()


class FakePackagist:
    """Stands in for ``urlopen``: records every request and gives one answer.

    The default answer is the one Packagist documents for a queued update.
    """

    def __init__(
        self,
        *,
        status: int = 202,
        body: object = None,
        unreachable: bool = False,
    ) -> None:
        self.status = status
        self.body = {"status": "success", "jobs": ["1a2b3c"]} if body is None else body
        self.unreachable = unreachable
        # Where urllib's redirect handling ended up; Packagist itself by default.
        self.answered_by = API
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float = 0) -> Response:
        self.requests.append(request)
        if self.unreachable:
            raise urllib.error.URLError("timed out")
        payload = json.dumps(self.body).encode()
        if self.status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, self.status, "Refused", Message(), io.BytesIO(payload)
            )
        response = Response(payload)
        response.status = self.status
        response.url = self.answered_by
        return response


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "packagist.token"
    path.write_bytes(CREDENTIAL.encode() + b"\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def packagist(monkeypatch: pytest.MonkeyPatch) -> FakePackagist:
    server = FakePackagist()
    monkeypatch.setattr(urllib.request, "urlopen", server)

    def refuse(*args: object, **kwargs: object) -> str:
        pytest.fail("a notification runs no program, so no argument can carry a token")

    monkeypatch.setattr(processes, "run", refuse)
    return server


def environ(path: Path) -> dict[str, str]:
    return {publish.PACKAGIST_TOKEN_PATH: str(path)}


def exposed(error: BaseException) -> str:
    """Every text the exception and the ones it chains to would show."""
    texts = []
    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        texts += [str(current), repr(current), *map(str, current.args)]
        pending += [current.__cause__, current.__context__]
    return "\n".join(texts)


def test_the_plan_reads_no_file_beside_the_manifest(tmp_path: Path) -> None:
    # Packagist reads the repository, so a stale or missing file in the
    # directory is no reason to withhold the notification.
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / "identity_from_directory-v2.2.0.tar.gz").write_bytes(b"old")
    manifest = Manifest(
        repository="foundata/roundcube-plugin-identity-from-directory",
        version="2.2.1",
        source_revision="a" * 40,
        artifacts=(
            ManifestEntry("identity_from_directory-v2.2.1.tar.gz", "1" * 64, 10),
        ),
        created="2026-12-03T10:00:00+00:00",
    )
    prepared = publish.plan(
        manifest, directory, index="packagist", repository_url=REPOSITORY_URL
    )
    assert prepared == PLAN
    with pytest.raises(publish.PublishError, match="needs the repository URL"):
        publish.plan(manifest, directory, index="packagist")


def test_the_notification_names_the_repository_and_carries_the_token_in_a_header(
    token_file: Path, packagist: FakePackagist
) -> None:
    stream = io.StringIO()
    with reporting.to(stream):
        assert publish.execute(PLAN, environ=environ(token_file)) == []
    (request,) = packagist.requests
    assert (request.get_method(), request.full_url) == ("POST", API)
    assert isinstance(request.data, bytes)
    assert json.loads(request.data) == {"repository": REPOSITORY_URL}
    assert request.get_header("Content-type") == "application/json"
    # urllib copies only the ordinary headers onto a redirected request.
    assert request.unredirected_hdrs == {"Authorization": f"Bearer {CREDENTIAL}"}
    assert TOKEN not in request.full_url
    assert all(TOKEN not in value for value in request.headers.values())
    assert stream.getvalue() == f"» POST {API} → 202\n"


def test_the_token_file_is_named_by_the_process_environment(
    token_file: Path, packagist: FakePackagist, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(publish.PACKAGIST_TOKEN_PATH, str(token_file))
    publish.execute(PLAN)
    assert packagist.requests[0].unredirected_hdrs["Authorization"].endswith(TOKEN)


@pytest.mark.parametrize(
    "status, expected",
    [
        (401, "did not accept the credential .HTTP 401"),
        (403, "did not accept the credential .HTTP 403"),
        (404, f"knows no package at {REPOSITORY_URL} that this user maintains"),
        (406, "HTTP 406"),
        (500, "HTTP 500"),
    ],
)
def test_a_refusal_explains_itself_and_never_shows_the_token(
    token_file: Path,
    packagist: FakePackagist,
    status: int,
    expected: str,
) -> None:
    # Even an answer that quotes the credential back must not carry it further.
    packagist.status = status
    packagist.body = {
        "status": "error",
        "message": f"Invalid credentials {CREDENTIAL} (token {TOKEN})",
    }
    stream = io.StringIO()
    with (
        reporting.to(stream),
        pytest.raises(publish.PublishError, match=expected) as refused,
    ):
        publish.execute(PLAN, environ=environ(token_file))
    assert "Invalid credentials ******** (token ********)" in str(refused.value)
    assert TOKEN not in exposed(refused.value)
    assert stream.getvalue() == f"» POST {API} → {status}\n"


@pytest.mark.parametrize("status", [200, 403])
def test_a_token_across_the_length_limit_of_the_reason_is_redacted(
    token_file: Path, packagist: FakePackagist, status: int
) -> None:
    # The reason is cut at 300 characters; a cut through the quoted token
    # must not leave its first characters behind.
    padding = "x" * (300 - len("Invalid credentials ") - 6)
    packagist.status = status
    packagist.body = {
        "status": "error",
        "message": f"Invalid credentials {padding}{TOKEN}",
    }
    with pytest.raises(publish.PublishError) as refused:
        publish.execute(PLAN, environ=environ(token_file))
    assert TOKEN[:6] not in exposed(refused.value)


def test_an_answer_from_where_a_redirect_led_confirms_nothing(
    token_file: Path, packagist: FakePackagist
) -> None:
    # urllib follows a 302 to a POST with a GET elsewhere, without the body and
    # without the unredirected credential; that answer is not Packagist's.
    packagist.answered_by = "https://example.invalid/somewhere-else"
    with pytest.raises(publish.PublishError, match="redirected") as refused:
        publish.execute(PLAN, environ=environ(token_file))
    assert packagist.answered_by in str(refused.value)
    assert TOKEN not in exposed(refused.value)


def test_a_lost_answer_says_that_sending_again_is_harmless(
    token_file: Path, packagist: FakePackagist
) -> None:
    packagist.unreachable = True
    stream = io.StringIO()
    with (
        reporting.to(stream),
        pytest.raises(
            publish.PublishError, match="sending it again is harmless"
        ) as lost,
    ):
        publish.execute(PLAN, environ=environ(token_file))
    assert TOKEN not in exposed(lost.value)
    assert stream.getvalue() == f"» POST {API} → failed\n"


@pytest.mark.parametrize(
    "body",
    [
        {"status": "error", "message": f"Missing payload parameter for {TOKEN}"},
        {"jobs": []},
        ["success"],
    ],
)
def test_an_answer_that_confirms_nothing_fails(
    token_file: Path, packagist: FakePackagist, body: object
) -> None:
    packagist.status = 200
    packagist.body = body
    with pytest.raises(publish.PublishError, match="did not confirm") as refused:
        publish.execute(PLAN, environ=environ(token_file))
    assert TOKEN not in exposed(refused.value)


@POSIX_ONLY
@pytest.mark.parametrize("dry_run", [False, True])
def test_a_token_file_others_may_read_is_refused_before_anything_is_sent(
    token_file: Path, packagist: FakePackagist, dry_run: bool
) -> None:
    token_file.chmod(0o644)
    with pytest.raises(publish.PublishError, match="chmod 600") as refused:
        publish.execute(PLAN, dry_run=dry_run, environ=environ(token_file))
    assert TOKEN not in exposed(refused.value)
    assert packagist.requests == []


def test_a_missing_token_file_is_refused(
    tmp_path: Path, packagist: FakePackagist
) -> None:
    with pytest.raises(publish.PublishError, match="cannot open the token file"):
        publish.execute(PLAN, environ=environ(tmp_path / "absent"))
    assert packagist.requests == []


@pytest.mark.parametrize(
    "content",
    [
        TOKEN.encode(),
        f":{TOKEN}".encode(),
        f"{USER}:".encode(),
        f"{USER} {TOKEN}".encode(),
        f"{CREDENTIAL}\n{CREDENTIAL}\n".encode(),
        f"{CREDENTIAL}é".encode(),
        b"",
    ],
)
def test_a_malformed_token_file_is_refused_without_quoting_it(
    tmp_path: Path, packagist: FakePackagist, content: bytes
) -> None:
    path = tmp_path / "packagist.token"
    path.write_bytes(content)
    path.chmod(0o600)
    with pytest.raises(publish.PublishError, match="token file") as refused:
        publish.execute(PLAN, environ=environ(path))
    assert TOKEN not in exposed(refused.value)
    assert packagist.requests == []


def test_without_a_token_file_the_notification_is_refused(
    packagist: FakePackagist,
) -> None:
    with pytest.raises(publish.PublishError, match="PACKAGIST_TOKEN_PATH is unset"):
        publish.execute(PLAN, environ={})
    assert packagist.requests == []


def test_a_dry_run_narrates_the_request_with_the_token_redacted(
    token_file: Path, packagist: FakePackagist
) -> None:
    stream = io.StringIO()
    with reporting.to(stream):
        assert publish.execute(PLAN, dry_run=True, environ=environ(token_file)) == []
    assert stream.getvalue() == (
        f"» Would send POST {API} with Authorization: Bearer {USER}:******** "
        f'and {{"repository": "{REPOSITORY_URL}"}}\n'
    )
    assert packagist.requests == []


def test_a_dry_run_without_a_token_file_still_shows_the_request(
    packagist: FakePackagist,
) -> None:
    stream = io.StringIO()
    with reporting.to(stream):
        assert publish.execute(PLAN, dry_run=True, environ={}) == []
    assert "Authorization: Bearer USERNAME:******** and" in stream.getvalue()
    assert packagist.requests == []


def test_the_packagist_warning_asks_for_the_token_file(tmp_path: Path) -> None:
    found = publish.credential_warning("packagist", {})
    assert found is not None
    message, hints = found
    assert message.startswith("PACKAGIST_TOKEN_PATH is unset")
    assert any("chmod 600" in hint for hint in hints)
    assert publish.credential_warning("packagist", environ(tmp_path / "token")) is None


def test_an_index_without_a_credential_check_warns_about_nothing() -> None:
    assert publish.credential_warning("none", {}) is None
