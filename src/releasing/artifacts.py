# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Distribution artifacts: inspect them, check them, record their digests.

Wheels, source distributions, Ansible collection tarballs, Composer archives
and DokuWiki ZIPs are inspected without extraction. The checks cover the
version in the metadata and in the file name, relative links
in the description that break on the index, tool caches and bytecode that
leaked into a published wheel, and unsafe archive members. The manifest
records the SHA-256 of every file that passed, so what is uploaded and later
served can be compared with what was validated. A ``.sha256`` file it lists
beside the file it names must state that file's digest. Nothing here runs Git
or another program.
"""

import hashlib
import json
import re
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from releasing import dokuwiki, markdown
from releasing.config import DOKUWIKI_INFO, is_archive_prefix

SCHEMA_VERSION = 1
MANIFEST = "artifacts.json"
# The checksum file published beside a Composer archive, in sha256sum's format.
CHECKSUM_SUFFIX = ".sha256"
_CHECKSUM_LINE = re.compile(r"(?P<digest>[0-9a-fA-F]{64}) [ *](?P<name>[^\n]+)\n?")
_MAX_CHECKSUM_BYTES = 4096
# Composer's rule for a package name, from its composer.json schema, written
# with a mandatory separator between runs so that matching cannot backtrack.
COMPOSER_NAME = re.compile(
    r"[a-z0-9]+(?:[_.-][a-z0-9]+)*/[a-z0-9]+(?:(?:[_.]|-{1,2})[a-z0-9]+)*"
)
_FORBIDDEN_PARTS = frozenset(
    {
        ".git",
        ".hypothesis",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
    }
)
_FORBIDDEN_NAMES = frozenset({".coverage", ".DS_Store"})
_FORBIDDEN_SUFFIXES = frozenset({".pyc", ".pyo", ".orig", ".rej"})
# uv_build keeps the untransformed project file beside the rewritten one in
# every source distribution, so this one name is expected rather than litter.
_EXPECTED_NAMES = frozenset({"pyproject.toml.orig"})


class ArtifactError(ValueError):
    """An artifact cannot be read or is not a supported distribution."""


@dataclass(frozen=True)
class Artifact:
    """What an archive says about itself: kind, name, version, description, members.

    ``prefix`` is the directory holding a Composer package or DokuWiki
    extension, and empty for the other kinds. A Composer archive's ``version`` is
    the one its ``composer.json`` states without a leading ``v``, and empty
    when that file states none.
    """

    path: Path
    kind: str
    name: str
    version: str
    description: str
    members: tuple[str, ...]
    prefix: str = ""


def inspect(path: Path) -> Artifact:
    """Read the metadata and member list of a distribution archive."""
    if path.suffix == ".whl":
        return _inspect_wheel(path)
    if path.suffix == ".zip":
        return _inspect_dokuwiki(path)
    if path.name.endswith(".tar.gz"):
        return _inspect_tarball(path)
    raise ArtifactError(
        f"{path.name}: not a wheel, sdist, collection tarball, Composer archive "
        "or DokuWiki ZIP"
    )


def check(
    artifacts: Iterable[Artifact], *, version: str, names: Sequence[str] = ()
) -> list[str]:
    """Return every problem that makes the artifacts unpublishable.

    ``version`` is the version every artifact must carry in its metadata and
    file name. ``names`` are the distribution names that must all be present.
    A Composer archive need not state a version in its ``composer.json``, and
    has no description: Packagist shows the README from the repository.
    """
    problems: list[str] = []
    seen: set[str] = set()
    for artifact in artifacts:
        where = artifact.path.name
        seen.add(artifact.name)
        composer = artifact.kind == "composer"
        if artifact.version != version and not (composer and not artifact.version):
            problems.append(
                f"{where}: metadata version {artifact.version} != {version}"
            )
        if composer and not where.startswith(f"{artifact.prefix}-"):
            problems.append(
                f"{where}: file name does not start with its directory "
                f"{artifact.prefix}"
            )
        elif not _filename_has_version(artifact, version):
            problems.append(f"{where}: file name does not carry version {version}")
        for member in artifact.members:
            problems.extend(f"{where}: {reason}" for reason in _member_problems(member))
        if artifact.kind not in {"composer", "dokuwiki"} and (
            artifact.kind != "wheel" or artifact.description
        ):
            problems.extend(
                f"{where}: {reason}" for reason in _description_problems(artifact)
            )
    for name in names:
        if name not in seen:
            problems.append(
                f"no artifact for {name} among {', '.join(sorted(seen)) or 'none'}"
            )
    return problems


def _filename_has_version(artifact: Artifact, expected: str) -> bool:
    """Compare the version field using the artifact kind's filename format."""
    filename = artifact.path.name
    if artifact.kind == "dokuwiki":
        suffix = f"-{expected}.zip"
        return filename.endswith(suffix) and len(filename) > len(suffix)
    if artifact.kind == "composer":
        # The directory, then the tag, which ends in the version whatever
        # tag-format puts before it: v2.3.0 carries 2.3.0, v12.3.0 does not.
        tag = filename.removesuffix(".tar.gz").removeprefix(f"{artifact.prefix}-")
        return filename.endswith(".tar.gz") and bool(
            re.fullmatch(r"(?:.*[^0-9.])?" + re.escape(expected), tag)
        )
    if artifact.kind == "collection":
        # Namespace and collection names contain no hyphens; versions may.
        fields = filename.removesuffix(".tar.gz").split("-", 2)
        return (
            filename.endswith(".tar.gz") and len(fields) == 3 and fields[2] == expected
        )
    try:
        if artifact.kind == "wheel":
            found = parse_wheel_filename(filename)[1]
        else:
            found = parse_sdist_filename(filename)[1]
        return found == Version(expected)
    except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion):
        return False


