# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build distributions from an exported revision, never from the working tree.

A release is a commit, not a working tree. The revision is exported with
``git archive``, which honours ``export-ignore`` in ``.gitattributes`` and
carries no developer litter. The package-index Markdown is prepared inside
that export, so the rewritten links ship in the artifacts while the committed
files stay untouched and no `git restore` is needed afterwards. What the
export produces is checked and recorded in a manifest, so exactly those bytes
can be published and later compared with what the index serves.

A Composer package is installed from its repository or from an archive of it,
so its artifact is the export itself, packed below one directory. Every header
in that archive comes from the commit, so the same tag packs to the same bytes.
Packagist renders the README from the repository, so it is not prepared.
A DokuWiki extension also ships the export, as a dated ZIP under its base
directory, without the release declaration, repository files and tests.
"""

import gzip
import shutil
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from releasing import (
    _ansible_sanity,
    artifacts,
    changelog,
    markdown,
    processes,
    reporting,
    version,
)
from releasing._source_export import BuildError as BuildError
from releasing._source_export import committed_config
from releasing._source_export import export as export
from releasing.config import DOKUWIKI_INFO, ReleaseConfig, is_archive_prefix
from releasing.forges import Forge, forge_for

# The name belongs to the module that writes and reads the file; it is kept
# here because a build result is where callers look for it.
MANIFEST = artifacts.MANIFEST


@dataclass(frozen=True)
class BuildResult:
    """What one build produced."""

    directory: Path
    files: tuple[Path, ...]
    manifest: Path
    revision: str
    version: str
    prepared: tuple[str, ...]
    local_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Archive:
    """The archive an exported tree is packed into, and what it must state."""

    name: str
    prefix: str
    filename: str


def local_path_sources(root: Path, config: ReleaseConfig) -> list[str]:
    """Dependencies this tree resolves from a local directory.

    A ``[tool.uv.sources]`` entry with a ``path`` records an absolute or
    relative directory in ``pyproject.toml`` and in the lockfile. Both ship in
    a source distribution, so a release built from such a tree publishes a
    path from the machine that built it. Workspace sources name no directory
    and are not reported.
    """
    found: list[str] = []
    for relative in dict.fromkeys(["pyproject.toml", *config.version_files]):
        path = root / relative
        if path.name != "pyproject.toml" or not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise BuildError(f"cannot read {relative}: {exc}") from exc
        sources = data.get("tool", {}).get("uv", {}).get("sources", {})
        if not isinstance(sources, dict):
            continue
        found.extend(
            f"{relative}: {name} = {entry['path']}"
            for name, entry in sources.items()
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
        )
    return found


def prepare_readmes(
    root: Path, config: ReleaseConfig, *, version_string: str, forge: Forge
) -> list[str]:
    """Rewrite every declared Markdown document in ``root`` for the index.

    ``root`` is an exported tree, not a checkout. Relative destinations are
    validated against it, rewritten against the forge and, where the
    declaration says so, copied over the documents of workspace members.
    Return the paths that changed.
    """
    root = root.resolve()
    tag = config.tag(version_string)
    touched: list[str] = []
    for readme in config.readmes:
        ref = readme.ref.format(version=version_string, tag=tag)
        source = _readme_path(root, readme.source_path)
        try:
            original = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise BuildError(f"cannot read {readme.source_path}: {exc}") from exc
        try:
            markdown.validate_local_files(
                original, repo_root=root, source_path=readme.source_path
            )
            prepared = markdown.prepare_markdown(
                original,
                raw_base=forge.raw_base(ref),
                ui_base=forge.blob_base(ref),
                source_path=readme.source_path,
                simplify_badges=readme.simplify_badges,
                collapse_header=readme.collapse_header,
                kroki_url=readme.kroki_url if readme.mermaid_images else None,
                strict=True,
            )
        except ValueError as exc:
            raise BuildError(f"{readme.source_path}: {exc}") from exc
        source.write_text(prepared, encoding="utf-8", newline="")
        touched.append(readme.source_path)
        for copy in readme.copies:
            target = _readme_path(root, copy)
            if not target.is_file():
                raise BuildError(f"cannot copy the prepared document over {copy}")
            target.write_text(prepared, encoding="utf-8", newline="")
            touched.append(copy)
    for path in touched:
        reporting.phase(f"Prepared {path}")
    return touched


def _readme_path(root: Path, relative: str) -> Path:
    """Resolve a document without following a link outside the exported tree."""
    try:
        path = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise BuildError(f"cannot resolve {relative}: {exc}") from exc
    if not path.is_relative_to(root):
        raise BuildError(f"{relative}: resolves outside the exported tree")
    return path


def build(
    root: Path,
    *,
    revision: str = "HEAD",
    out: Path,
    expect: str | None = None,
    allow_local_sources: bool = False,
    dry_run: bool = False,
) -> BuildResult:
    """Export, prepare, build, check and record one revision's distributions."""
    root = root.resolve()
    if out.exists():
        raise BuildError(f"output directory must not already exist: {out}")
    resolved = _resolve(root, revision)
    with tempfile.TemporaryDirectory(prefix="releasing-build-") as value:
        workspace = Path(value)
        exported = workspace / "source"
        source = workspace / "source.tar"
        export(root, resolved, exported, archive=source)
        config = committed_config(root, resolved, exported)
        if config.ecosystem == "source-repository":
            raise BuildError(
                "a source repository is released as its tag and builds no "
                "artifact; there is nothing to build"
            )
        local = local_path_sources(exported, config)
        if local and not allow_local_sources:
            raise BuildError(
                "this revision resolves dependencies from local directories, so "
                "its artifacts would publish a path from this machine:\n  "
                + "\n  ".join(local)
                + "\nReplace them with published requirements. Pass "
                "--allow-local-sources to build anyway, for a throwaway build "
                "that must never be uploaded."
            )
        found = version.check(exported, config, expect=expect)
        _check_changelog(exported, config, found)
        reporting.phase(f"Found {found} in the export")
        sanity = None
        if config.ecosystem == "ansible-collection":
            sanity = _ansible_sanity.run(root, resolved, workspace, dry_run=dry_run)
        archive = None
        prepared: list[str] = []
        if config.ecosystem == "composer":
            archive = _composer_archive(exported, config, found)
            reporting.phase(
                "Skipped preparing the README: Packagist renders it from the repository"
            )
        elif config.ecosystem == "dokuwiki":
            archive = _dokuwiki_archive(root, resolved, config, found)
        else:
            prepared = prepare_readmes(
                exported, config, version_string=found, forge=forge_for(config)
            )
        staged = workspace / "artifacts"
        staged.mkdir()
        if archive is None:
            files = _build_artifacts(exported, config, staged, dry_run=dry_run)
        else:
            files = _build_archive(
                root, resolved, source, config, archive, staged, dry_run=dry_run
            )
        produced: tuple[Path, ...] = ()
        if dry_run:
            reporting.phase(
                "Skipped checking the files and recording their digests: "
                "a dry run builds nothing"
            )
        else:
            inspected = [artifacts.inspect(path) for path in files]
            names = (
                tuple(version.project_names(exported, config).values())
                if archive is None
                else (archive.name,)
            )
            reporting.phase(f"Checking {len(files)} built file(s)")
            problems = artifacts.check(inspected, version=found, names=names)
            if archive is not None:
                problems.extend(
                    f"{artifact.path.name}: unpacks to {artifact.prefix}/, "
                    f"not {archive.prefix}/"
                    for artifact in inspected
                    if artifact.prefix != archive.prefix
                )
            if problems:
                raise BuildError(
                    "the built distributions are not publishable:\n  "
                    + "\n  ".join(problems)
                )
            if config.ecosystem == "composer":
                files = [*files, _write_checksum(files[0])]
            manifest = artifacts.build_manifest(
                files,
                repository=config.repository,
                version=found,
                source_revision=resolved,
            )
            if sanity is not None:
                manifest = replace(
                    manifest,
                    ansible_sanity=artifacts.AnsibleSanity(
                        source_revision=resolved,
                        sessions=sanity.sessions,
                        tools=sanity.tools,
                        artifacts={e.filename: e.sha256 for e in manifest.artifacts},
                    ),
                )
                artifacts.require_ansible_sanity(manifest)
            produced = _retain(
                files, manifest, out, dokuwiki_zip=config.ecosystem == "dokuwiki"
            )
    return BuildResult(
        directory=out,
        files=produced,
        manifest=out / MANIFEST,
        revision=resolved,
        version=found,
        prepared=tuple(prepared),
        local_sources=tuple(local),
    )


