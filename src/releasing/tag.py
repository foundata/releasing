# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Release tags: create one under guard, or delete one while that is still legal.

A release tag is annotated, carries the project's message convention and points
at the revision whose artifacts were built. Deleting a tag is legal only while
no forge release exists for it, which is exactly what the documented "delete
the tag and start over" escape depends on; once a release exists the version is
spent and the fix needs a new one.
"""

import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from releasing import (
    _source_export,
    artifacts,
    changelog,
    forge_api,
    processes,
    reporting,
    version,
)
from releasing.artifacts import Manifest
from releasing.config import ReleaseConfig
from releasing.forges import Forge, forge_for


class TagError(RuntimeError):
    """A tag cannot be created or deleted safely."""


@dataclass(frozen=True)
class TagState:
    """What the local repository and the forge say about one tag."""

    tag: str
    revision: str | None
    annotated: bool
    message: str
    remote_revision: str | None
    release_exists: bool


def state(
    root: Path,
    forge: Forge,
    tag: str,
    *,
    offline: bool = False,
    remote: str | None = processes.DEFAULT_REMOTE,
) -> TagState:
    """Collect the local and remote facts about ``tag``.

    ``remote`` names the remote to ask for the tag; ``None`` asks none and
    reports the remote revision as absent. A caller that must not act on an
    unverified remote names one, so an unreachable remote is an error rather
    than a silent "not there".
    """
    listed = processes.git(root, "tag", "--list", tag).strip()
    revision = annotated_message = None
    annotated = False
    if listed:
        kind = processes.git(root, "cat-file", "-t", tag).strip()
        annotated = kind == "tag"
        revision = processes.git(root, "rev-parse", f"{tag}^{{commit}}").strip()
        annotated_message = (
            processes.git(
                root, "tag", "--list", "--format=%(contents:subject)", tag
            ).strip()
            if annotated
            else ""
        )
    listing = (
        processes.git(
            root, "ls-remote", "--tags", remote, f"refs/tags/{tag}", remote=True
        )
        if remote
        else ""
    )
    remote_revision = listing.split("\t")[0].strip() if listing.strip() else None
    return TagState(
        tag=tag,
        revision=revision,
        annotated=annotated,
        message=annotated_message or "",
        remote_revision=remote_revision,
        release_exists=(False if offline else forge_api.release_exists(forge, tag)),
    )


def create(
    root: Path,
    config: ReleaseConfig,
    forge: Forge,
    version_string: str,
    *,
    revision: str = "HEAD",
    manifest: Manifest | None = None,
    offline: bool = False,
    remote: str | None = processes.DEFAULT_REMOTE,
    dry_run: bool = False,
) -> str:
    """Create the annotated release tag for ``version_string`` under guard.

    The working tree must be clean. The selected revision's declaration,
    version sites, lockfile, pins and changelog must agree with the version,
    and the tag must exist neither locally nor on the remote. With a
    ``manifest``, the revision must also be the one its artifacts were built
    from.
    """
    tag = config.tag(version_string)
    status = processes.git(root, "status", "--porcelain", "--untracked-files=all")
    if status.strip():
        raise TagError(
            "the working tree is not clean; a tag must name a committed state:\n"
            + status.rstrip()
        )
    target = processes.git(
        root, "rev-parse", "--verify", f"{revision}^{{commit}}"
    ).strip()
    if config.ecosystem == "dokuwiki":
        if manifest is None:
            raise TagError("a DokuWiki release requires the ZIP build manifest")
        artifacts.check_dokuwiki_manifest(manifest, config.repository, version_string)
    if manifest is not None:
        check_built_revision(manifest, target, version_string)
        reporting.phase(f"Found artifacts built from {target[:12]} in the manifest")
    reporting.phase("Verified the working tree is clean")
    found = check_revision(root, target, version_string)
    current = state(root, forge, tag, offline=offline, remote=remote)
    if current.revision is not None:
        raise TagError(f"tag {tag} already exists locally at {current.revision[:12]}")
    if current.remote_revision is not None:
        raise TagError(f"tag {tag} already exists on {remote}")
    _change(
        root,
        ["tag", "-a", tag, target, "-m", config.tag_message_for(found)],
        dry_run=dry_run,
    )
    return tag


def check_built_revision(manifest: Manifest, revision: str, expected: str) -> str:
    """Return the revision a manifest was built from, or raise TagError.

    A commit made between the build and the tag leaves the working tree clean
    and every version site correct, so nothing else in ``create`` can tell that
    the tag would name a revision no artifact came from.
    """
    if manifest.version and manifest.version != expected:
        raise TagError(
            f"the manifest records version {manifest.version}, not {expected}"
        )
    if manifest.source_revision is None:
        raise TagError(
            "the manifest records no source revision, so it cannot say which "
            "revision was built"
        )
    if manifest.source_revision != revision:
        raise TagError(
            f"the artifacts were built from {manifest.source_revision[:12]}, but "
            f"the revision to tag is {revision[:12]}; tag the revision that was "
            "built, or build the one you mean to tag"
        )
    return manifest.source_revision


def check_revision(root: Path, revision: str, expected: str) -> str:
    """Return the version a committed revision states, or raise TagError.

    Reads the revision's declaration from the commit, exports the revision
    and checks its version sites, lockfile, pins and changelog there, so the
    answer describes what was committed rather than what the working tree
    happens to hold.
    """
    with tempfile.TemporaryDirectory(prefix="releasing-tag-") as value:
        exported = Path(value)
        _source_export.export(root, revision, exported)
        reporting.phase(
            "Checking version sites, lockfile, pins and changelog in the export"
        )
        config = _source_export.committed_config(root, revision, exported)
        found = version.check(exported, config, expect=expected)
        path = exported / config.changelog_path
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise TagError(f"cannot read {path.relative_to(exported)}: {exc}") from exc
        if config.changelog_format == "antsibull":
            if not changelog.antsibull_has_release(text, found):
                raise TagError(f"{config.changelog_path} has no release {found}")
        else:
            problems = changelog.check(
                text,
                forge=forge_for(config),
                tag_format=config.tag_format,
                date_based=config.ecosystem == "dokuwiki",
                version=found,
            )
            if problems:
                raise TagError(f"{config.changelog}:\n" + "\n".join(problems))
        return found


def delete(
    root: Path,
    config: ReleaseConfig,
    forge: Forge,
    version_string: str,
    *,
    remote: str | None = processes.DEFAULT_REMOTE,
    offline: bool = False,
    dry_run: bool = False,
) -> list[str]:
    """Delete the release tag locally and on ``remote`` while no release exists.

    ``remote`` of ``None`` leaves the remote alone and does not ask it.
    """
    tag = config.tag(version_string)
    current = state(root, forge, tag, offline=offline, remote=remote)
    if current.release_exists:
        raise TagError(
            f"a {forge.name} release exists for {tag}; the version is spent. "
            "Publish the fix as a new version instead of moving this tag."
        )
    if current.revision is None and current.remote_revision is None:
        raise TagError(f"tag {tag} exists neither locally nor on the remote")
    deleted = []
    if current.revision is not None:
        _change(root, ["tag", "-d", tag], dry_run=dry_run)
        deleted.append("local")
    if remote and current.remote_revision is not None:
        _change(
            root,
            ["push", remote, f":refs/tags/{tag}"],
            dry_run=dry_run,
            contacts_remote=True,
        )
        deleted.append("remote")
    return deleted


def _change(
    root: Path,
    arguments: Sequence[str],
    *,
    dry_run: bool,
    contacts_remote: bool = False,
) -> None:
    """Run a Git command that changes something, or say what a dry run declined."""
    if dry_run:
        reporting.command(["git", *arguments], executed=False)
        return
    processes.git(root, *arguments, remote=contacts_remote, echo=True)


def check_published(
    root: Path,
    config: ReleaseConfig,
    forge: Forge,
    version_string: str,
    *,
    remote: str = processes.DEFAULT_REMOTE,
) -> str:
    """Return the revision the release tag names, once ``remote`` holds the same tag.

    For a project that publishes no artifact, the tag is the release, and
    this is its publication check: the tag exists here as the annotated
    release tag, and the remote has the identical tag object.
    """
    tag = config.tag(version_string)
    current = state(root, forge, tag, offline=True, remote=remote)
    if current.revision is None:
        raise TagError(f"tag {tag} does not exist; create and push it first")
    problems = []
    if not current.annotated:
        problems.append(f"tag {tag} is lightweight; release tags are annotated")
    expected = config.tag_message_for(version_string)
    if current.annotated and current.message != expected:
        problems.append(f"tag {tag} says {current.message!r}, expected {expected!r}")
    if current.remote_revision is None:
        problems.append(f"tag {tag} is not on {remote}; push it first")
    else:
        local_object = processes.git(root, "rev-parse", f"refs/tags/{tag}").strip()
        if current.remote_revision != local_object:
            problems.append(f"tag {tag} differs between {remote} and this repository")
    if problems:
        raise TagError(
            f"{tag} is not published as the release tag:\n  " + "\n  ".join(problems)
        )
    return current.revision


def check(
    root: Path,
    config: ReleaseConfig,
    forge: Forge,
    version_string: str,
    *,
    revision: str = "HEAD",
    offline: bool = False,
    remote: str | None = processes.DEFAULT_REMOTE,
) -> list[str]:
    """Return every reason the tag is not a valid release tag for the version."""
    tag = config.tag(version_string)
    target = processes.git(
        root, "rev-parse", "--verify", f"{revision}^{{commit}}"
    ).strip()
    current = state(root, forge, tag, offline=offline, remote=remote)
    problems = []
    if current.revision is None:
        return [f"tag {tag} does not exist"]
    if not current.annotated:
        problems.append(f"tag {tag} is lightweight; release tags are annotated")
    expected = config.tag_message_for(version_string)
    if current.annotated and current.message != expected:
        problems.append(f"tag {tag} says {current.message!r}, expected {expected!r}")
    if current.revision != target:
        problems.append(
            f"tag {tag} points at {current.revision[:12]}, not {target[:12]}"
        )
    if current.remote_revision is not None:
        # ls-remote reports the tag object, not its peeled target commit.
        local_object = processes.git(root, "rev-parse", f"refs/tags/{tag}").strip()
        if current.remote_revision != local_object:
            problems.append(f"tag {tag} differs between {remote} and this repository")
    return problems
