# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import replace
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from releasing import forge_api, processes, status, verify
from releasing import tag as tagging
from releasing.artifacts import Manifest, ManifestEntry
from releasing.config import ReleaseConfig
from releasing.forges import Forge
from tests.support import FIXTURES

FORGE = Forge(
    "github",
    "foundata/example",
    "https://github.com",
    "https://raw.githubusercontent.com",
    "https://api.github.com",
)
CHANGELOG = """# Changelog

## [Unreleased]

- Nothing worth mentioning right now.


## [1.0.0] - 2026-09-01

- All functionality.


[unreleased]: https://github.com/foundata/example/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/foundata/example/releases/tag/v1.0.0
"""
REVISION = "a" * 40
MANIFEST = Manifest(
    repository="foundata/example",
    version="1.0.0",
    source_revision=REVISION,
    artifacts=(ManifestEntry("example-1.0.0.tar.gz", "b" * 64, 10),),
    created="2026-09-01T00:00:00+00:00",
)


@pytest.fixture
def project(tmp_path: Path) -> ReleaseConfig:
    (tmp_path / "README.md").write_text("# Example\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    return ReleaseConfig(
        root=tmp_path, source=tmp_path / "pyproject.toml", repository="foundata/example"
    )


def arrange(
    monkeypatch: pytest.MonkeyPatch,
    tag_state: tagging.TagState,
    *,
    local_object: str = "t" * 40,
    published: list[verify.IndexFile] | None = None,
    index_error: str | None = None,
    remote_unreachable: str | None = None,
    release_exists: bool = False,
    forge_error: str | None = None,
) -> None:
    monkeypatch.setattr(tagging, "state", lambda *args, **kwargs: tag_state)

    def git(root: object, *arguments: str, **kwargs: object) -> str:
        if arguments and arguments[0] == "ls-remote":
            if remote_unreachable is not None:
                raise processes.ProcessError(remote_unreachable)
            if tag_state.remote_revision is None:
                return ""
            return f"{tag_state.remote_revision}\trefs/tags/{tag_state.tag}\n"
        return local_object + "\n"

    monkeypatch.setattr(processes, "git", git)

    def files(
        index: str, name: str, version: str, *, contact: str | None = None
    ) -> list[verify.IndexFile]:
        if index_error is not None:
            raise verify.VerificationError(index_error)
        return published or []

    monkeypatch.setattr(verify, "index_files", files)

    def exists(forge: Forge, tag: str) -> bool:
        if forge_error is not None:
            raise forge_api.ForgeError(forge_error)
        return release_exists

    monkeypatch.setattr(forge_api, "release_exists", exists)


def tag_state(**overrides: object) -> tagging.TagState:
    values: dict[str, object] = {
        "tag": "v1.0.0",
        "revision": None,
        "annotated": False,
        "message": "",
        "remote_revision": None,
        "release_exists": False,
    }
    values.update(overrides)
    return tagging.TagState(**values)  # type: ignore[arg-type]


def details(report: status.Status) -> dict[str, str]:
    return {step.name: step.detail for step in report.steps}


def states(report: status.Status) -> dict[str, str]:
    return {step.name: step.state for step in report.steps}


