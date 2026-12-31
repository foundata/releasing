# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Post-publish verification: the index serves what was validated.

Three questions after an upload. Does the index serve, for this version, files
whose digests match the manifest the build recorded? Does an isolated install
of that version report it? Does the forge report the version's tag as the
latest release? A release that cannot answer all three is not finished.

A project that publishes no artifact has no index to ask. Its release is the
tag, so the questions become whether the remote holds the release tag and
whether the forge reports it as latest.

DokuWiki's extension directory points straight at the forge release ZIP. The
download must work anonymously and serve the validated bytes before we give
the maintainer the date and URL to publish there.

Packagist serves no file of its own either: it reads the repository at the
tag. Its question is whether it lists the version at the commit the release
tag names, under the package name composer.json states at that commit. A
version Packagist has not listed yet is asked for again for about a minute,
because it reads the repository after the notification, not during it. The
archive built for a Composer package is served by the forge release instead,
so with a manifest the question for the forge becomes whether that release
carries exactly the validated files.

``contact`` is the mail address of the declaration's ``contact`` key, which
every request to an index carries in its User-Agent; the forge carries its own.
"""

import hashlib
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from http.client import HTTPException
from pathlib import Path
from time import sleep

from releasing import artifacts, dokuwiki, fetch, forge_api, processes, reporting
from releasing import tag as tagging
from releasing.artifacts import COMPOSER_NAME, MANIFEST, Manifest, ManifestEntry
from releasing.config import ReleaseConfig
from releasing.forges import Forge

PACKAGIST_METADATA = "https://repo.packagist.org/p2/{name}.json"
PACKAGIST_RETRIES = 6
PACKAGIST_RETRY_DELAY = 10.0
_PACKAGIST_SUBMIT = "https://packagist.org/packages/submit"
# Composer 2 metadata lists each version as the change from the one before it.
_MINIFIED = "composer/2.0"
_UNSET = "__unset"


class VerificationError(RuntimeError):
    """The published release could not be verified."""


class UnlistedError(VerificationError):
    """The index does not list the version, which may only mean not yet."""


class UnknownPackageError(VerificationError):
    """The index knows no package of that name, so it lists no version either."""


@dataclass(frozen=True)
class IndexFile:
    """One file the index serves for a version."""

    filename: str
    sha256: str


@dataclass(frozen=True)
class IndexReference:
    """The source commit an index records for a version it reads from the forge.

    ``version`` is the index's own spelling, such as ``v2.2.1`` on Packagist.
    """

    name: str
    version: str
    reference: str


def check_distribution(
    manifest: Manifest,
    *,
    index: str,
    version: str,
    distribution: str | None = None,
    install: bool = True,
    contact: str | None = None,
) -> None:
    """Verify one distribution's published files and, for PyPI, installed version.

    Stop at the first failure, reporting each completed check as it succeeds.
    ``install=False`` skips only the isolated installation; the published
    files must still match the manifest exactly.
    """
    distribution, selected = select_distribution(
        manifest, index=index, version=version, distribution=distribution
    )
    problems = compare_with_manifest(
        selected, index_files(index, distribution, version, contact=contact)
    )
    if problems:
        raise VerificationError(
            f"{index} serves other files than were validated:\n  "
            + "\n  ".join(problems)
        )
    reporting.phase(f"Verified {index} serves the validated files for {version}")
    if index == "pypi" and install:
        reported = installed_version(distribution, version)
        if reported != version:
            raise VerificationError(
                f"an isolated install of {distribution} reports {reported}, not {version}"
            )
        reporting.phase(
            f"Verified an isolated install reports {distribution} {reported}"
        )


def check_dokuwiki(
    config: ReleaseConfig,
    forge: Forge,
    manifest_path: Path,
    *,
    version: str | None = None,
    remote: str = processes.DEFAULT_REMOTE,
) -> str:
    """Verify the published ZIP and return the extension directory's two fields."""
    try:
        content = manifest_path.read_bytes()
    except OSError as exc:
        raise VerificationError(f"cannot read manifest {manifest_path}: {exc}") from exc
    manifest = artifacts.parse_manifest(content, source=str(manifest_path))
    found = manifest.version if version is None else version
    if not dokuwiki.is_date(found):
        raise VerificationError(
            f"expected a DokuWiki release date (YYYY-MM-DD), got {found!r}"
        )
    artifacts.check_dokuwiki_manifest(manifest, config.repository, found)
    tag = config.tag(found)
    revision = tagging.check_published(config.root, config, forge, found, remote=remote)
    if revision != manifest.source_revision:
        raise VerificationError(
            f"the artifacts were built from {manifest.source_revision}, but {tag} "
            f"names {revision}"
        )
    reporting.phase(f"Verified {remote} has {tag} at {revision[:12]}")
    check_forge_assets(
        forge, tag, manifest, manifest_sha256=hashlib.sha256(content).hexdigest()
    )
    check_latest(forge, tag)
    archive = manifest.artifacts[0]
    url = forge.download_url(tag, archive.filename)
    _check_download(url, archive, contact=config.contact)
    return f"lastupdate : {found}\ndownloadurl: {url}"