@dataclass(frozen=True)
class ManifestEntry:
    """One validated file and its digest."""

    filename: str
    sha256: str
    size: int


@dataclass(frozen=True)
class AnsibleSanity:
    """Passing sanity evidence bound to a source revision and artifact digests."""

    source_revision: str
    sessions: tuple[str, ...]
    tools: dict[str, str]
    artifacts: dict[str, str]


@dataclass(frozen=True)
class Manifest:
    """The validated set of files for one version of one repository."""

    repository: str
    version: str
    source_revision: str | None
    artifacts: tuple[ManifestEntry, ...]
    created: str
    ansible_sanity: AnsibleSanity | None = None


def dokuwiki_filename(name: str, version: str) -> str:
    """Name the DokuWiki release asset after the repository and release date."""
    return f"{name}-{version}.zip"


def check_dokuwiki_manifest(manifest: Manifest, repository: str, version: str) -> None:
    """Require one dated ZIP tied to the expected repository and a Git commit."""
    if not dokuwiki.is_date(version) or manifest.version != version:
        raise ArtifactError(
            f"expected DokuWiki release date {version!r}, manifest states "
            f"{manifest.version!r}"
        )
    if manifest.repository != repository:
        raise ArtifactError(
            f"expected repository {repository!r}, manifest states {manifest.repository!r}"
        )
    if not re.fullmatch(r"[a-f0-9]{40}", manifest.source_revision or ""):
        raise ArtifactError("the DokuWiki manifest needs a full source revision")
    expected = dokuwiki_filename(repository.partition("/")[2], version)
    if [entry.filename for entry in manifest.artifacts] != [expected]:
        raise ArtifactError(f"the DokuWiki manifest must list only {expected}")


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file's content."""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ArtifactError(f"cannot read {path}: {exc}") from exc
    return digest.hexdigest()


def checksum_text(path: Path) -> str:
    """The line ``sha256sum`` writes for ``path``: digest, two spaces, file name.

    The name is the plain file name, so ``sha256sum -c`` succeeds in the
    directory that holds both files, wherever that is.
    """
    return f"{sha256_file(path)}  {path.name}\n"