def _build_artifacts(
    exported: Path, config: ReleaseConfig, staged: Path, *, dry_run: bool = False
) -> list[Path]:
    if config.ecosystem == "python":
        return _build_python(exported, staged, dry_run=dry_run)
    if config.ecosystem == "ansible-collection":
        return _build_collection(exported, staged, dry_run=dry_run)
    raise BuildError(f"the {config.ecosystem} ecosystem builds no artifacts")


def _composer_archive(exported: Path, config: ReleaseConfig, found: str) -> _Archive:
    """Name the archive after the package composer.json names at this revision.

    The directory is ``archive-prefix`` or, by default, the part of the
    package name after the slash, which Composer's naming rule keeps to one
    safe path component; the file is that directory and the release tag.
    """
    try:
        name, _ = artifacts.read_composer_json(
            _read(exported / "composer.json"), where="composer.json"
        )
    except artifacts.ArtifactError as exc:
        raise BuildError(str(exc)) from exc
    prefix = config.archive_prefix or name.partition("/")[2]
    tag = config.tag(found)
    filename = f"{prefix}-{tag}.tar.gz"
    if not is_archive_prefix(prefix) or "/" in filename or "\\" in filename:
        raise BuildError(f"{filename!r} cannot name the archive of {name} {found}")
    return _Archive(name, prefix, filename)


