# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import urllib.error
import urllib.request
from dataclasses import replace
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

import releasing
from releasing import forge_api, processes, verify
from releasing.artifacts import Manifest, ManifestEntry
from releasing.forges import Forge

FORGE = Forge(
    "github",
    "foundata/example",
    "https://github.com",
    "https://raw.githubusercontent.com",
    "https://api.github.com",
)
MANIFEST = Manifest(
    repository="foundata/example",
    version="1.0.0",
    source_revision="a" * 40,
    artifacts=(
        ManifestEntry("example-1.0.0.tar.gz", "1" * 64, 10),
        ManifestEntry("example-1.0.0-py3-none-any.whl", "2" * 64, 20),
    ),
    created="2026-09-20T10:00:00+00:00",
)


class Response(io.BytesIO):
    status = 200

    @override
    def __enter__(self) -> "Response":
        return self

    @override
    def __exit__(self, *_: object) -> None:
        self.close()


def answer(
    monkeypatch: pytest.MonkeyPatch, payload: object, *, status: int | None = None
) -> list[str]:
    seen: list[str] = []

    def fake(request: Any, timeout: float = 0) -> Response:
        seen.append(request.full_url)
        if status is not None:
            # A real body: on 3.14 an HTTPError without one opens a temporary
            # file that warns when collected.
            raise urllib.error.HTTPError(
                request.full_url, status, "reason", Message(), io.BytesIO(b"{}")
            )
        return Response(json.dumps(payload).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return seen


def test_pypi_files_are_read_from_the_published_digests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = answer(
        monkeypatch,
        {
            "urls": [
                {"filename": "example-1.0.0.tar.gz", "digests": {"sha256": "1" * 64}},
                {
                    "filename": "example-1.0.0-py3-none-any.whl",
                    "digests": {"sha256": "2" * 64},
                },
            ]
        },
    )
    files = verify.index_files("pypi", "example", "1.0.0")
    assert seen == ["https://pypi.org/pypi/example/1.0.0/json"]
    assert verify.compare_with_manifest(MANIFEST, files) == []


def test_galaxy_files_are_read_from_the_artifact_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = answer(
        monkeypatch,
        {"artifact": {"filename": "foundata-linux-1.4.0.tar.gz", "sha256": "3" * 64}},
    )
    files = verify.index_files("galaxy", "foundata.linux", "1.4.0")
    assert "collections/index/foundata/linux/versions/1.4.0/" in seen[0]
    assert files[0].filename == "foundata-linux-1.4.0.tar.gz"


def test_compare_reports_missing_altered_and_unexpected_files() -> None:
    problems = verify.compare_with_manifest(
        MANIFEST,
        [
            verify.IndexFile("example-1.0.0.tar.gz", "9" * 64),
            verify.IndexFile("example-1.0.0-py3.11.whl", "8" * 64),
        ],
    )
    assert (
        "example-1.0.0.tar.gz: published digest differs from the validated file"
        in problems
    )
    assert "example-1.0.0-py3-none-any.whl: not published" in problems
    assert "example-1.0.0-py3.11.whl: published but not in the manifest" in problems


@pytest.mark.parametrize(
    "index, filename, version, expected",
    [
        ("pypi", "example_pkg-1.0.0.tar.gz", "1.0.0", "example-pkg"),
        ("pypi", "example-pkg-1.0.0-rc.1.tar.gz", "1.0.0-rc.1", "example-pkg"),
        ("pypi", "example_pkg-1.0.0-1-py3-none-any.whl", "1.0.0", "example-pkg"),
        (
            "galaxy",
            "foundata-example_pkg-1.0.0.tar.gz",
            "1.0.0",
            "foundata.example_pkg",
        ),
    ],
)
def test_distribution_selection_preserves_manifest_metadata(
    index: str, filename: str, version: str, expected: str
) -> None:
    manifest = replace(
        MANIFEST,
        version=version,
        artifacts=(ManifestEntry(filename, "1" * 64, 10),),
    )
    name, selected = verify.select_distribution(manifest, index=index, version=version)
    assert name == expected
    assert selected == manifest


def test_distribution_selection_supports_a_minimal_compatible_manifest() -> None:
    manifest = replace(
        MANIFEST, repository="", version="", source_revision=None, created=""
    )
    name, selected = verify.select_distribution(manifest, index="pypi", version="1.0.0")
    assert name == "example"
    assert selected == manifest
    with pytest.raises(verify.VerificationError, match="pass --version"):
        verify.select_distribution(manifest, index="pypi", version="")


def test_unpublished_version_and_unknown_index(monkeypatch: pytest.MonkeyPatch) -> None:
    answer(monkeypatch, None, status=404)
    with pytest.raises(verify.VerificationError, match="not published"):
        verify.index_files("pypi", "example", "9.9.9")
    with pytest.raises(verify.VerificationError, match="publishes nothing"):
        verify.index_files("none", "example", "1.0.0")


def test_latest_release_tag_and_missing_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = answer(monkeypatch, {"tag_name": "v1.0.0"})
    assert verify.latest_tag(FORGE) == "v1.0.0"
    assert seen == ["https://api.github.com/repos/foundata/example/releases/latest"]
    answer(monkeypatch, None, status=404)
    assert verify.latest_tag(FORGE) is None
    assert forge_api.release_exists(FORGE, "v1.0.0") is False
    answer(monkeypatch, {"tag_name": "v1.0.0"})
    assert forge_api.release_exists(FORGE, "v1.0.0") is True
    answer(monkeypatch, None, status=500)
    with pytest.raises(forge_api.ForgeError, match="HTTP 500"):
        verify.latest_tag(FORGE)


def test_isolated_install_refreshes_the_index_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verification runs moments after an upload, when a cached index listing
    # still predates the version and uv reports it as nonexistent.
    seen: list[list[str]] = []

    def fake(argv: list[str], **_: object) -> str:
        seen.append(argv)
        return "1.0.1\n"

    monkeypatch.setattr(processes, "executable", lambda name: Path("/usr/bin") / name)
    monkeypatch.setattr(processes, "run", fake)
    assert verify.installed_version("example", "1.0.1") == "1.0.1"
    assert seen[0][seen[0].index("--refresh-package") + 1] == "example"
    assert "example==1.0.1" in seen[0]
    assert seen[0][-2:] == ["-c", seen[0][-1]]

    seen.clear()
    assert verify.installed_version("example", "1.0.1", command="example") == "1.0.1"
    assert "--refresh-package" in seen[0]
    assert seen[0][-2:] == ["example", "--version"]


def test_both_http_callers_ask_for_a_revalidated_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A release changes these answers and asks for them seconds later. An
    # anonymous request may otherwise be served the state from before the
    # change: a freshly created release reported as still missing.
    captured: list[Any] = []

    def fake(request: Any, timeout: float = 0) -> Response:
        captured.append(request)
        payload = {
            "tag_name": "v1.0.0",
            "urls": [{"filename": "example-1.0.0.tar.gz", "digests": {"sha256": "a"}}],
        }
        return Response(json.dumps(payload).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)

    assert verify.latest_tag(FORGE) == "v1.0.0"
    assert verify.pypi_files("example", "1.0.0")

    assert len(captured) == 2
    for request in captured:
        assert request.get_header("Cache-control") == "no-cache"


ARCHIVE = "identity_from_directory-v2.3.0.tar.gz"
COMPOSER = Manifest(
    repository="foundata/example",
    version="2.3.0",
    source_revision="a" * 40,
    artifacts=(
        ManifestEntry(ARCHIVE, "4" * 64, 88083),
        ManifestEntry(f"{ARCHIVE}.sha256", "5" * 64, 104),
    ),
    created="2026-12-03T10:00:00+00:00",
)


def asset(name: str, digest: str | None) -> dict[str, object]:
    """One entry of a release's assets, shaped as GitHub's REST API documents it."""
    return {
        "url": f"https://api.github.com/repos/foundata/example/releases/assets/{name}",
        "browser_download_url": (
            f"https://github.com/foundata/example/releases/download/v2.3.0/{name}"
        ),
        "id": 1,
        "name": name,
        "label": "",
        "state": "uploaded",
        "content_type": "application/octet-stream",
        "size": 1024,
        "digest": digest,
        "download_count": 0,
    }


def release(*assets: dict[str, object]) -> dict[str, object]:
    return {
        "tag_name": "v2.3.0",
        "draft": False,
        "prerelease": False,
        "assets": list(assets),
    }


def test_forge_assets_are_read_with_their_digests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = answer(
        monkeypatch,
        release(
            asset("artifacts.json", "sha256:" + "6" * 64),
            asset(ARCHIVE, "sha256:" + "4" * 64),
            asset(f"{ARCHIVE}.sha256", "sha256:" + "5" * 64),
        ),
    )
    attached = verify.forge_assets(FORGE, "v2.3.0")
    assert seen == [
        "https://api.github.com/repos/foundata/example/releases/tags/v2.3.0"
    ]
    assert attached == [
        verify.IndexFile("artifacts.json", "6" * 64),
        verify.IndexFile(ARCHIVE, "4" * 64),
        verify.IndexFile(f"{ARCHIVE}.sha256", "5" * 64),
    ]
    assert verify.compare_forge_assets(COMPOSER, attached or []) == []


def test_a_forge_asset_without_a_digest_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer(monkeypatch, release(asset(ARCHIVE, None), asset("x", "md5:" + "0" * 32)))
    assert verify.forge_assets(FORGE, "v2.3.0") == [
        verify.IndexFile(ARCHIVE, ""),
        verify.IndexFile("x", ""),
    ]


def test_a_missing_release_has_no_assets_and_a_broken_one_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer(monkeypatch, None, status=404)
    assert verify.forge_assets(FORGE, "v2.3.0") is None
    with pytest.raises(verify.VerificationError, match="github has no release"):
        verify.check_forge_assets(FORGE, "v2.3.0", COMPOSER)
    # forge_api reads the release document, so a broken one is the forge's.
    answer(monkeypatch, {"tag_name": "v2.3.0"})
    with pytest.raises(forge_api.ForgeError, match="lists no assets"):
        verify.forge_assets(FORGE, "v2.3.0")
    answer(monkeypatch, release({"digest": None}))
    with pytest.raises(forge_api.ForgeError, match="an asset has no name"):
        verify.forge_assets(FORGE, "v2.3.0")


def test_compare_forge_assets_reports_every_difference() -> None:
    problems = verify.compare_forge_assets(
        COMPOSER,
        [
            verify.IndexFile("artifacts.json", "6" * 64),
            verify.IndexFile(ARCHIVE, ""),
            verify.IndexFile("notes.txt", "7" * 64),
        ],
    )
    assert problems == [
        f"{ARCHIVE}: the forge reports no SHA-256",
        f"{ARCHIVE}.sha256: not attached",
        "notes.txt: attached but not in the manifest",
    ]
    assert verify.compare_forge_assets(
        COMPOSER,
        [
            verify.IndexFile(ARCHIVE, "9" * 64),
            verify.IndexFile(f"{ARCHIVE}.sha256", "5" * 64),
        ],
    ) == [f"{ARCHIVE}: attached digest differs from the validated file"]


def test_check_forge_assets_names_what_differs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer(monkeypatch, release(asset(ARCHIVE, "sha256:" + "9" * 64)))
    with pytest.raises(verify.VerificationError) as caught:
        verify.check_forge_assets(FORGE, "v2.3.0", COMPOSER)
    assert str(caught.value) == (
        "the github release v2.3.0 carries other files than were validated:\n"
        f"  {ARCHIVE}: attached digest differs from the validated file\n"
        f"  {ARCHIVE}.sha256: not attached"
    )
    answer(
        monkeypatch,
        release(
            asset(ARCHIVE, "sha256:" + "4" * 64),
            asset(f"{ARCHIVE}.sha256", "sha256:" + "5" * 64),
        ),
    )
    verify.check_forge_assets(FORGE, "v2.3.0", COMPOSER)


def test_every_index_question_carries_the_contact_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[Any] = []

    def fake(request: Any, timeout: float = 0) -> Response:
        captured.append(request)
        if "galaxy" in request.full_url:
            payload: object = {
                "artifact": {"filename": "foundata-example-1.0.0.tar.gz", "sha256": "a"}
            }
        elif "packagist" in request.full_url:
            payload = {
                "packages": {
                    "foundata/example": [
                        {"version": "v1.0.0", "source": {"reference": "a" * 40}}
                    ]
                }
            }
        else:
            payload = {
                "urls": [
                    {"filename": "example-1.0.0.tar.gz", "digests": {"sha256": "a"}}
                ]
            }
        return Response(json.dumps(payload).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    contact = "releases@example.com"

    verify.index_files("pypi", "example", "1.0.0", contact=contact)
    verify.index_files("galaxy", "foundata.example", "1.0.0", contact=contact)
    verify.packagist_reference("foundata/example", "1.0.0", contact=contact)
    verify.pypi_files("example", "1.0.0")

    product = f"foundata-releasing/{releasing.__version__}"
    assert [request.get_header("User-agent") for request in captured] == [
        f"{product} (mailto={contact})",
        f"{product} (mailto={contact})",
        f"{product} (mailto={contact})",
        product,
    ]
