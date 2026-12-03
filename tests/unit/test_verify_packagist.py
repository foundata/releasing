# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from releasing import processes, reporting, verify
from tests.support import FIXTURES

# Recorded on 2026-12-03 from the URL below (Last-Modified: Sun, 14 Jun 2026
# 04:02:27 GMT) and trimmed to four versions and the keys these tests read. It
# stays minified: only the first entry names the package, and every later one
# states what changed. 2.0.0 is listed without the "v" its tag carries.
RECORDED = FIXTURES / "packagist" / "identity_from_directory.json"
NAME = "foundata/identity_from_directory"
URL = f"https://repo.packagist.org/p2/{NAME}.json"
V2_2_1 = "2aba9008ce08b4a2b78edbc7268bb44f526ce847"
V2_0_0 = "0c66eb22b666dd88be0af734359a7acf48065216"
ROOT = Path("/nonexistent/checkout")


class Response(io.BytesIO):
    status = 200

    @override
    def __enter__(self) -> "Response":
        return self

    @override
    def __exit__(self, *_: object) -> None:
        self.close()


def recorded() -> Any:
    return json.loads(RECORDED.read_text(encoding="utf-8"))


def serve(
    monkeypatch: pytest.MonkeyPatch, *answers: object | int
) -> tuple[list[Any], list[float]]:
    """Answer each request with the next document, or an HTTP error for an int.

    The last answer repeats. Returns the requests made and the waits between.
    """
    requests: list[Any] = []
    waits: list[float] = []
    queue = list(answers)

    def fake(request: Any, timeout: float = 0) -> Response:
        requests.append(request)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(
                request.full_url, answer, "reason", Message(), io.BytesIO(b"{}")
            )
        return Response(json.dumps(answer).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr(verify, "sleep", waits.append)
    return requests, waits


def composer_json(monkeypatch: pytest.MonkeyPatch, text: str) -> list[tuple[str, ...]]:
    asked: list[tuple[str, ...]] = []

    def git(root: Path, *arguments: str, **kwargs: object) -> str:
        asked.append(arguments)
        return text

    monkeypatch.setattr(processes, "git", git)
    return asked


@pytest.mark.parametrize(
    "version, spelled, reference",
    [
        ("2.2.1", "v2.2.1", V2_2_1),
        ("2.0.0", "2.0.0", V2_0_0),
        ("2.2.0", "v2.2.0", "fb2a62713051a11977fcc3779583ba8a4f7488bf"),
    ],
)
def test_a_version_is_found_with_or_without_its_v(
    monkeypatch: pytest.MonkeyPatch, version: str, spelled: str, reference: str
) -> None:
    requests, waits = serve(monkeypatch, recorded())
    listed = verify.packagist_reference(NAME, version)
    assert listed == verify.IndexReference(NAME, spelled, reference)
    assert [request.full_url for request in requests] == [URL]
    assert requests[0].get_header("Cache-control") == "no-cache"
    assert waits == []


def test_minified_entries_inherit_what_the_one_before_states() -> None:
    expanded = verify.expand_minified(recorded()["packages"][NAME])
    assert [entry["version"] for entry in expanded] == [
        "v2.2.1",
        "v2.2.0",
        "2.0.0",
        "v1.0.0",
    ]
    assert {entry["name"] for entry in expanded} == {NAME}
    assert {entry["type"] for entry in expanded} == {"roundcube-plugin"}


def test_an_unset_marker_removes_a_key_from_later_entries() -> None:
    # Composer's MetadataMinifier writes "__unset" for a key a version dropped.
    expanded = verify.expand_minified(
        [
            {"version": "v2.0.0", "homepage": "https://a.example", "type": "x"},
            {"version": "v1.0.0", "homepage": "__unset"},
            {"version": "v0.9.0", "type": "y"},
        ]
    )
    assert expanded == [
        {"version": "v2.0.0", "homepage": "https://a.example", "type": "x"},
        {"version": "v1.0.0", "type": "x"},
        {"version": "v0.9.0", "type": "y"},
    ]


def test_an_unminified_list_is_read_as_it_stands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Expanding a list that is not minified would lend v1.0.0 the source of
    # v2.0.0, and so a reference Packagist never recorded for it.
    serve(
        monkeypatch,
        {
            "packages": {
                NAME: [
                    {"version": "v2.0.0", "source": {"reference": "b" * 40}},
                    {"version": "v1.0.0"},
                ]
            }
        },
    )
    with pytest.raises(verify.VerificationError, match="records no source reference"):
        verify.packagist_reference(NAME, "1.0.0")


def test_a_version_packagist_has_not_listed_yet_is_asked_for_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = recorded()
    newer = {
        "version": "v2.3.0",
        "version_normalized": "2.3.0.0",
        "source": {"reference": "c" * 40},
    }
    listed = {**document, "packages": {NAME: [newer, *document["packages"][NAME]]}}
    requests, waits = serve(monkeypatch, document, document, listed)
    stream = io.StringIO()
    with reporting.to(stream):
        found = verify.packagist_reference(NAME, "2.3.0", retries=6, delay=10.0)
    assert found.reference == "c" * 40
    assert len(requests) == 3
    assert waits == [10.0, 10.0]
    assert (
        f"» Re-checking packagist for {NAME} 2.3.0 in 10s (2/6): not listed yet\n"
        in stream.getvalue()
    )


def test_a_version_never_listed_fails_after_the_last_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, waits = serve(monkeypatch, recorded())
    with pytest.raises(verify.UnlistedError, match="after 3 checks") as missing:
        verify.packagist_reference(NAME, "9.9.9", retries=2, delay=1.0)
    assert f"packagist does not list {NAME} 9.9.9" in str(missing.value)
    assert len(requests) == 3
    assert waits == [1.0, 1.0]


def test_an_unknown_package_is_unlisted_and_says_how_to_submit_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, waits = serve(monkeypatch, 404)
    with pytest.raises(verify.UnknownPackageError, match="packages/submit"):
        verify.packagist_reference(NAME, "2.2.1", retries=6)
    assert (len(requests), waits) == (1, [])


@pytest.mark.parametrize(
    "answer",
    [
        500,
        403,
        {"packages": {}},
        ["no", "object"],
        {"packages": {NAME: [{"version": "v2.2.1"}, "v2.2.1"]}},
        {"packages": {NAME: [{"version": "v2.2.1", "source": "2aba"}]}},
    ],
)
def test_other_failures_stop_without_waiting(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    requests, waits = serve(monkeypatch, answer)
    with pytest.raises(verify.VerificationError) as failed:
        verify.packagist_reference(NAME, "2.2.1", retries=6)
    assert type(failed.value) is verify.VerificationError
    assert len(requests) == 1
    assert waits == []


def test_a_version_that_is_no_text_matches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, {"packages": {NAME: [{"version": ["v2.2.1"]}]}})
    with pytest.raises(verify.UnlistedError, match="does not list"):
        verify.packagist_reference(NAME, "2.2.1")


@pytest.mark.parametrize("name", ["foundata", "Foundata/Plugin", "foundata/../x", ""])
def test_a_name_that_is_no_package_name_is_never_requested(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    requests, _ = serve(monkeypatch, recorded())
    with pytest.raises(verify.VerificationError, match="not a Composer package name"):
        verify.packagist_reference(name, "2.2.1")
    assert requests == []


def test_the_package_name_comes_from_composer_json_at_the_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = composer_json(monkeypatch, json.dumps({"name": NAME, "version": "v2.2.1"}))
    assert verify.composer_name(ROOT, V2_2_1) == NAME
    assert asked == [("show", f"{V2_2_1}:composer.json")]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("{", "not valid JSON"),
        ("[]", "states no package name"),
        ('{"version": "v2.2.1"}', "states no package name"),
        ('{"name": "Foundata/Identity"}', "states no package name"),
        ('{"name": "foundata/../../x"}', "states no package name"),
    ],
)
def test_a_composer_json_without_a_valid_name_fails(
    monkeypatch: pytest.MonkeyPatch, text: str, expected: str
) -> None:
    composer_json(monkeypatch, text)
    with pytest.raises(verify.VerificationError, match=expected):
        verify.composer_name(ROOT, V2_2_1)


def test_a_revision_without_composer_json_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def git(root: Path, *arguments: str, **kwargs: object) -> str:
        raise processes.ProcessError("fatal: path 'composer.json' does not exist")

    monkeypatch.setattr(processes, "git", git)
    with pytest.raises(verify.VerificationError, match=r"cannot read composer\.json"):
        verify.composer_name(ROOT, V2_2_1)


def test_packagist_must_list_the_commit_the_tag_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    composer_json(monkeypatch, json.dumps({"name": NAME}))
    serve(monkeypatch, recorded())
    stream = io.StringIO()
    with reporting.to(stream):
        listed = verify.check_packagist(ROOT, V2_2_1, "2.2.1")
    assert listed.version == "v2.2.1"
    assert stream.getvalue() == (
        f"» GET {URL} → 200\n"
        f"» Verified packagist lists {NAME} v2.2.1 at {V2_2_1[:12]}\n"
    )
    with pytest.raises(
        verify.VerificationError,
        match=f"lists {NAME} v2.2.1 at {V2_2_1[:12]}, but the tag names cccccccccccc",
    ):
        verify.check_packagist(ROOT, "c" * 40, "2.2.1")