def _dokuwiki_archive(
    root: Path, revision: str, config: ReleaseConfig, found: str
) -> _Archive:
    """Keep every version site in the commit, even the optional VERSION file."""
    committed = processes.git(
        root, "ls-tree", "--name-only", revision, "--", *DOKUWIKI_INFO, "VERSION"
    )
    for site in committed.splitlines():
        if site not in config.version_files:
            raise BuildError(f"{site}: DokuWiki version files cannot be export-ignored")
    (base,) = version.project_names(config.root, config).values()
    return _Archive(base, base, artifacts.dokuwiki_filename(config.name, found))


def _build_archive(
    root: Path,
    revision: str,
    source: Path,
    config: ReleaseConfig,
    archive: _Archive,
    staged: Path,
    *,
    dry_run: bool = False,
) -> list[Path]:
    """Pack the tar ``git archive`` wrote for ``revision`` into the release archive."""
    if dry_run:
        reporting.phase(
            f"Would pack {revision[:12]} below {archive.prefix}/ into "
            f"{archive.filename}"
        )
        return []
    # git archive dates every member by the committer, so the archive does too.
    mtime = int(
        processes.git(
            root, "log", "-1", "--no-show-signature", "--format=%ct", revision
        ).strip()
    )
    target = staged / archive.filename
    if config.ecosystem == "dokuwiki":
        _pack_zip(source, target, archive.prefix, mtime, config.source.name)
    else:
        _pack(source, target, prefix=archive.prefix, revision=revision, mtime=mtime)
    reporting.phase(
        f"Built {archive.filename} from {revision[:12]} below {archive.prefix}/"
    )
    return [target]