def read_composer_json(text: str | bytes, *, where: str) -> tuple[str, str]:
    """The package name and version a ``composer.json`` states.

    The name must be ``vendor/name`` as Composer spells it. The version is
    optional, since Composer takes it from the tag, and is returned without a
    leading ``v``; an empty string means none. ``where`` names the file in
    messages.
    """
    try:
        document = json.loads(text)
    except (UnicodeError, ValueError) as exc:
        raise ArtifactError(f"{where} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ArtifactError(f"{where} holds no JSON object")
    name = document.get("name")
    if not isinstance(name, str) or not COMPOSER_NAME.fullmatch(name):
        raise ArtifactError(f"{where} states no package name as vendor/name")
    version = document.get("version", "")
    if not isinstance(version, str):
        raise ArtifactError(f"{where} states a version that is not a string")
    return name, version.removeprefix("v")


def build_manifest(
    files: Sequence[Path], *, repository: str, version: str, source_revision: str | None
) -> Manifest:
    """Digest every file into a manifest with unique, portable basenames."""
    names = [path.name for path in files]
    problems = _manifest_name_problems(names)
    if problems:
        raise ArtifactError("; ".join(problems))
    if not files:
        raise ArtifactError("a manifest needs at least one artifact")
    return Manifest(
        repository=repository,
        version=version,
        source_revision=source_revision,
        artifacts=tuple(
            ManifestEntry(path.name, sha256_file(path), path.stat().st_size)
            for path in files
        ),
        created=datetime.now(UTC).isoformat(timespec="seconds"),
    )


_RESERVED_KEYS = frozenset(
    {
        "schemaVersion",
        "generator",
        "repository",
        "version",
        "sourceRevision",
        "created",
        "artifacts",
        "ansibleSanity",
    }
)


def dump_manifest(
    manifest: Manifest, *, extra: Mapping[str, object] | None = None
) -> str:
    """The manifest as stable, indented JSON.

    ``extra`` adds producer-specific top-level keys, such as the revision of a
    guide a gate implements. They may not shadow the standard keys and must
    be JSON-serializable. Readers of the standard shape ignore them.
    """
    document: dict[str, object] = {
        "schemaVersion": SCHEMA_VERSION,
        "generator": "releasing",
        "repository": manifest.repository,
        "version": manifest.version,
        "sourceRevision": manifest.source_revision,
        "created": manifest.created,
    }
    if manifest.ansible_sanity is not None:
        sanity = manifest.ansible_sanity
        document["ansibleSanity"] = {
            "result": "passed",
            "sourceRevision": sanity.source_revision,
            "sessions": list(sanity.sessions),
            "tools": sanity.tools,
            "artifacts": sanity.artifacts,
        }
    for key, value in (extra or {}).items():
        if key in _RESERVED_KEYS:
            raise ArtifactError(f"extra manifest key {key!r} shadows a standard key")
        if not key or not isinstance(key, str):
            raise ArtifactError("extra manifest keys must be non-empty strings")
        document[key] = value
    document["artifacts"] = [
        {"filename": entry.filename, "sha256": entry.sha256, "size": entry.size}
        for entry in manifest.artifacts
    ]
    try:
        return json.dumps(document, indent=2) + "\n"
    except (TypeError, ValueError) as exc:
        raise ArtifactError(
            f"extra manifest keys must be JSON-serializable: {exc}"
        ) from exc


def load_manifest(path: Path) -> Manifest:
    """Read a manifest written by ``dump_manifest`` or a compatible one.

    Only the ``artifacts`` list with ``filename`` and ``sha256`` is required.
    File names must be unique basenames, never paths or Windows streams.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ArtifactError(f"cannot read manifest {path}: {exc}") from exc
    return parse_manifest(text, source=str(path))


def parse_manifest(text: str | bytes, *, source: str = "<manifest>") -> Manifest:
    """Parse a captured manifest without rereading a mutable source file."""
    path = source
    try:
        data = json.loads(text)
    except (UnicodeError, ValueError) as exc:
        raise ArtifactError(f"cannot read manifest {path}: {exc}") from exc
    entries = data.get("artifacts") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ArtifactError(f"{path}: manifest needs a non-empty artifacts list")
    artifacts = []
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("filename"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", "")))
        ):
            raise ArtifactError(f"{path}: every artifact needs filename and sha256")
        size = entry.get("size", -1)
        artifacts.append(
            ManifestEntry(
                str(entry["filename"]),
                str(entry["sha256"]),
                int(size) if isinstance(size, int) else -1,
            )
        )
    problems = _manifest_name_problems(entry.filename for entry in artifacts)
    if problems:
        raise ArtifactError(f"{path}: " + "; ".join(problems))
    return Manifest(
        repository=str(data.get("repository", "")),
        version=str(data.get("version", "")),
        source_revision=(
            str(data["sourceRevision"])
            if isinstance(data.get("sourceRevision"), str)
            else None
        ),
        artifacts=tuple(artifacts),
        created=str(data.get("created", "")),
        ansible_sanity=(
            _parse_sanity(data["ansibleSanity"]) if "ansibleSanity" in data else None
        ),
    )


def _parse_sanity(data: object) -> AnsibleSanity:
    if not isinstance(data, dict) or data.get("result") != "passed":
        raise ArtifactError("ansibleSanity must record a passed run")
    revision = data.get("sourceRevision")
    sessions = data.get("sessions")
    tools = data.get("tools")
    digests = data.get("artifacts")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ArtifactError("ansibleSanity needs a full sourceRevision")
    if (
        not isinstance(sessions, list)
        or not sessions
        or any(
            not isinstance(s, str)
            or not re.fullmatch(r"ansible-test-sanity-[a-zA-Z0-9_.-]+", s)
            for s in sessions
        )
        or len(set(sessions)) != len(sessions)
    ):
        raise ArtifactError("ansibleSanity needs distinct concrete sanity sessions")
    if (
        not isinstance(tools, dict)
        or not {"releasing", "uv", "nox"} <= tools.keys()
        or any(
            not isinstance(k, str) or not isinstance(v, str) or not v.strip()
            for k, v in tools.items()
        )
    ):
        raise ArtifactError("ansibleSanity needs releasing, uv and nox tool versions")
    if (
        not isinstance(digests, dict)
        or not digests
        or any(
            not isinstance(k, str)
            or not isinstance(v, str)
            or not re.fullmatch(r"[0-9a-f]{64}", v)
            for k, v in digests.items()
        )
        or _manifest_name_problems(digests)
    ):
        raise ArtifactError(
            "ansibleSanity needs artifact filenames and SHA-256 digests"
        )
    return AnsibleSanity(revision, tuple(sessions), tools, digests)


def require_ansible_sanity(manifest: Manifest) -> None:
    """Refuse Galaxy publication without evidence for these exact source and bytes."""
    sanity = manifest.ansible_sanity
    if sanity is None:
        raise ArtifactError(
            "Ansible sanity evidence is missing; rebuild with release build"
        )
    # Validate library-constructed evidence as strictly as parsed JSON.
    _parse_sanity(
        {
            "result": "passed",
            "sourceRevision": sanity.source_revision,
            "sessions": list(sanity.sessions),
            "tools": sanity.tools,
            "artifacts": sanity.artifacts,
        }
    )
    if sanity.source_revision != manifest.source_revision:
        raise ArtifactError("Ansible sanity evidence names a different source revision")
    if sanity.artifacts != {e.filename: e.sha256 for e in manifest.artifacts}:
        raise ArtifactError("Ansible sanity evidence names different artifact digests")


def _manifest_name_problems(filenames: Iterable[str]) -> list[str]:
    """Check names before joining them to a directory on either platform."""
    problems = []
    seen: set[str] = set()
    for filename in filenames:
        if (
            filename in {"", ".", ".."}
            or "\x00" in filename
            or ":" in filename
            or PurePosixPath(filename).name != filename
            or PureWindowsPath(filename).name != filename
        ):
            problems.append(
                f"unsafe artifact filename {filename!r}: expected a bare file name"
            )
        if filename in seen:
            problems.append(f"duplicate artifact filename {filename!r}")
        seen.add(filename)
    return problems


def verify_manifest(
    manifest: Manifest, directory: Path, *, dokuwiki_zip: bool = False
) -> list[str]:
    """Report unsafe names or files that escape, are missing, altered or unlisted.

    Only DokuWiki projects count unlisted ZIP files as extra distributions.
    """
    problems = _manifest_name_problems(entry.filename for entry in manifest.artifacts)
    if problems:
        return problems
    root = directory.resolve()
    listed = {entry.filename for entry in manifest.artifacts}
    for entry in manifest.artifacts:
        try:
            path = (root / entry.filename).resolve(strict=True)
        except FileNotFoundError:
            problems.append(f"{entry.filename}: missing")
            continue
        except (OSError, RuntimeError) as exc:
            problems.append(f"{entry.filename}: cannot resolve artifact: {exc}")
            continue
        if not path.is_relative_to(root):
            problems.append(
                f"{entry.filename}: resolves outside the artifact directory"
            )
        elif not path.is_file():
            problems.append(f"{entry.filename}: missing")
        elif sha256_file(path) != entry.sha256:
            problems.append(f"{entry.filename}: SHA-256 differs from the manifest")
        else:
            problems.extend(_checksum_problems(manifest, entry, path))
    for path in sorted(directory.iterdir()):
        if (
            path.name not in listed
            and path.name != MANIFEST
            and (
                path.suffix == ".whl"
                or path.name.endswith(".tar.gz")
                or (dokuwiki_zip and path.suffix == ".zip")
            )
        ):
            problems.append(f"{path.name}: not in the manifest")
    return problems


def _checksum_problems(
    manifest: Manifest, entry: ManifestEntry, path: Path
) -> list[str]:
    """Whether a listed ``X.sha256`` states the digest of the listed file ``X``.

    Only a checksum file whose subject the manifest lists too is read; its
    own digest was compared already, so this is what ties the two together.
    """
    subject = entry.filename.removesuffix(CHECKSUM_SUFFIX)
    digests = {item.filename: item.sha256 for item in manifest.artifacts}
    if subject == entry.filename or subject not in digests:
        return []
    try:
        with path.open("rb") as stream:
            content = stream.read(_MAX_CHECKSUM_BYTES + 1)
    except OSError as exc:
        return [f"{entry.filename}: cannot read the checksum file: {exc}"]
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = ""
    line = _CHECKSUM_LINE.fullmatch(text)
    if len(content) > _MAX_CHECKSUM_BYTES or line is None:
        return [f"{entry.filename}: not one line of sha256sum output for {subject}"]
    if line["name"] != subject:
        return [f"{entry.filename}: names {line['name']!r}, not {subject}"]
    if line["digest"].lower() != digests[subject]:
        return [f"{entry.filename}: states another SHA-256 than {subject} has"]
    return []


def _inspect_wheel(path: Path) -> Artifact:
    try:
        with zipfile.ZipFile(path) as archive:
            members = []
            for info in archive.infolist():
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise ArtifactError(f"{path.name}: symbolic link {info.filename}")
                members.append(info.filename)
            metadata = [
                name for name in members if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata) != 1:
                raise ArtifactError(
                    f"{path.name}: expected one METADATA, found {len(metadata)}"
                )
            text = archive.read(metadata[0]).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile) as exc:
        raise ArtifactError(f"cannot read wheel {path}: {exc}") from exc
    name, version, description = _parse_metadata(text, path)
    return Artifact(path, "wheel", name, version, description, tuple(members))


def _inspect_dokuwiki(path: Path) -> Artifact:
    """Read one extension's metadata, checking the same paths users install."""
    try:
        with zipfile.ZipFile(path) as archive:
            members = tuple(archive.namelist())
            _check_zip_members(archive, path)
            descriptors = [
                name
                for name in members
                if name.count("/") == 1 and name.partition("/")[2] in DOKUWIKI_INFO
            ]
            if len(descriptors) != 1:
                raise ArtifactError(
                    f"{path.name}: expected one plugin.info.txt or template.info.txt "
                    "under the extension directory"
                )
            descriptor = descriptors[0]
            try:
                base, version = dokuwiki.parse_info(archive.read(descriptor).decode())
                site = f"{base}/VERSION"
                if site in members:
                    stated = dokuwiki.parse_version(archive.read(site).decode())
                    if stated != version:
                        raise ValueError(f"{site} states {stated}, expected {version}")
            except ValueError as exc:
                raise ArtifactError(f"{path.name}: {descriptor}: {exc}") from exc
            if not all(name.startswith(f"{base}/") for name in members):
                raise ArtifactError(f"{path.name}: every member must lie under {base}/")
            broken = archive.testzip()
            if broken is not None:
                raise ArtifactError(f"{path.name}: corrupt ZIP member {broken}")
    except (
        OSError,
        EOFError,
        RuntimeError,
        UnicodeError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise ArtifactError(f"cannot read DokuWiki ZIP {path}: {exc}") from exc
    return Artifact(path, "dokuwiki", base, version, "", members, prefix=base)


def _check_zip_members(archive: zipfile.ZipFile, path: Path) -> None:
    """Reject ambiguous ZIP paths before selecting metadata by name."""
    seen: set[str] = set()
    for info in archive.infolist():
        name = info.orig_filename
        member = name.removesuffix("/")
        if (
            name != info.filename
            or "\\" in name
            or ":" in name
            or any(part in {"", ".", ".."} for part in member.split("/"))
            or stat.S_IFMT(info.external_attr >> 16)
            not in {0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG}
        ):
            raise ArtifactError(f"{path.name}: unsafe ZIP member {name!r}")
        if member in seen:
            raise ArtifactError(f"{path.name}: duplicate ZIP member {member!r}")
        seen.add(member)


def _inspect_tarball(path: Path) -> Artifact:
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            members = []
            for member in archive.getmembers():
                if (
                    member.issym()
                    or member.islnk()
                    or not (member.isfile() or member.isdir())
                ):
                    raise ArtifactError(f"{path.name}: unsafe member {member.name}")
                members.append(member.name)
            manifest = [name for name in members if name == "MANIFEST.json"]
            if manifest:
                return _collection(path, archive, tuple(members))
            info = [
                name
                for name in members
                if name.count("/") == 1 and name.endswith("/PKG-INFO")
            ]
            if not info and any(
                name.count("/") == 1 and name.endswith("/composer.json")
                for name in members
            ):
                return _composer(path, archive, tuple(members))
            if len(info) != 1:
                raise ArtifactError(
                    f"{path.name}: expected one PKG-INFO, found {len(info)}"
                )
            text = _extract(archive, info[0], path).decode("utf-8", errors="replace")
    except (OSError, tarfile.TarError) as exc:
        raise ArtifactError(f"cannot read tarball {path}: {exc}") from exc
    name, version, description = _parse_metadata(text, path)
    return Artifact(path, "sdist", name, version, description, tuple(members))


def _collection(
    path: Path, archive: tarfile.TarFile, members: tuple[str, ...]
) -> Artifact:
    try:
        data = json.loads(_extract(archive, "MANIFEST.json", path))
        info = data["collection_info"]
        name = f"{info['namespace']}.{info['name']}"
        version = str(info["version"])
        readme = str(info.get("readme") or "README.md")
    except (KeyError, TypeError, ValueError) as exc:
        raise ArtifactError(
            f"{path.name}: MANIFEST.json lacks collection_info"
        ) from exc
    description = (
        _extract(archive, readme, path).decode("utf-8", errors="replace")
        if readme in members
        else ""
    )
    return Artifact(path, "collection", name, version, description, members)


def _composer(
    path: Path, archive: tarfile.TarFile, members: tuple[str, ...]
) -> Artifact:
    """A Composer archive: one directory holding the package and its composer.json.

    Unpacking it must create that directory and nothing beside it, so every
    member lies below one top directory, which is itself a directory with a
    name that cannot lead anywhere else, such as ``.`` or ``..`` would.
    """
    tops = sorted({name.split("/", 1)[0] for name in members})
    if len(tops) != 1:
        shown = ", ".join(repr(top) for top in tops[:5])
        raise ArtifactError(
            f"{path.name}: a Composer archive holds one top directory, found "
            f"{len(tops)}: {shown}"
        )
    prefix = tops[0]
    if not is_archive_prefix(prefix):
        raise ArtifactError(
            f"{path.name}: the top directory {prefix!r} is not one safe directory name"
        )
    if any(info.name == prefix and not info.isdir() for info in archive.getmembers()):
        raise ArtifactError(f"{path.name}: {prefix} is not a directory")
    name, version = read_composer_json(
        _extract(archive, f"{prefix}/composer.json", path),
        where=f"{path.name}: {prefix}/composer.json",
    )
    return Artifact(path, "composer", name, version, "", members, prefix=prefix)


def _extract(archive: tarfile.TarFile, member: str, path: Path) -> bytes:
    stream = archive.extractfile(member)
    if stream is None:
        raise ArtifactError(f"{path.name}: cannot read {member}")
    with stream:
        return stream.read()


def _parse_metadata(text: str, path: Path) -> tuple[str, str, str]:
    headers, _, description = text.partition("\n\n")
    fields: dict[str, str] = {}
    for line in headers.splitlines():
        key, separator, value = line.partition(":")
        if separator and key and key[0] != " ":
            fields.setdefault(key.strip().lower(), value.strip())
    name, version = fields.get("name"), fields.get("version")
    if not name or not version:
        raise ArtifactError(f"{path.name}: metadata lacks Name or Version")
    if fields.get("description-content-type", "").split(";")[0].strip() not in (
        "",
        "text/markdown",
    ):
        description = ""
    return name, version, description


def _member_problems(member: str) -> list[str]:
    if "\x00" in member or "\\" in member:
        return [f"unsafe member name {member!r}"]
    parts = PurePosixPath(member).parts
    if PurePosixPath(member).is_absolute() or any(
        part in {"", ".", ".."} for part in parts
    ):
        return [f"unsafe member path {member!r}"]
    problems = []
    if any(
        part in _FORBIDDEN_PARTS or (part.startswith(".") and "cache" in part)
        for part in parts
    ):
        problems.append(f"contains generated path {member}")
    elif (
        parts
        and parts[-1] not in _EXPECTED_NAMES
        and (
            parts[-1] in _FORBIDDEN_NAMES
            or PurePosixPath(parts[-1]).suffix in _FORBIDDEN_SUFFIXES
        )
    ):
        problems.append(f"contains generated file {member}")
    return problems


def _description_problems(artifact: Artifact) -> list[str]:
    if not artifact.description.strip():
        return ["description is empty; the index page would be blank"]
    try:
        document = markdown.analyze(artifact.description)
    except ValueError as exc:
        return [f"description is not parseable Markdown: {exc}"]
    relative = [
        destination.value
        for destination in document.destinations
        if markdown.is_local(destination.value)
    ]
    if relative:
        shown = ", ".join(repr(value) for value in relative[:5])
        more = "" if len(relative) <= 5 else f" and {len(relative) - 5} more"
        return [
            f"description has {len(relative)} relative destination(s) that break on "
            f"the index: {shown}{more}; prepare the README before building"
        ]
    return []