@pytest.fixture
def ready_project(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> ReleaseConfig:
    arrange(
        monkeypatch,
        tag_state(
            revision=REVISION,
            annotated=True,
            message="version 1.0.0",
            remote_revision="t" * 40,
        ),
        published=[verify.IndexFile("example-1.0.0.tar.gz", "b" * 64)],
    )
    return project


def forge_responses(
    monkeypatch: pytest.MonkeyPatch, responses: Iterable[bool | forge_api.ForgeError]
) -> list[str]:
    answers = iter(responses)
    events: list[str] = []

    def exists(forge: Forge, tag: str) -> bool:
        assert (forge, tag) == (FORGE, "v1.0.0")
        events.append("query")
        answer = next(answers)
        if isinstance(answer, forge_api.ForgeError):
            raise answer
        return answer

    def sleep(seconds: float) -> None:
        events.append(f"sleep:{seconds:g}")

    monkeypatch.setattr(forge_api, "release_exists", exists)
    monkeypatch.setattr(status, "sleep", sleep)
    return events


@pytest.mark.parametrize("missing", [0, 1, 2, 3])
def test_forge_checks_stop_as_soon_as_the_release_appears(
    ready_project: ReleaseConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: int,
) -> None:
    events = forge_responses(monkeypatch, [False] * missing + [True])

    report = status.collect(
        ready_project.root, ready_project, FORGE, "1.0.0", manifest=MANIFEST
    )

    assert report.complete
    assert details(report)["forge release"] == "github has a release for v1.0.0"
    assert events == ["query"] + ["sleep:5", "query"] * missing
    output = capsys.readouterr()
    assert (output.out, output.err) == ("", "")


def test_forge_release_stays_pending_after_three_retries(
    ready_project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = forge_responses(monkeypatch, [False] * 4)

    report = status.collect(
        ready_project.root, ready_project, FORGE, "1.0.0", manifest=MANIFEST
    )

    assert states(report)["forge release"] == status.PENDING
    assert details(report)["forge release"] == (
        "github release for v1.0.0 is not visible after 4 checks"
    )
    assert not report.complete
    assert report.broken == ()
    assert events == ["query"] + ["sleep:5", "query"] * 3


@pytest.mark.parametrize("missing", [0, 1])
@pytest.mark.parametrize("error", ["HTTP 403", "HTTP 429", "HTTP 500", "timed out"])
def test_forge_errors_stop_retries_and_leave_the_state_unknown(
    ready_project: ReleaseConfig,
    monkeypatch: pytest.MonkeyPatch,
    missing: int,
    error: str,
) -> None:
    events = forge_responses(
        monkeypatch, [False] * missing + [forge_api.ForgeError(error)]
    )

    report = status.collect(
        ready_project.root, ready_project, FORGE, "1.0.0", manifest=MANIFEST
    )

    assert states(report)["forge release"] == status.UNKNOWN
    assert details(report)["forge release"] == error
    assert events == ["query"] + ["sleep:5", "query"] * missing


def test_waiting_can_be_disabled_for_an_otherwise_finished_release(
    ready_project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = forge_responses(monkeypatch, [False])

    report = status.collect(
        ready_project.root,
        ready_project,
        FORGE,
        "1.0.0",
        manifest=MANIFEST,
        wait_for_forge=False,
    )

    assert states(report)["forge release"] == status.PENDING
    assert details(report)["forge release"] == "github has no release for v1.0.0"
    assert events == ["query"]


@pytest.mark.parametrize(
    "unfinished",
    ["changelog", "tag", "tag pushed", "artifact revision", "index"],
)
def test_another_unfinished_step_prevents_waiting_for_the_forge(
    ready_project: ReleaseConfig,
    monkeypatch: pytest.MonkeyPatch,
    unfinished: str,
) -> None:
    manifest = MANIFEST
    if unfinished == "changelog":
        (ready_project.root / "CHANGELOG.md").write_text(
            "# Changelog\n", encoding="utf-8"
        )
    elif unfinished == "tag":
        monkeypatch.setattr(tagging, "state", lambda *args, **kwargs: tag_state())
    elif unfinished == "tag pushed":
        monkeypatch.setattr(processes, "git", lambda *args, **kwargs: "")
    elif unfinished == "artifact revision":
        manifest = replace(MANIFEST, source_revision="c" * 40)
    else:
        monkeypatch.setattr(verify, "index_files", lambda *args, **kwargs: [])
    events = forge_responses(monkeypatch, [False])

    report = status.collect(
        ready_project.root, ready_project, FORGE, "1.0.0", manifest=manifest
    )

    assert states(report)[unfinished] != status.OK
    assert states(report)["forge release"] == status.PENDING
    assert events == ["query"]


def test_an_unknown_index_prevents_waiting_for_the_forge(
    ready_project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = forge_responses(monkeypatch, [False])

    report = status.collect(ready_project.root, ready_project, FORGE, "1.0.0")

    assert states(report)["index"] == status.UNKNOWN
    assert events == ["query"]


def test_a_finished_release_is_complete(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(
        monkeypatch,
        tag_state(
            revision=REVISION,
            annotated=True,
            message="version 1.0.0",
            remote_revision="t" * 40,
        ),
        published=[verify.IndexFile("example-1.0.0.tar.gz", "b" * 64)],
        release_exists=True,
    )
    report = status.collect(project.root, project, FORGE, "1.0.0", manifest=MANIFEST)
    assert states(report) == {
        "changelog": status.OK,
        "tag": status.OK,
        "tag pushed": status.OK,
        "artifact revision": status.OK,
        "index": status.OK,
        "forge release": status.OK,
    }
    assert report.complete
    assert report.broken == ()


def test_a_release_in_progress_is_pending_but_not_broken(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(monkeypatch, tag_state(), index_error="not published")
    report = status.collect(project.root, project, FORGE, "1.0.0", manifest=MANIFEST)
    assert states(report)["tag"] == status.PENDING
    assert states(report)["tag pushed"] == status.PENDING
    assert states(report)["index"] == status.PENDING
    assert states(report)["forge release"] == status.PENDING
    assert not report.complete
    assert report.broken == ()


def test_a_version_the_changelog_does_not_document_is_pending(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(monkeypatch, tag_state(), index_error="not published")
    report = status.collect(project.root, project, FORGE, "2.0.0")
    assert states(report)["changelog"] == status.PENDING
    assert report.broken == ()


def test_a_mismatch_is_reported_as_needing_attention(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(
        monkeypatch,
        tag_state(
            revision="c" * 40,
            annotated=True,
            message="version 1.0.0",
            remote_revision="other",
        ),
        published=[verify.IndexFile("example-1.0.0.tar.gz", "9" * 64)],
        release_exists=True,
    )
    report = status.collect(project.root, project, FORGE, "1.0.0", manifest=MANIFEST)
    names = {step.name for step in report.broken}
    assert names == {"tag pushed", "artifact revision", "index"}
    assert not report.complete
    detail = {step.name: step.detail for step in report.steps}
    assert "built from " + "a" * 12 in detail["artifact revision"]
    assert "published digest differs" in detail["index"]


def test_a_lightweight_tag_needs_attention(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(monkeypatch, tag_state(revision=REVISION), index_error="not published")
    assert states(status.collect(project.root, project, FORGE, "1.0.0"))["tag"] == (
        status.PROBLEM
    )


def test_an_unreachable_service_is_unknown_rather_than_broken(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(
        monkeypatch,
        tag_state(revision=REVISION, annotated=True, message="version 1.0.0"),
        index_error="connection refused",
        forge_error="connection refused",
    )
    report = status.collect(project.root, project, FORGE, "1.0.0", manifest=MANIFEST)
    assert states(report)["index"] == status.UNKNOWN
    assert states(report)["forge release"] == status.UNKNOWN
    assert not report.complete
    assert report.broken == ()


def test_offline_queries_nothing_remote(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("the network must not be touched")

    monkeypatch.setattr(verify, "index_files", refuse)
    monkeypatch.setattr(forge_api, "release_exists", refuse)
    monkeypatch.setattr(status, "sleep", refuse)
    monkeypatch.setattr(tagging, "state", lambda *a, **k: tag_state())
    report = status.collect(project.root, project, FORGE, "1.0.0", offline=True)
    assert states(report)["index"] == status.UNKNOWN
    assert states(report)["forge release"] == status.UNKNOWN


def test_without_a_manifest_the_index_cannot_be_identified(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(monkeypatch, tag_state())
    report = status.collect(project.root, project, FORGE, "1.0.0")
    assert states(report)["index"] == status.UNKNOWN
    assert "--manifest" in {step.name: step.detail for step in report.steps}["index"]


def test_an_unreachable_remote_leaves_the_push_state_unknown(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The report still shows everything it could determine locally.
    arrange(
        monkeypatch,
        tag_state(revision=REVISION, annotated=True, message="version 1.0.0"),
        remote_unreachable="git timed out after 20s",
        index_error="not published",
    )
    report = status.collect(project.root, project, FORGE, "1.0.0")
    assert states(report)["tag"] == status.OK
    assert states(report)["tag pushed"] == status.UNKNOWN
    assert report.broken == ()
    assert not report.complete


def test_the_report_names_the_remote_it_asked(
    project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fork releases to a remote that is not called origin, so "not on the
    # remote" has to say which one was asked.
    arrange(
        monkeypatch,
        tag_state(revision=REVISION, annotated=True, message="version 1.0.0"),
    )
    asked: list[str] = []

    def record(root: Path, *arguments: str, **kwargs: object) -> str:
        asked.append(" ".join(arguments))
        return ""

    monkeypatch.setattr(processes, "git", record)

    report = status.collect(project.root, project, FORGE, "1.0.0", remote="upstream")

    assert "ls-remote --tags upstream refs/tags/v1.0.0" in asked
    assert details(report)["tag pushed"] == "v1.0.0 is not on upstream"


PACKAGE = "foundata/identity_from_directory"
P2_URL = f"https://repo.packagist.org/p2/{PACKAGE}.json"
TAGGED = "2aba9008ce08b4a2b78edbc7268bb44f526ce847"


def composer_project(root: Path, version: str) -> ReleaseConfig:
    (root / "README.md").write_text("# Plugin\n", encoding="utf-8")
    (root / "composer.json").write_text(
        json.dumps({"name": PACKAGE, "version": f"v{version}"}), encoding="utf-8"
    )
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n- Nothing worth mentioning right now.\n\n\n"
        f"## [{version}] - 2024-05-13\n\n- All functionality.\n\n\n"
        f"[unreleased]: https://github.com/foundata/example/compare/v{version}...HEAD\n"
        f"[{version}]: https://github.com/foundata/example/releases/tag/v{version}\n",
        encoding="utf-8",
    )
    return ReleaseConfig(
        root=root,
        source=root / "releasing.toml",
        repository="foundata/example",
        index="packagist",
        ecosystem="composer",
        version_files=("composer.json",),
    )


def packagist_answers(
    monkeypatch: pytest.MonkeyPatch, *answers: int | None
) -> tuple[list[str], list[float]]:
    """Serve the recorded Packagist metadata, or an HTTP error for an int.

    The last answer repeats. The forge always reports the release.
    """
    document = (FIXTURES / "packagist" / "identity_from_directory.json").read_bytes()
    queue = list(answers)
    requests: list[str] = []
    waits: list[float] = []

    def urlopen(request: Any, timeout: float = 0) -> Any:
        requests.append(request.full_url)
        assert request.full_url == P2_URL
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if answer is not None:
            raise urllib.error.HTTPError(
                request.full_url, answer, "reason", Message(), io.BytesIO(b"{}")
            )
        return Recorded(document)

    def composer_name(root: Path, revision: str) -> str:
        assert revision == TAGGED
        return PACKAGE

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(verify, "sleep", waits.append)
    monkeypatch.setattr(verify, "composer_name", composer_name)
    monkeypatch.setattr(forge_api, "release_exists", lambda forge, tag: True)
    return requests, waits


class Recorded(io.BytesIO):
    status = 200

    @override
    def __enter__(self) -> "Recorded":
        return self

    @override
    def __exit__(self, *_: object) -> None:
        self.close()


def tagged(version: str, revision: str = TAGGED) -> tagging.TagState:
    return tag_state(
        tag=f"v{version}",
        revision=revision,
        annotated=True,
        message=f"version {version}",
        remote_revision="t" * 40,
    )


def test_packagist_listing_the_tagged_commit_completes_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tagged("2.2.1"), release_exists=True)
    requests, waits = packagist_answers(monkeypatch, None)

    report = status.collect(tmp_path, config, FORGE, "2.2.1")

    assert states(report)["index"] == status.OK
    assert details(report)["index"] == (
        f"packagist lists {PACKAGE} v2.2.1 at {TAGGED[:12]}"
    )
    assert report.complete
    assert (requests, waits) == ([P2_URL], [])


def test_packagist_listing_another_commit_needs_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tagged("2.2.1"))
    packagist_answers(monkeypatch, None)
    monkeypatch.setattr(verify, "composer_name", lambda root, revision: PACKAGE)
    monkeypatch.setattr(
        tagging, "state", lambda *args, **kwargs: tagged("2.2.1", "c" * 40)
    )

    report = status.collect(tmp_path, config, FORGE, "2.2.1")

    assert states(report)["index"] == status.PROBLEM
    assert details(report)["index"] == (
        f"packagist lists v2.2.1 at {TAGGED[:12]}, tag names cccccccccccc"
    )
    assert [step.name for step in report.broken] == ["index"]


@pytest.mark.parametrize("wait", [True, False])
def test_a_version_packagist_does_not_list_yet_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait: bool
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    requests, waits = packagist_answers(monkeypatch, None)

    report = status.collect(tmp_path, config, FORGE, "2.3.0", wait_for_forge=wait)

    assert states(report)["index"] == status.PENDING
    checks = " after 4 checks" if wait else ""
    assert details(report)["index"] == (
        f"packagist does not list {PACKAGE} 2.3.0{checks}"
    )
    assert len(requests) == (4 if wait else 1)
    assert waits == ([5.0] * 3 if wait else [])
    assert report.broken == ()


def test_packagist_is_not_waited_for_in_the_middle_of_a_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    requests, waits = packagist_answers(monkeypatch, None)
    monkeypatch.setattr(processes, "git", lambda *args, **kwargs: "")

    report = status.collect(tmp_path, config, FORGE, "2.3.0")

    assert states(report)["tag pushed"] == status.PENDING
    assert states(report)["index"] == status.PENDING
    assert (len(requests), waits) == (1, [])


@pytest.mark.parametrize(
    "answer, state, detail",
    [
        (404, status.PENDING, f"packagist knows no package {PACKAGE}"),
        (500, status.UNKNOWN, f"{P2_URL}: HTTP 500 reason"),
    ],
)
def test_packagist_failures_are_reported_without_waiting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: int,
    state: str,
    detail: str,
) -> None:
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tagged("2.2.1"))
    requests, waits = packagist_answers(monkeypatch, answer)

    report = status.collect(tmp_path, config, FORGE, "2.2.1")

    assert states(report)["index"] == state
    assert details(report)["index"] == detail
    assert (len(requests), waits) == (1, [])


def test_without_a_tag_there_is_nothing_to_compare_packagist_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tag_state(tag="v2.2.1"))
    requests, _ = packagist_answers(monkeypatch, None)

    report = status.collect(tmp_path, config, FORGE, "2.2.1")

    assert states(report)["index"] == status.PENDING
    assert details(report)["index"] == "no tag to compare packagist with"
    assert requests == []


def test_a_tag_without_a_package_name_needs_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tagged("2.2.1"))
    requests, _ = packagist_answers(monkeypatch, None)

    def unreadable(root: Path, revision: str) -> str:
        raise verify.VerificationError("composer.json at 2aba9008ce08 is not valid")

    monkeypatch.setattr(verify, "composer_name", unreadable)

    report = status.collect(tmp_path, config, FORGE, "2.2.1")

    assert states(report)["index"] == status.PROBLEM
    assert requests == []


def test_packagist_ignores_the_manifest_for_the_index_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Packagist read the repository; the manifest's revision has its own row.
    config = composer_project(tmp_path, "2.2.1")
    arrange(monkeypatch, tagged("2.2.1"))
    packagist_answers(monkeypatch, None)
    manifest = replace(
        MANIFEST,
        version="2.2.1",
        source_revision=TAGGED,
        artifacts=(
            ManifestEntry("identity_from_directory-v2.2.1.tar.gz", "b" * 64, 1),
        ),
    )

    # The forge release serves the archive, so it is compared with the manifest.
    monkeypatch.setattr(
        verify,
        "forge_assets",
        lambda forge, tag: [
            verify.IndexFile("identity_from_directory-v2.2.1.tar.gz", "b" * 64)
        ],
    )

    report = status.collect(tmp_path, config, FORGE, "2.2.1", manifest=manifest)

    assert states(report)["artifact revision"] == status.OK
    assert states(report)["index"] == status.OK
    assert states(report)["forge release"] == status.OK


ARCHIVE = "identity_from_directory-v2.3.0.tar.gz"
COMPOSER_MANIFEST = replace(
    MANIFEST,
    version="2.3.0",
    source_revision=TAGGED,
    artifacts=(
        ManifestEntry(ARCHIVE, "4" * 64, 88083),
        ManifestEntry(f"{ARCHIVE}.sha256", "5" * 64, 104),
    ),
)
VALIDATED = [
    verify.IndexFile("artifacts.json", "6" * 64),
    verify.IndexFile(ARCHIVE, "4" * 64),
    verify.IndexFile(f"{ARCHIVE}.sha256", "5" * 64),
]


def forge_assets(
    monkeypatch: pytest.MonkeyPatch, *answers: list[verify.IndexFile] | str | None
) -> list[str]:
    """Answer the forge's asset question in turn; a string is a forge error.

    The last answer repeats. Packagist lists the version at the tag.
    """
    queue = list(answers)
    asked: list[str] = []

    def assets(forge: Forge, tag: str) -> list[verify.IndexFile] | None:
        asked.append(tag)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, str):
            raise forge_api.ForgeError(answer)
        return answer

    def exists(forge: Forge, tag: str) -> bool:
        raise AssertionError("a Composer release with a manifest compares assets")

    monkeypatch.setattr(verify, "forge_assets", assets)
    monkeypatch.setattr(status, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        verify,
        "packagist_reference",
        lambda name, version, **kwargs: verify.IndexReference(
            name, f"v{version}", TAGGED
        ),
    )
    monkeypatch.setattr(verify, "composer_name", lambda root, revision: PACKAGE)
    monkeypatch.setattr(forge_api, "release_exists", exists)
    return asked


def test_a_composer_release_carrying_the_validated_files_is_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    asked = forge_assets(monkeypatch, VALIDATED)

    report = status.collect(
        tmp_path, config, FORGE, "2.3.0", manifest=COMPOSER_MANIFEST
    )

    assert details(report)["forge release"] == (
        "github has a release for v2.3.0 with the validated files"
    )
    assert report.complete
    assert asked == ["v2.3.0"]


def test_a_composer_release_with_other_files_needs_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    forge_assets(monkeypatch, [verify.IndexFile(ARCHIVE, "9" * 64)])

    report = status.collect(
        tmp_path, config, FORGE, "2.3.0", manifest=COMPOSER_MANIFEST
    )

    assert states(report)["forge release"] == status.PROBLEM
    assert details(report)["forge release"] == (
        f"{ARCHIVE}: attached digest differs from the validated file; "
        f"{ARCHIVE}.sha256: not attached"
    )
    assert [step.name for step in report.broken] == ["forge release"]


def test_a_composer_release_that_appears_late_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    asked = forge_assets(monkeypatch, None, None, VALIDATED)

    report = status.collect(
        tmp_path, config, FORGE, "2.3.0", manifest=COMPOSER_MANIFEST
    )

    assert states(report)["forge release"] == status.OK
    assert len(asked) == 3


@pytest.mark.parametrize(
    "answer, state, detail",
    [
        (None, status.PENDING, "github has no release for v2.3.0"),
        ("HTTP 500", status.UNKNOWN, "HTTP 500"),
    ],
)
def test_a_composer_release_that_is_missing_or_unreachable_is_not_broken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: str | None,
    state: str,
    detail: str,
) -> None:
    config = composer_project(tmp_path, "2.3.0")
    arrange(monkeypatch, tagged("2.3.0"))
    forge_assets(monkeypatch, answer)

    report = status.collect(
        tmp_path,
        config,
        FORGE,
        "2.3.0",
        manifest=COMPOSER_MANIFEST,
        wait_for_forge=False,
    )

    assert (states(report)["forge release"], details(report)["forge release"]) == (
        state,
        detail,
    )
    assert report.broken == ()


def test_the_index_is_asked_with_the_declared_contact(
    ready_project: ReleaseConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str | None] = []

    def files(
        index: str, name: str, version: str, *, contact: str | None = None
    ) -> list[verify.IndexFile]:
        asked.append(contact)
        return [verify.IndexFile("example-1.0.0.tar.gz", "b" * 64)]

    monkeypatch.setattr(verify, "index_files", files)
    declared = replace(ready_project, contact="releases@example.com")

    report = status.collect(
        declared.root, declared, FORGE, "1.0.0", manifest=MANIFEST, wait_for_forge=False
    )

    assert states(report)["index"] == status.OK
    assert asked == ["releases@example.com"]