def _pack_zip(
    source: Path, target: Path, base: str, mtime: int, declaration: str
) -> None:
    """Pack a DokuWiki extension in Git order with fixed modes and UTC times.

    Only the project's own development files are left out. A blanket filter
    on hidden files or nested directories could drop runtime files like
    .htaccess. Projects can exclude other paths with export-ignore.
    """
    excluded = {
        declaration,
        ".circleci",
        ".editorconfig",
        ".gitattributes",
        ".github",
        ".gitignore",
        ".gitlab",
        ".gitlab-ci.yml",
        ".gitmodules",
        ".travis.yml",
        "_test",
        "phpunit.xml",
        "phpunit.xml.dist",
        "tests",
    }
    # ZIP records only the years 1980 to 2107.
    stamp = datetime.fromtimestamp(mtime, UTC)
    if not 1980 <= stamp.year <= 2107:
        raise BuildError(f"{target.name}: commit date outside the ZIP date range")
    date_time = stamp.timetuple()[:6]
    try:
        with (
            tarfile.open(source, mode="r:") as exported,
            zipfile.ZipFile(target, "x") as packed,
        ):
            for member in exported:
                if member.name.partition("/")[0] in excluded:
                    continue
                if member.isdir():
                    continue  # ZIP paths create their own parent directories.
                if not member.isfile():
                    raise BuildError(f"{member.name}: expected a regular file")
                info = zipfile.ZipInfo(f"{base}/{member.name}", date_time)
                info.create_system = 3  # Unix file modes on every platform.
                info.external_attr = (
                    0o100755 if member.mode & 0o100 else 0o100644
                ) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                info.file_size = member.size
                stream = exported.extractfile(member)
                if stream is None:
                    raise BuildError(f"cannot read {member.name} from the export")
                with stream, packed.open(info, "w") as output:
                    shutil.copyfileobj(stream, output)
    except (OSError, tarfile.TarError, zipfile.LargeZipFile) as exc:
        raise BuildError(f"cannot write {target.name}: {exc}") from exc


def _pack(
    source: Path, target: Path, *, prefix: str, revision: str, mtime: int
) -> None:
    """Write the members of an exported tar below ``prefix`` into a ``.tar.gz``.

    No header in it comes from this machine or its Git configuration: members
    keep the order git archive wrote them in, every header carries the commit
    time, owner root with id 0 and the modes git archive writes by default, and
    a global header records the commit as git archive's does. The gzip header
    names no file and carries the commit time. The same revision therefore
    packs to the same bytes, given the same zlib.
    """
    try:
        with (
            tarfile.open(source, mode="r:") as exported,
            target.open("xb") as raw,
            gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=mtime
            ) as compressed,
            tarfile.open(
                fileobj=compressed,
                mode="w",
                format=tarfile.PAX_FORMAT,
                pax_headers={"comment": revision},
            ) as packed,
        ):
            packed.addfile(_header(prefix, mtime=mtime))
            for member in exported:
                name = f"{prefix}/{member.name}"
                if member.isdir():
                    packed.addfile(_header(name, mtime=mtime))
                elif member.isfile():
                    packed.addfile(
                        _header(
                            name,
                            mtime=mtime,
                            size=member.size,
                            executable=bool(member.mode & 0o100),
                        ),
                        exported.extractfile(member),
                    )
                else:
                    raise BuildError(
                        f"{member.name}: a Composer archive holds regular files and "
                        "directories only, not links or special files"
                    )
    except (OSError, tarfile.TarError) as exc:
        raise BuildError(f"cannot write {target.name}: {exc}") from exc


def _header(
    name: str, *, mtime: int, size: int | None = None, executable: bool = False
) -> tarfile.TarInfo:
    """A member header that depends on nothing but its arguments.

    ``size`` None makes a directory. The modes are those git archive writes
    with its default ``tar.umask`` of 0002, whatever the configuration says.
    """
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE if size is None else tarfile.REGTYPE
    info.size = size or 0
    info.mode = 0o775 if size is None or executable else 0o664
    info.mtime = mtime
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    return info


def _write_checksum(archive: Path) -> Path:
    """Write ``ARCHIVE.sha256`` beside the archive, as ``sha256sum`` would."""
    checksum = archive.with_name(archive.name + artifacts.CHECKSUM_SUFFIX)
    try:
        checksum.write_bytes(artifacts.checksum_text(archive).encode("utf-8"))
    except OSError as exc:
        raise BuildError(f"cannot write {checksum.name}: {exc}") from exc
    return checksum