def _check_download(url: str, archive: ManifestEntry, *, contact: str | None) -> None:
    """Read the ZIP just as an unauthenticated DokuWiki installation would."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": fetch.user_agent(contact), "Cache-Control": "no-cache"},
    )
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=fetch.TIMEOUT) as response:
            reporting.request("GET", url, response.status)
            while chunk := response.read(64 * 1024):
                size += len(chunk)
                if 0 <= archive.size < size:
                    raise VerificationError(
                        f"{url}: download exceeds the validated size"
                    )
                digest.update(chunk)
    except urllib.error.HTTPError as exc:
        exc.close()
        reporting.request("GET", url, exc.code)
        raise VerificationError(f"{url}: HTTP {exc.code} {exc.reason}") from exc
    except (HTTPException, OSError, ValueError) as exc:
        reporting.request("GET", url, "failed")
        raise VerificationError(f"{url}: {exc}") from exc
    if digest.hexdigest() != archive.sha256:
        raise VerificationError(f"{url}: download differs from the validated ZIP")
    reporting.phase(f"Verified the public download of {archive.filename}")


def check_packagist(
    root: Path,
    revision: str,
    version: str,
    *,
    retries: int = PACKAGIST_RETRIES,
    delay: float = PACKAGIST_RETRY_DELAY,
    contact: str | None = None,
) -> IndexReference:
    """Verify that Packagist lists ``version`` at ``revision``, the tag's commit.

    The package name is the one composer.json states at ``revision`` in the
    repository at ``root``. A version Packagist does not list yet is asked for
    again up to ``retries`` times, ``delay`` seconds apart.
    """
    name = composer_name(root, revision)
    listed = packagist_reference(
        name, version, retries=retries, delay=delay, contact=contact
    )
    if listed.reference != revision:
        raise VerificationError(
            f"packagist lists {name} {listed.version} at {listed.reference[:12]}, "
            f"but the tag names {revision[:12]}"
        )
    reporting.phase(
        f"Verified packagist lists {name} {listed.version} at {revision[:12]}"
    )
    return listed


def check_forge_assets(
    forge: Forge, tag: str, manifest: Manifest, *, manifest_sha256: str | None = None
) -> None:
    """Verify that the forge release for ``tag`` carries exactly the manifest's files.

    For Composer and DokuWiki the forge release is the only place that serves
    the built archive, so it takes the place of an index's file list. With
    ``manifest_sha256``, the digest of the manifest file itself, the release
    must carry that file too.
    """
    attached = forge_assets(forge, tag)
    if attached is None:
        raise VerificationError(f"{forge.name} has no release for {tag}")
    problems = compare_forge_assets(manifest, attached, manifest_sha256=manifest_sha256)
    if problems:
        raise VerificationError(
            f"the {forge.name} release {tag} carries other files than were "
            "validated:\n  " + "\n  ".join(problems)
        )
    reporting.phase(
        f"Verified the {forge.name} release {tag} carries the validated files"
    )


def check_latest(forge: Forge, tag: str) -> None:
    """Verify that the forge reports ``tag`` as its latest release."""
    latest = latest_tag(forge)
    if latest != tag:
        raise VerificationError(
            f"{forge.name} reports {latest or 'no release'} as latest, not {tag}"
        )
    reporting.phase(f"Verified {forge.name} reports {tag} as the latest release")


def pypi_files(
    name: str, version: str, *, contact: str | None = None
) -> list[IndexFile]:
    """The files PyPI serves for one version of one distribution."""
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    document = _get(url, contact=contact)
    urls = document.get("urls") if isinstance(document, dict) else None
    if not isinstance(urls, list) or not urls:
        raise VerificationError(f"{url}: no files published for {name} {version}")
    files = []
    for entry in urls:
        digests = entry.get("digests", {}) if isinstance(entry, dict) else {}
        digest = digests.get("sha256") if isinstance(digests, dict) else None
        filename = entry.get("filename") if isinstance(entry, dict) else None
        if not isinstance(filename, str) or not isinstance(digest, str):
            raise VerificationError(f"{url}: a published file lacks name or digest")
        files.append(IndexFile(filename, digest))
    return files


def galaxy_files(
    name: str, version: str, *, contact: str | None = None
) -> list[IndexFile]:
    """The artifact Ansible Galaxy serves for one version of one collection."""
    namespace, _, collection = name.partition(".")
    if not namespace or not collection:
        raise VerificationError(f"not a collection name: {name!r}")
    url = (
        "https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/"
        f"collections/index/{namespace}/{collection}/versions/{version}/"
    )
    document = _get(url, contact=contact)
    artifact = document.get("artifact") if isinstance(document, dict) else None
    if not isinstance(artifact, dict):
        raise VerificationError(f"{url}: the published version has no artifact")
    filename, digest = artifact.get("filename"), artifact.get("sha256")
    if not isinstance(filename, str) or not isinstance(digest, str):
        raise VerificationError(f"{url}: the artifact lacks a name or digest")
    return [IndexFile(filename, digest)]


def forge_assets(forge: Forge, tag: str) -> list[IndexFile] | None:
    """The files attached to the forge release for ``tag``, or None without one.

    A file the forge states no SHA-256 for comes back with an empty ``sha256``.
    """
    assets = forge_api.release_assets(forge, tag)
    if assets is None:
        return None
    return [IndexFile(asset.name, asset.sha256) for asset in assets]


def compare_forge_assets(
    manifest: Manifest,
    attached: list[IndexFile],
    *,
    manifest_sha256: str | None = None,
) -> list[str]:
    """Every manifest file the release lacks or carries with another digest.

    The manifest itself is attached beside its files. With ``manifest_sha256``
    it is compared like them; without, it is only allowed. Any other file the
    manifest does not name is reported.
    """
    carried = {item.filename: item.sha256 for item in attached}
    expected = [(entry.filename, entry.sha256) for entry in manifest.artifacts]
    if manifest_sha256 is not None:
        expected.append((MANIFEST, manifest_sha256))
    problems = []
    for filename, digest in expected:
        if filename not in carried:
            problems.append(f"{filename}: not attached")
        elif not carried[filename]:
            problems.append(f"{filename}: the forge reports no SHA-256")
        elif carried[filename] != digest:
            problems.append(
                f"{filename}: attached digest differs from the validated file"
            )
    listed = {entry.filename for entry in manifest.artifacts} | {MANIFEST}
    for filename in sorted(set(carried) - listed):
        problems.append(f"{filename}: attached but not in the manifest")
    return problems


def composer_name(root: Path, revision: str) -> str:
    """The package name composer.json states at ``revision``.

    Packagist names a package after the composer.json at the repository's root
    and keeps that name, so the committed file is the authority rather than a
    second declaration that could drift from it.
    """
    where = f"composer.json at {revision[:12]}"
    try:
        text = processes.git(root, "show", f"{revision}:composer.json")
    except processes.ProcessError as exc:
        raise VerificationError(f"cannot read {where}: {exc}") from exc
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise VerificationError(f"{where} is not valid JSON: {exc}") from exc
    name = document.get("name") if isinstance(document, dict) else None
    if not isinstance(name, str) or not COMPOSER_NAME.fullmatch(name):
        raise VerificationError(f"{where} states no package name as vendor/name")
    return name


def packagist_reference(
    name: str,
    version: str,
    *,
    retries: int = 0,
    delay: float = PACKAGIST_RETRY_DELAY,
    contact: str | None = None,
) -> IndexReference:
    """The commit Packagist records for one tagged version of one package.

    Packagist spells a version as its tag or as composer.json's ``version``,
    with or without a leading ``v``; both match. A version it does not list
    raises UnlistedError after ``retries`` more attempts ``delay`` seconds
    apart. A package it does not know raises UnknownPackageError at once,
    because a package is submitted by hand rather than appearing on its own;
    any other failure stops at once too.
    """
    if not COMPOSER_NAME.fullmatch(name):
        raise VerificationError(f"not a Composer package name: {name!r}")
    attempt = 0
    while True:
        try:
            return _packagist_listing(name, version, contact=contact)
        except UnlistedError as exc:
            if attempt >= retries:
                if attempt:
                    raise UnlistedError(f"{exc} after {attempt + 1} checks") from exc
                raise
        attempt += 1
        reporting.phase(
            f"Re-checking packagist for {name} {version} in {delay:g}s "
            f"({attempt}/{retries}): not listed yet"
        )
        sleep(delay)


def _packagist_listing(
    name: str, version: str, *, contact: str | None
) -> IndexReference:
    url = PACKAGIST_METADATA.format(name=name)
    try:
        document = fetch.get(url, contact=contact)
    except fetch.NotFoundError as exc:
        raise UnknownPackageError(
            f"{url}: packagist knows no package {name} (HTTP 404); a new package "
            f"is submitted once at {_PACKAGIST_SUBMIT}"
        ) from exc
    except fetch.FetchError as exc:
        raise VerificationError(str(exc)) from exc
    packages = document.get("packages") if isinstance(document, dict) else None
    entries = packages.get(name) if isinstance(packages, dict) else None
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) for entry in entries
    ):
        raise VerificationError(f"{url}: no version list for {name}")
    if document.get("minified") == _MINIFIED:
        entries = expand_minified(entries)
    spellings = (version, f"v{version}")
    for entry in entries:
        spelled = entry.get("version")
        if isinstance(spelled, str) and spelled in spellings:
            source = entry.get("source")
            reference = source.get("reference") if isinstance(source, dict) else None
            if not isinstance(reference, str) or not reference:
                raise VerificationError(
                    f"{url}: {name} {spelled} records no source reference"
                )
            return IndexReference(name, spelled, reference)
    raise UnlistedError(f"{url}: packagist does not list {name} {version}")


def expand_minified(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    """Restore Composer 2 metadata that states each version as a change.

    Each entry holds only the keys that differ from the entry before it, and
    ``"__unset"`` removes a key, as Composer's MetadataMinifier writes them.
    """
    expanded = []
    current: dict[str, object] = {}
    for entry in entries:
        current = dict(current)
        for key, value in entry.items():
            if value == _UNSET:
                current.pop(key, None)
            else:
                current[key] = value
        expanded.append(current)
    return expanded


def index_files(
    index: str, name: str, version: str, *, contact: str | None = None
) -> list[IndexFile]:
    """The files the declared index serves for one version."""
    if index == "pypi":
        return pypi_files(name, version, contact=contact)
    if index == "galaxy":
        return galaxy_files(name, version, contact=contact)
    raise VerificationError(f"the {index} index publishes nothing to verify")


def select_distribution(
    manifest: Manifest, *, index: str, version: str, distribution: str | None = None
) -> tuple[str, Manifest]:
    """Select one distribution's entries without changing the manifest schema.

    Infer the name only for a single distribution. Python names compare with
    case, hyphens, underscores and dots normalized; Galaxy names retain their
    namespace and collection spelling. No local artifact files are required.
    """
    if index not in {"pypi", "galaxy"}:
        raise VerificationError(f"the {index} index publishes nothing to verify")
    if not version:
        raise VerificationError("the manifest has no version; pass --version")
    grouped: dict[str, list[ManifestEntry]] = {}
    for entry in manifest.artifacts:
        name = _distribution_name(entry.filename, index, version)
        grouped.setdefault(name, []).append(entry)
    if distribution is None:
        if len(grouped) != 1:
            raise VerificationError(
                "cannot tell which distribution to verify; pass --distribution"
            )
        distribution = next(iter(grouped))
    elif index == "pypi":
        distribution = re.sub(r"[-_.]+", "-", distribution).lower()
    if distribution not in grouped:
        raise VerificationError(f"no artifacts for {distribution} in the manifest")
    return distribution, replace(manifest, artifacts=tuple(grouped[distribution]))


def _distribution_name(filename: str, index: str, version: str) -> str:
    suffix = f"-{version}.tar.gz"
    if index == "pypi" and filename.endswith(".whl") and "-" in filename:
        name = filename.partition("-")[0]
    elif filename.endswith(suffix):
        name = filename.removesuffix(suffix)
        if index == "galaxy":
            namespace, separator, collection = name.partition("-")
            if not separator or not namespace or not collection:
                raise VerificationError(f"cannot identify collection from {filename!r}")
            return f"{namespace}.{collection}"
    else:
        raise VerificationError(f"cannot identify distribution from {filename!r}")
    return re.sub(r"[-_.]+", "-", name).lower()


def compare_with_manifest(manifest: Manifest, published: list[IndexFile]) -> list[str]:
    """Return every manifest file the index does not serve with the same digest."""
    served = {entry.filename: entry.sha256 for entry in published}
    problems = []
    for entry in manifest.artifacts:
        if entry.filename not in served:
            problems.append(f"{entry.filename}: not published")
        elif served[entry.filename] != entry.sha256:
            problems.append(
                f"{entry.filename}: published digest differs from the validated file"
            )
    for filename in sorted(
        set(served) - {entry.filename for entry in manifest.artifacts}
    ):
        problems.append(f"{filename}: published but not in the manifest")
    return problems


def installed_version(name: str, version: str, command: str | None = None) -> str:
    """Install the published version in an isolated environment and ask its version.

    The package's index metadata is refreshed rather than taken from the local
    cache. This check runs moments after an upload, which is exactly when a
    cached index listing still predates the version being verified and would
    report it as nonexistent.
    """
    uv = str(processes.executable("uv"))
    invocation = [
        uv,
        "run",
        "--isolated",
        "--no-project",
        "--refresh-package",
        name,
        "--with",
        f"{name}=={version}",
        "--",
    ]
    if command is None:
        script = f"from importlib.metadata import version; print(version({name!r}))"
        invocation += ["python", "-c", script]
    else:
        invocation += [command, "--version"]
    return processes.run(invocation, timeout=900, echo=True).strip()


def latest_tag(forge: Forge) -> str | None:
    """The tag the forge reports as its latest release."""
    return forge_api.latest_release_tag(forge)


def _get(url: str, *, contact: str | None) -> object:
    try:
        return fetch.get(url, contact=contact)
    except fetch.NotFoundError as exc:
        raise VerificationError(f"{url}: not published (HTTP 404)") from exc
    except fetch.FetchError as exc:
        raise VerificationError(str(exc)) from exc