def _build_python(exported: Path, staged: Path, *, dry_run: bool = False) -> list[Path]:
    uv = str(processes.executable("uv"))
    if _is_workspace_root(exported):
        # A virtual workspace root is not a distribution; its members are. uv
        # builds each member's source distribution and its wheel from that.
        argv = [uv, "build", "--all-packages", "--out-dir", str(staged)]
        if dry_run:
            reporting.command(argv, cwd=exported, executed=False)
            return []
        processes.run(argv, cwd=exported, echo=True)
        return _distributions(staged)
    if dry_run:
        # The wheel is built from the source distribution, which does not exist
        # yet, so only the first command can be shown with its real arguments.
        reporting.command(
            [uv, "build", "--sdist", "--out-dir", str(staged), str(exported)],
            executed=False,
        )
        reporting.command(
            [
                uv,
                "build",
                "--wheel",
                "--out-dir",
                str(staged),
                "<the source distribution>",
            ],
            executed=False,
        )
        return []
    processes.run(
        [uv, "build", "--sdist", "--out-dir", str(staged), str(exported)], echo=True
    )
    sdist = _one(staged, "*.tar.gz")
    # The wheel comes from the source distribution, so what is published is what
    # a consumer installing from source would get.
    processes.run(
        [uv, "build", "--wheel", "--out-dir", str(staged), str(sdist)], echo=True
    )
    return _distributions(staged)


def _is_workspace_root(exported: Path) -> bool:
    """Whether the project is a uv workspace root that declares no distribution."""
    try:
        data = tomllib.loads((exported / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise BuildError(f"cannot read pyproject.toml: {exc}") from exc
    workspace = data.get("tool", {}).get("uv", {}).get("workspace")
    return "project" not in data and isinstance(workspace, dict)


def _build_collection(
    exported: Path, staged: Path, *, dry_run: bool = False
) -> list[Path]:
    galaxy = str(processes.executable("ansible-galaxy"))
    argv = [galaxy, "collection", "build", "--output-path", str(staged), str(exported)]
    if dry_run:
        reporting.command(argv, executed=False)
        return []
    processes.run(argv, echo=True)
    return _distributions(staged)


def _distributions(staged: Path) -> list[Path]:
    """The distributions in a build directory; build tools also drop other files."""
    found = sorted(
        path
        for path in staged.iterdir()
        if path.is_file() and (path.suffix == ".whl" or path.name.endswith(".tar.gz"))
    )
    if not found:
        raise BuildError(f"no distributions were produced in {staged}")
    return found


def _retain(
    files: Sequence[Path],
    manifest: artifacts.Manifest,
    out: Path,
    *,
    dokuwiki_zip: bool,
) -> tuple[Path, ...]:
    staging = Path(tempfile.mkdtemp(prefix=f".{out.name}.releasing-", dir=out.parent))
    try:
        for path in files:
            shutil.copyfile(path, staging / path.name)
            (staging / path.name).chmod(0o644)
        (staging / MANIFEST).write_text(
            artifacts.dump_manifest(manifest), encoding="utf-8"
        )
        problems = artifacts.verify_manifest(
            manifest, staging, dokuwiki_zip=dokuwiki_zip
        )
        if problems:
            raise BuildError(
                "retained files differ from the manifest:\n  " + "\n  ".join(problems)
            )
        staging.rename(out)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise BuildError(
            f"cannot retain the built distributions at {out}: {exc}"
        ) from exc
    except BuildError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return tuple(sorted(out / path.name for path in files))


def _check_changelog(exported: Path, config: ReleaseConfig, found: str) -> None:
    if config.changelog_format == "antsibull":
        text = _read(exported / config.changelog_path)
        if not changelog.antsibull_has_release(text, found):
            raise BuildError(f"{config.changelog_path} has no release {found}")
        return
    problems = changelog.check(
        _read(exported / config.changelog),
        forge=forge_for(config),
        tag_format=config.tag_format,
        version=found,
        date_based=config.ecosystem == "dokuwiki",
    )
    if problems:
        raise BuildError(f"{config.changelog}:\n  " + "\n  ".join(problems))


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise BuildError(f"cannot read {path.name}: {exc}") from exc


def _resolve(root: Path, revision: str) -> str:
    if not processes.is_checkout(root):
        raise BuildError(f"not a Git checkout: {root}")
    resolved = processes.git(
        root, "rev-parse", "--verify", f"{revision}^{{commit}}"
    ).strip()
    if len(resolved) != 40 or not all(char in "0123456789abcdef" for char in resolved):
        raise BuildError(f"cannot resolve revision {revision}")
    return resolved


def _one(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise BuildError(f"expected exactly one {pattern}, found {len(matches)}")
    return matches[0]
