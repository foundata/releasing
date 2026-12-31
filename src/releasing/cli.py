# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-line entry point: one subcommand per release step."""

import argparse
import difflib
import io
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast
from urllib.parse import quote

from releasing import (
    __version__,
    antsibull,
    artifacts,
    attribution,
    build,
    changelog,
    config,
    forge_api,
    forge_release,
    forges,
    markdown,
    processes,
    publish,
    push,
    quay,
    reporting,
    requirements,
    status,
    tag,
    verify,
    version,
)

Runner = Callable[[argparse.Namespace], int]


def _ref(value: str) -> str:
    if (
        not value
        or any(char.isspace() or char in "~^:?*[\\" for char in value)
        or ".." in value
        or "@{" in value
        or value.endswith(("/", ".", ".lock"))
        or any(part.startswith(".") or not part for part in value.split("/"))
    ):
        raise ValueError("invalid branch or ref")
    return quote(value, safe="/-._~")


def _url_bases(args: argparse.Namespace) -> tuple[str, str]:
    if args.output is not None and not _named_repository(args):
        raise ValueError("out-of-place output requires -o and -r, or both -a and -u")
    return _link_bases(args)


def _named_repository(args: argparse.Namespace) -> bool:
    """Whether the forge repository is named, not guessed from directory names."""
    return bool((args.org and args.repo) or (args.raw_base and args.ui_base))


def _link_bases(args: argparse.Namespace) -> tuple[str, str]:
    if args.raw_base and args.ui_base:
        return markdown.url_base(args.raw_base), markdown.url_base(args.ui_base)
    org = args.org or Path.cwd().parent.name
    repo = args.repo or Path.cwd().name
    if not org or not repo or any(char in org + repo for char in "/\\?#"):
        raise ValueError(
            "organization and repository must be single URL path components"
        )
    if args.ref is not None:
        if not args.ref.startswith(("refs/heads/", "refs/tags/")) and not re.fullmatch(
            r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", args.ref
        ):
            raise ValueError(
                "--ref requires refs/heads/NAME, refs/tags/NAME, or a full commit SHA"
            )
        ui_ref = raw_ref = _ref(args.ref)
    else:
        ui_ref = _ref(args.branch if args.branch is not None else "main")
        raw_ref = "refs/heads/" + ui_ref
    project = quote(org, safe="") + "/" + quote(repo, safe="")
    return (
        markdown.url_base(
            args.raw_base or f"https://raw.githubusercontent.com/{project}/{raw_ref}"
        ),
        markdown.url_base(
            args.ui_base or f"https://github.com/{project}/blob/{ui_ref}"
        ),
    )


def _write(path: Path, data: bytes, mode: int) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _show_diff(path: Path, target: Path, original: str, result: str) -> None:
    if original == result:
        print(f"Unchanged: {path}", file=sys.stderr)
        return
    # Display all input line endings as LF, without changing the actual output.
    for line in difflib.unified_diff(
        markdown.display_lines(original),
        markdown.display_lines(result),
        fromfile=str(path),
        tofile=str(target),
    ):
        reporting.detail(line)
        if not line.endswith("\n"):
            reporting.detail("\n\\ No newline at end of file\n")


def _add_markdown_prepare(parser: argparse.ArgumentParser) -> None:
    ref = parser.add_mutually_exclusive_group()
    ref.add_argument("-b", "--branch", help="branch name (default: main)")
    ref.add_argument("--ref", help="qualified branch/tag ref or full commit SHA")
    parser.add_argument(
        "-o", "--org", help="organization (in-place default: parent directory name)"
    )
    parser.add_argument(
        "-r", "--repo", help="repository (in-place default: directory name)"
    )
    parser.add_argument("-a", "--raw-base", help="absolute URL base for images")
    parser.add_argument("-u", "--ui-base", help="absolute URL base for links")
    parser.add_argument(
        "--source-path", help="repository-relative input path (default: README.md)"
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        help="also check relative destinations exist inside this local directory",
    )
    parser.add_argument(
        "-s",
        "--simplify",
        action="store_true",
        help="collapse project header and linked Markdown images",
    )
    parser.add_argument(
        "--simplify-badges",
        action="store_true",
        help="replace inline linked Markdown images with text links",
    )
    parser.add_argument(
        "--collapse-header",
        action="store_true",
        help="collapse only the project-readme-header div",
    )
    parser.add_argument(
        "--strip-html",
        action="store_true",
        help="remove comments, <br> and empty anchors; refuse other raw HTML",
    )
    parser.add_argument(
        "--absolute-anchors",
        action="store_true",
        help="point in-page #anchor links at the document under the link base",
    )
    parser.add_argument(
        "--kroki-url",
        metavar="URL",
        help="replace Mermaid code blocks with images from this Kroki service",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="fail on unresolved paths or unsupported resource attributes",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and show a diff on stderr without writing any files",
    )
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--output", metavar="PATH", help="write one output file; - means stdout"
    )
    output.add_argument(
        "--stdout",
        action="store_const",
        const="-",
        dest="output",
        help="write one transformed input to stdout",
    )
    output.add_argument(
        "--in-place", action="store_true", help="replace input files (the default)"
    )
    parser.add_argument(
        "files", nargs="+", type=Path, help="UTF-8 Markdown input files"
    )
    parser.set_defaults(run=_run_markdown_prepare, parser=parser)


@dataclass(frozen=True)
class _Document:
    """One input file, what it becomes, and where that is written."""

    source: Path
    target: Path
    original: str
    result: str
    mode: int


def _prepare_document(
    path: Path, args: argparse.Namespace, *, raw_base: str, ui_base: str
) -> _Document:
    """Read and transform one input, and settle where its output may go."""
    if not path.is_file():
        raise ValueError(f"{path}: input must be a regular file")
    if args.output is None and path.is_symlink():
        raise ValueError(f"{path}: in-place input must not be a symbolic link")
    original = path.read_bytes()
    if original.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"{path}: UTF-8 byte-order marks are unsupported")
    text = original.decode("utf-8")
    source_path = args.source_path or "README.md"
    try:
        if args.repo_root is not None:
            markdown.validate_local_files(
                text, repo_root=args.repo_root, source_path=source_path
            )
        result = markdown.prepare_markdown(
            text,
            raw_base=raw_base,
            ui_base=ui_base,
            source_path=source_path,
            simplify=args.simplify,
            simplify_badges=args.simplify_badges,
            collapse_header=args.collapse_header,
            strip_html=args.strip_html,
            absolute_anchors=args.absolute_anchors,
            kroki_url=args.kroki_url,
            strict=args.strict,
        )
    except ValueError as exc:
        raise ValueError(f"{path}:{exc}") from exc
    target = path if args.output is None else Path(args.output)
    if args.output not in (None, "-"):
        _check_output(path, target)
    mode = stat.S_IMODE(
        (target if target.exists() and args.output != "-" else path).stat().st_mode
    )
    return _Document(
        source=path, target=target, original=text, result=result, mode=mode
    )


def _check_output(path: Path, target: Path) -> None:
    """Refuse an output that would replace the input or is not a regular file."""
    if (
        target.is_symlink()
        or target.resolve() == path.resolve()
        or (target.exists() and target.samefile(path))
    ):
        raise ValueError(
            "output must be a separate regular file, not the input or a symbolic link"
        )
    if target.exists() and not target.is_file():
        raise ValueError("output must be a regular file")
    if not target.parent.is_dir():
        raise ValueError(f"output parent must be a directory: {target.parent}")


def _emit(document: _Document, args: argparse.Namespace) -> None:
    """Write, print or keep one prepared document, as the flags ask."""
    if args.dry_run:
        _show_diff(document.source, document.target, document.original, document.result)
    elif args.output == "-":
        sys.stdout.buffer.write(document.result.encode("utf-8"))
        sys.stdout.buffer.flush()
    elif args.output is not None or document.result != document.original:
        _write(document.target, document.result.encode("utf-8"), document.mode)
        if args.output is None:
            _show_diff(
                document.source, document.target, document.original, document.result
            )
    elif args.output is None:
        reporting.phase(f"Kept {document.source} unchanged")


def _run_markdown_prepare(args: argparse.Namespace) -> int:
    parser = cast(argparse.ArgumentParser, args.parser)
    if args.dry_run and args.output == "-":
        parser.error("--dry-run cannot be combined with --stdout or --output -")
    if len(args.files) != 1 and (
        args.output is not None or args.source_path is not None
    ):
        parser.error("--output, --stdout and --source-path require exactly one input")
    try:
        raw_base, ui_base = _url_bases(args)
        # Finish validation for the whole batch before replacing any input.
        prepared = [
            _prepare_document(path, args, raw_base=raw_base, ui_base=ui_base)
            for path in args.files
        ]
        for document in prepared:
            _emit(document, args)
    except (OSError, UnicodeError, ValueError) as exc:
        reporting.error(str(exc))
        return 1
    return 0


def _requirement_prefix(value: str) -> str:
    try:
        return requirements.validate_prefix(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_requirements(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="requirement_command", required=True)
    for name, help_text in (
        ("check", "validate requirement identifiers"),
        ("assign", "assign identifiers to new requirements"),
        ("list", "print the validated requirement inventory as JSON"),
        ("unlabeled", "list unlabelled items in normative sections for review"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("guide", type=Path, help="UTF-8 Markdown guide")
        command.add_argument(
            "--prefix",
            required=True,
            type=_requirement_prefix,
            help="uppercase identifier prefix, such as IG",
        )
        if name == "assign":
            _add_dry_run(command, "show a diff without writing the guide")
        command.set_defaults(run=_run_requirements)


def _run_requirements(args: argparse.Namespace) -> int:
    path = cast(Path, args.guide)
    operation = cast(str, args.requirement_command)
    try:
        if not path.is_file():
            raise ValueError("input must be a regular file")
        if operation == "assign" and path.is_symlink():
            raise ValueError("in-place input must not be a symbolic link")
        source = path.read_bytes().decode("utf-8")
        guide = requirements.parse(source)
        if operation == "unlabeled":
            for item in guide.items:
                if not item.excluded and item.identifier is None:
                    print(f"{item.line}: [{item.section}] {item.text[:100]}")
            return 0
        if operation == "assign":
            result = requirements.assign(guide, prefix=args.prefix)
            if result == source:
                reporting.phase(f"Kept {path} unchanged")
            elif args.dry_run:
                _show_diff(path, path, source, result)
            else:
                _write(path, result.encode("utf-8"), stat.S_IMODE(path.stat().st_mode))
                _show_diff(path, path, source, result)
            return 0
        errors = requirements.check(guide, prefix=args.prefix)
        if errors:
            for error in errors:
                reporting.error(f"{path}:{error.line}: {error.message}")
            return 1
        if operation == "list":
            json.dump(
                requirements.listing(guide, prefix=args.prefix, name=path.name),
                sys.stdout,
                indent=2,
                ensure_ascii=False,
            )
            print()
        else:
            active = sum(item.identifier is not None for item in guide.items)
            print(
                f"{path.name}: {active} requirement identifier(s), {len(guide.retired)} retired"
            )
    except (OSError, UnicodeError, ValueError) as exc:
        reporting.error(f"{path}: {exc}")
        return 1
    return 0


def _run_config_check(args: argparse.Namespace) -> int:
    try:
        loaded = config.load_release_config(cast(Path, args.project))
    except config.ConfigError as exc:
        reporting.error(str(exc))
        return 1
    print(f"{loaded.source.relative_to(loaded.root)}: valid release declaration")
    print(f"repository: {loaded.repository} ({loaded.forge})")
    print(f"ecosystem: {loaded.ecosystem}, index: {loaded.index}")
    print(f"version files: {', '.join(loaded.version_files) or 'none'}")
    print(f"changelog: {loaded.changelog}")
    example = "YYYY-MM-DD" if loaded.ecosystem == "dokuwiki" else "X.Y.Z"
    print(f"tag: {loaded.tag(example)}")
    print(
        "dependency pins: "
        + (
            ", ".join(f"{pin.name} in {pin.file}" for pin in loaded.dependency_pins)
            or "none"
        )
    )
    print(f"allowed attribution: {', '.join(loaded.allowed_attribution) or 'none'}")
    print(f"contact: {loaded.contact or 'none'}")
    if loaded.ecosystem == "composer":
        print(
            "archive prefix: "
            + (loaded.archive_prefix or "the name after the slash in composer.json")
        )
    for readme in loaded.readmes:
        diagrams = (
            f", Mermaid images from {readme.kroki_url}"
            if readme.mermaid_images
            else ", Mermaid as code"
        )
        print(f"readme: {readme.source_path} -> {readme.ref}{diagrams}")
    return 0


# A read-only query must not hang the command line on an unresponsive
# repository; it is short and local.
_QUERY_TIMEOUT = 30.0


def _load_config(args: argparse.Namespace) -> config.ReleaseConfig:
    loaded = config.load_release_config(cast(Path, args.project))
    requested = getattr(args, "version", None)
    if (
        loaded.ecosystem == "dokuwiki"
        and requested is not None
        and not version.is_version(requested, date_based=True)
        and not (args.run is _run_changelog_show and requested.lower() == "unreleased")
    ):
        raise ValueError(
            f"expected a DokuWiki release date (YYYY-MM-DD): {requested!r}"
        )
    return loaded


def _git(root: Path, *arguments: str) -> str | None:
    """Run a read-only Git query in ``root``; None when it is not a checkout."""
    if not (root / ".git").exists():
        return None
    return processes.git(root, *arguments, timeout=_QUERY_TIMEOUT)


def _run_version_check(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        tags = _git(loaded.root, "tag", "--points-at", "HEAD")
        found = _stated_version(
            loaded,
            expect=args.expect,
            tags_on_head=None if tags is None else tags.split(),
        )
        _check_changelog(loaded, found)
    except (
        config.ConfigError,
        version.VersionError,
        changelog.ChangelogError,
        ValueError,
    ) as exc:
        reporting.error(str(exc))
        return 1
    print(found)
    return 0


def _run_version_bump(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        if not loaded.version_files:
            raise ValueError(
                "this project declares no version sites; its version is the "
                f"latest release in {loaded.changelog_path} and the tag. Run "
                "`release changelog release X.Y.Z` to move it"
            )
        touched = [*loaded.version_files, *(pin.file for pin in loaded.dependency_pins)]
        changed = _git(loaded.root, "status", "--porcelain", "--", *touched)
        if changed and not args.force:
            raise ValueError(
                "uncommitted changes in version files; commit or stash them, "
                "or pass --force:\n" + changed.rstrip()
            )
        edits = version.bump(loaded.root, loaded, args.version, dry_run=args.dry_run)
        for edit in edits:
            reporting.detail(
                "".join(
                    difflib.unified_diff(
                        edit.before.splitlines(keepends=True),
                        edit.after.splitlines(keepends=True),
                        fromfile=f"a/{edit.file}",
                        tofile=f"b/{edit.file}",
                    )
                )
            )
        if (
            loaded.ecosystem != "dokuwiki"
            and (loaded.root / "uv.lock").is_file()
            and not args.no_lock
        ):
            if args.dry_run:
                reporting.command(["uv", "lock"], executed=False)
                return 0
            processes.run(
                [str(processes.executable("uv")), "lock"],
                cwd=loaded.root,
                stream=True,
                echo=True,
            )
    except (config.ConfigError, version.VersionError, ValueError) as exc:
        reporting.error(str(exc))
        return 1
    except processes.ProcessError as exc:
        reporting.error(f"uv lock failed: {exc}")
        return 1
    return 0


def _read(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            return stream.read()
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc


def _check_changelog(loaded: config.ReleaseConfig, found: str | None) -> None:
    """Check the project's changelog, whichever format it is kept in."""
    if loaded.changelog_format == "antsibull":
        if found is None:
            raise ValueError(
                "antsibull-changelog owns this changelog; pass --version to "
                "check that a release is recorded"
            )
        text = _read(loaded.root / loaded.changelog_path)
        if not changelog.antsibull_has_release(text, found):
            raise changelog.ChangelogError(
                f"{loaded.changelog_path} has no release {found}; "
                "run antsibull-changelog release"
            )
        return
    problems = changelog.check(
        _read(loaded.root / loaded.changelog),
        forge=forges.forge_for(loaded),
        tag_format=loaded.tag_format,
        date_based=loaded.ecosystem == "dokuwiki",
        version=found,
    )
    if problems:
        raise changelog.ChangelogError(f"{loaded.changelog}:\n" + "\n".join(problems))


def _stated_version(
    loaded: config.ReleaseConfig,
    *,
    expect: str | None = None,
    tags_on_head: Sequence[str] | None = None,
) -> str:
    """The version the project states: in its sites, or without any, its changelog.

    A source repository has no version site. Its version is the newest
    released section of the changelog and the tag that names it, so that
    section is what ``expect`` is compared with and what the lockfile, pin and
    tag checks then run against.
    """
    if loaded.version_files:
        return version.check(
            loaded.root, loaded, expect=expect, tags_on_head=tags_on_head
        )
    if loaded.changelog_format == "antsibull":
        raise ValueError(
            "the project declares no version sites and antsibull-changelog owns "
            "its changelog; pass the version"
        )
    latest = changelog.latest_release(_read(loaded.root / loaded.changelog))
    if latest is None:
        raise version.VersionError(
            f"{loaded.changelog} records no release yet; a project without "
            "version sites states its version there"
        )
    if expect is not None and latest != expect:
        raise version.VersionError(
            f"expected {expect}, the latest release in {loaded.changelog} is {latest}"
        )
    return version.check(loaded.root, loaded, expect=latest, tags_on_head=tags_on_head)


def _run_changelog_check(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        _check_changelog(loaded, args.version)
    except (config.ConfigError, changelog.ChangelogError, ValueError) as exc:
        reporting.error(str(exc))
        return 1
    reporting.phase(f"Checked {loaded.changelog_path}")
    return 0


def _run_changelog_show(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        body = (
            antsibull.notes(loaded.root, args.version)
            if loaded.changelog_format == "antsibull"
            else changelog.show(_read(loaded.root / loaded.changelog), args.version)
        )
    except (config.ConfigError, changelog.ChangelogError, ValueError) as exc:
        reporting.error(str(exc))
        return 1
    sys.stdout.write(body)
    return 0


def _run_changelog_release(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        when = date.fromisoformat(args.date) if args.date else None
        if loaded.changelog_format == "antsibull":
            command = [
                str(processes.executable("antsibull-changelog")),
                "release",
                "--version",
                args.version,
            ]
            if when is not None:
                command += ["--date", when.isoformat()]
            if args.dry_run:
                reporting.command(command, cwd=loaded.root, executed=False)
                return 0
            processes.run(command, cwd=loaded.root, stream=True, echo=True)
            return 0
        path = loaded.root / loaded.changelog
        result = changelog.release(
            _read(path),
            args.version,
            forge=forges.forge_for(loaded),
            tag_format=loaded.tag_format,
            date_based=loaded.ecosystem == "dokuwiki",
            when=when,
            placeholder=args.placeholder,
        )
        if args.dry_run:
            reporting.detail(
                "".join(
                    difflib.unified_diff(
                        _read(path).splitlines(keepends=True),
                        result.splitlines(keepends=True),
                        fromfile=f"a/{loaded.changelog}",
                        tofile=f"b/{loaded.changelog}",
                    )
                )
            )
            reporting.phase(f"Would write {loaded.changelog}")
            return 0
        _write(path, result.encode("utf-8"), stat.S_IMODE(path.stat().st_mode))
    except (config.ConfigError, changelog.ChangelogError, ValueError) as exc:
        reporting.error(str(exc))
        return 1
    except processes.ProcessError as exc:
        reporting.error(f"changelog release failed: {exc}")
        return 1
    reporting.phase(f"Released {args.version} in {loaded.changelog}")
    return 0


def _expected_version(
    args: argparse.Namespace,
) -> tuple[config.ReleaseConfig | None, str]:
    """The version artifacts must carry: --version, else the project's sites."""
    if args.version is not None:
        date_based = all(path.suffix == ".zip" for path in args.files)
        if not version.is_version(args.version, date_based=date_based):
            raise ValueError(f"not a version: {args.version!r}")
        return None, args.version
    loaded = _load_config(args)
    return loaded, _stated_version(loaded)


def _run_artifacts_check(args: argparse.Namespace) -> int:
    try:
        loaded, expected = _expected_version(args)
        inspected = [artifacts.inspect(path) for path in args.files]
        names = (
            ()
            if loaded is None
            else tuple(
                name for name in version.project_names(loaded.root, loaded).values()
            )
        )
        problems = artifacts.check(inspected, version=expected, names=names)
    except (
        config.ConfigError,
        version.VersionError,
        artifacts.ArtifactError,
        ValueError,
    ) as exc:
        reporting.error(str(exc))
        return 1
    if problems:
        reporting.error("artifacts are not publishable:", problems=problems)
        return 1
    for artifact in inspected:
        print(
            f"{artifact.path.name}: {artifact.kind} {artifact.name} {artifact.version}"
        )
    return 0


def _run_artifacts_manifest(args: argparse.Namespace) -> int:
    try:
        loaded, expected = _expected_version(args)
        inspected = [artifacts.inspect(path) for path in args.files]
        problems = artifacts.check(inspected, version=expected)
        if problems:
            raise ValueError(
                "artifacts are not publishable:\n  " + "\n  ".join(problems)
            )
        manifest = artifacts.build_manifest(
            list(args.files),
            repository=args.repository or (loaded.repository if loaded else ""),
            version=expected,
            source_revision=args.revision,
        )
        text = artifacts.dump_manifest(manifest)
        if args.out is None:
            sys.stdout.write(text)
        else:
            target = cast(Path, args.out)
            if target.exists():
                raise ValueError(f"manifest must not already exist: {target}")
            if args.dry_run:
                reporting.detail(text)
                reporting.phase(f"Would write {target}")
                return 0
            _write(target, text.encode("utf-8"), 0o644)
            reporting.phase(
                f"Recorded {len(manifest.artifacts)} artifact(s) in {target}"
            )
    except (
        config.ConfigError,
        version.VersionError,
        artifacts.ArtifactError,
        OSError,
        ValueError,
    ) as exc:
        reporting.error(str(exc))
        return 1
    return 0


def _run_artifacts_verify(args: argparse.Namespace) -> int:
    try:
        manifest_path = cast(Path, args.manifest)
        manifest = artifacts.load_manifest(manifest_path)
        directory = cast("Path | None", args.directory) or manifest_path.parent
        dokuwiki_zip = version.is_version(manifest.version, date_based=True) and any(
            entry.filename.endswith(".zip") for entry in manifest.artifacts
        )
        problems = artifacts.verify_manifest(
            manifest, directory, dokuwiki_zip=dokuwiki_zip
        )
    except (artifacts.ArtifactError, OSError) as exc:
        reporting.error(str(exc))
        return 1
    if problems:
        reporting.error("files differ from the manifest:", problems=problems)
        return 1
    reporting.phase(f"Matched {len(manifest.artifacts)} artifact(s) to the manifest")
    return 0


def _run_build(args: argparse.Namespace) -> int:
    try:
        result = build.build(
            cast(Path, args.project),
            revision=args.revision,
            out=cast(Path, args.out),
            expect=args.expect,
            allow_local_sources=args.allow_local_sources,
            dry_run=args.dry_run,
        )
    except (
        config.ConfigError,
        version.VersionError,
        changelog.ChangelogError,
        artifacts.ArtifactError,
        build.BuildError,
        processes.ProcessError,
        ValueError,
    ) as exc:
        reporting.error(str(exc))
        return 1
    for source in result.local_sources:
        reporting.warning(
            f"built with a local dependency source ({source}); "
            "these artifacts must never be uploaded"
        )
    if args.dry_run:
        reporting.phase(
            f"Would build {result.version} from {result.revision[:12]} "
            f"into {result.directory}"
        )
        return 0
    reporting.phase(
        f"Built {result.version} from {result.revision[:12]} in {result.directory}"
    )
    for path in result.files:
        print(path)
    print(result.manifest)
    return 0


_RELEASE_ERRORS = (
    attribution.AttributionError,
    config.ConfigError,
    version.VersionError,
    changelog.ChangelogError,
    artifacts.ArtifactError,
    build.BuildError,
    tag.TagError,
    push.PushError,
    publish.PublishError,
    forge_release.ForgeReleaseError,
    antsibull.AntsibullError,
    verify.VerificationError,
    forge_api.ForgeError,
    processes.ProcessError,
    ValueError,
)


def _run_tag_create(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        if _stops_for_attribution(args, loaded, args.revision):
            return 1
        created = tag.create(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            revision=args.revision,
            dry_run=args.dry_run,
            manifest=(
                None
                if args.manifest is None
                else artifacts.load_manifest(cast(Path, args.manifest))
            ),
            offline=args.offline,
            remote=_remote(args, loaded),
        )
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    print(created)
    return 0


def _run_tag_check(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        problems = tag.check(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            revision=args.revision,
            offline=args.offline,
            remote=_remote(args, loaded),
        )
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    if problems:
        reporting.error("the release tag is not usable:", problems=problems)
        return 1
    reporting.phase(f"Checked {loaded.tag(args.version)}")
    return 0


def _run_tag_delete(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        deleted = tag.delete(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            remote=None if args.local else _remote(args, loaded),
            offline=args.offline,
            dry_run=args.dry_run,
        )
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    what = "Would delete" if args.dry_run else "Deleted"
    reporting.phase(f"{what} {loaded.tag(args.version)} ({', '.join(deleted)})")
    return 0


def _run_verify(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        forge = forges.forge_for(loaded)
        if loaded.ecosystem == "dokuwiki":
            if args.manifest is None:
                raise ValueError(
                    "DokuWiki verification requires the ZIP build manifest"
                )
            print(
                verify.check_dokuwiki(
                    loaded,
                    forge,
                    cast(Path, args.manifest),
                    version=args.version,
                    remote=_remote(args, loaded),
                )
            )
            return 0
        if loaded.index == "none":
            # The tag is the release: nothing was uploaded, so the questions
            # are whether the remote has that tag and the forge calls it latest.
            if args.manifest is not None:
                raise ValueError(
                    "this project publishes no artifact; verify takes no "
                    "manifest here, name the version with --version instead"
                )
            found = args.version or _stated_version(loaded)
            remote = _remote(args, loaded)
            revision = tag.check_published(
                loaded.root, loaded, forge, found, remote=remote
            )
            reporting.phase(
                f"Verified {remote} has {loaded.tag(found)} at {revision[:12]}"
            )
        elif loaded.index == "packagist":
            found = _verify_packagist(args, loaded, forge)
        else:
            if args.manifest is None:
                raise ValueError(
                    f"verify needs the manifest release build wrote, to compare "
                    f"it with what {loaded.index} serves"
                )
            manifest = artifacts.load_manifest(cast(Path, args.manifest))
            found = manifest.version or args.version
            if args.version is not None and found != args.version:
                raise ValueError(f"the manifest records {found}, not {args.version}")
            verify.check_distribution(
                manifest,
                index=loaded.index,
                version=found,
                distribution=args.distribution,
                install=not args.no_install,
                contact=loaded.contact,
            )
        verify.check_latest(forge, loaded.tag(found))
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    return 0


def _verify_packagist(
    args: argparse.Namespace, loaded: config.ReleaseConfig, forge: forges.Forge
) -> str:
    """Verify that Packagist lists the pushed tag's commit; return the version.

    Packagist reads the repository, so the tag is what it must agree with. A
    manifest is optional and names the version; the revision it records must
    then be the tag's too, and the forge release, which serves the archive
    built from it, must carry exactly its files.
    """
    manifest = (
        None
        if args.manifest is None
        else artifacts.load_manifest(cast(Path, args.manifest))
    )
    recorded = "" if manifest is None else manifest.version
    if args.version is not None and recorded and recorded != args.version:
        raise ValueError(f"the manifest records {recorded}, not {args.version}")
    found = recorded or args.version or _stated_version(loaded)
    tag_name = loaded.tag(found)
    remote = _remote(args, loaded)
    revision = tag.check_published(loaded.root, loaded, forge, found, remote=remote)
    reporting.phase(f"Verified {remote} has {tag_name} at {revision[:12]}")
    built = None if manifest is None else manifest.source_revision
    if built is not None and built != revision:
        raise verify.VerificationError(
            f"the artifacts were built from {built[:12]}, but {tag_name} names "
            f"{revision[:12]}"
        )
    verify.check_packagist(loaded.root, revision, found, contact=loaded.contact)
    if manifest is not None:
        verify.check_forge_assets(
            forge,
            tag_name,
            manifest,
            manifest_sha256=artifacts.sha256_file(cast(Path, args.manifest)),
        )
    return found


def _run_status(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        manifest = (
            None
            if args.manifest is None
            else artifacts.load_manifest(cast(Path, args.manifest))
        )
        report = status.collect(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            manifest=manifest,
            remote=_remote(args, loaded),
            offline=args.offline,
            wait_for_forge=not args.no_wait,
            manifest_sha256=(
                None
                if args.manifest is None
                else artifacts.sha256_file(cast(Path, args.manifest))
            ),
        )
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    width = max(len(step.name) for step in report.steps)
    for step in report.steps:
        print(f"{step.state:<8} {step.name:<{width}}  {step.detail}")
    if report.complete:
        print(f"{report.tag}: released")
        return 0
    if report.broken:
        print(f"{report.tag}: needs attention, not continuation")
    else:
        print(f"{report.tag}: incomplete")
    return 1


def _run_push(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        prepared = push.plan(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            remote=_remote(args, loaded),
        )
        if _stops_for_attribution(args, loaded, prepared.branch, walk=True):
            return 1
        sent = push.execute(loaded.root, prepared, dry_run=args.dry_run)
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    what = "Would push" if args.dry_run else "Pushed"
    for reference in sent:
        reporting.phase(f"{what} {reference} to {prepared.remote}")
    return 0


def _run_publish(args: argparse.Namespace) -> int:
    try:
        loaded = _load_config(args)
        if loaded.ecosystem == "dokuwiki":
            raise ValueError(
                "publish the DokuWiki ZIP with release forge release-create --manifest"
            )
        manifest_path = cast(Path, args.manifest)
        manifest = artifacts.load_manifest(manifest_path)
        prepared = publish.plan(
            manifest,
            manifest_path.parent,
            index=loaded.index,
            repository_url=forges.forge_for(loaded).repository_url(),
        )
        # Also during a dry run: finding out then is the point of one.
        found = publish.credential_warning(loaded.index)
        if found is not None:
            message, hints = found
            reporting.warning(message, problems=hints)
        sent = publish.execute(prepared, dry_run=args.dry_run, contact=loaded.contact)
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    what = "Would upload" if args.dry_run else "Uploaded"
    for name in sent:
        reporting.phase(f"{what} {name}")
    published = "Would publish" if args.dry_run else "Published"
    reporting.phase(f"{published} {prepared.version} to {prepared.index}")
    return 0


def _run_forge_release_create(args: argparse.Namespace) -> int:
    try:
        loaded = config.load_release_config(cast(Path, args.project), check_files=False)
        manifest_path = None if args.manifest is None else cast(Path, args.manifest)
        manifest = (
            None if manifest_path is None else artifacts.load_manifest(manifest_path)
        )
        prepared = forge_release.plan(
            loaded.root,
            loaded,
            forges.forge_for(loaded),
            args.version,
            manifest=manifest,
            manifest_path=manifest_path,
            offline=args.offline,
        )
        if _stops_for_attribution(args, loaded, prepared.revision):
            return 1
        reported = forge_release.execute(loaded.root, prepared, dry_run=args.dry_run)
    except _RELEASE_ERRORS as exc:
        reporting.error(str(exc))
        return 1
    if args.dry_run:
        return 0
    reporting.phase(f"Created the {prepared.forge} release entry for {prepared.tag}")
    for path in prepared.assets:
        reporting.phase(f"Attached {path.name}")
    if reported:
        print(reported)
    return 0


def _run_quay_description_set(args: argparse.Namespace) -> int:
    parser = cast(argparse.ArgumentParser, args.parser)
    if args.token_file is None and not args.dry_run:
        parser.error("--token-file is required unless --dry-run is given")
    try:
        if not _named_repository(args):
            raise ValueError("name the forge repository with -o and -r, or -a and -u")
        raw_base, ui_base = _link_bases(args)
        api = quay.api_url(args.api_url)
        repositories = [
            quay.parse_repository(value, api) for value in args.repositories
        ]
        description = quay.prepare(
            cast(Path, args.project),
            ref=args.ref,
            source_path=args.source_path,
            raw_base=raw_base,
            ui_base=ui_base,
            kroki_url=None if args.no_mermaid_images else args.kroki_url,
        )
        quay.publish(
            description,
            repositories,
            api=api,
            token_file=args.token_file,
            dry_run=args.dry_run,
            contact=_declared_contact(cast(Path, args.project)),
        )
    except (
        quay.QuayError,
        build.BuildError,
        processes.ProcessError,
        ValueError,
    ) as exc:
        reporting.error(str(exc))
        return 1
    if not args.dry_run:
        for repository in repositories:
            print(repository.page_url())
    return 0


def _declared_contact(project: Path) -> str | None:
    """The ``contact`` of the project's declaration, for a command that needs none.

    Without a declaration the requests name no address. A declaration that
    does not load is reported and left out, as the command does not depend on
    it.
    """
    try:
        return config.load_release_config(project, check_files=False).contact
    except config.MissingDeclarationError:
        return None
    except config.ConfigError as exc:
        reporting.warning(f"requests carry no contact address: {exc}")
        return None


def _add_quay_description_set(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="Git repository the document is read from (default: .)",
    )
    parser.add_argument(
        "--ref",
        required=True,
        help="qualified tag or branch ref, or full commit SHA, to read and link to",
    )
    parser.add_argument("-o", "--org", help="forge organization of the repository")
    parser.add_argument("-r", "--repo", help="forge repository name")
    parser.add_argument("-a", "--raw-base", help="absolute URL base for images")
    parser.add_argument("-u", "--ui-base", help="absolute URL base for links")
    parser.add_argument(
        "--source-path",
        default="README.md",
        help="repository-relative document path (default: README.md)",
    )
    diagrams = parser.add_mutually_exclusive_group()
    diagrams.add_argument(
        "--kroki-url",
        metavar="URL",
        default=markdown.KROKI_URL,
        help="Kroki service that draws Mermaid code blocks as images "
        f"(default: {markdown.KROKI_URL})",
    )
    diagrams.add_argument(
        "--no-mermaid-images",
        action="store_true",
        help="keep Mermaid code blocks as code",
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        help="file holding a Quay API token with the repo:write scope",
    )
    parser.add_argument(
        "--api-url",
        default=quay.API_URL,
        help=f"Quay API URL (default: {quay.API_URL})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show the difference to the current descriptions without writing",
    )
    parser.add_argument(
        "repositories",
        nargs="+",
        metavar="REPOSITORY",
        help="Quay repository as HOST/NAMESPACE/NAME, e.g. quay.io/foundata/example",
    )
    parser.set_defaults(run=_run_quay_description_set, parser=parser, branch=None)


def _add_artifact_arguments(parser: argparse.ArgumentParser) -> None:
    _add_project(parser)
    parser.add_argument(
        "--version",
        metavar="VERSION",
        help="the version to expect (default: the project's version sites)",
    )
    parser.add_argument(
        "files",
        nargs="+",
        type=Path,
        help="wheels, sdists, collection tarballs, Composer archives or DokuWiki ZIPs",
    )


def _add_tag_arguments(parser: argparse.ArgumentParser) -> None:
    _add_project(parser)
    parser.add_argument("version", metavar="VERSION", help="the release version")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not ask the forge whether a release exists",
    )


def _add_remote(parser: argparse.ArgumentParser, what: str) -> None:
    """Offer to name the remote on a command that asks one about the tag."""
    parser.add_argument(
        "--remote",
        help=f"{what} (default: the branch's tracking remote, or "
        f"{processes.DEFAULT_REMOTE})",
    )


def _remote(args: argparse.Namespace, loaded: config.ReleaseConfig) -> str:
    """The remote to ask: the one named, else the one the branch tracks."""
    named = cast("str | None", getattr(args, "remote", None))
    return named or processes.remote_for(loaded.root)


def _add_dry_run(parser: argparse.ArgumentParser, what: str) -> None:
    """Offer a dry run on a command that changes something."""
    parser.add_argument(
        "--dry-run", action="store_true", help=f"report what would happen; {what}"
    )


def _add_allow_tool_attribution(parser: argparse.ArgumentParser) -> None:
    """Offer to publish commits that credit a tool as their author."""
    parser.add_argument(
        "--allow-tool-attribution",
        action="store_true",
        help="publish commits that credit a tool as their author",
    )


def _stops_for_attribution(
    args: argparse.Namespace,
    loaded: config.ReleaseConfig,
    *revisions: str,
    walk: bool = False,
) -> bool:
    """Whether publishing must stop because a commit credits a tool.

    The commits checked are the ones the command would make public and the
    remote does not have yet, which are also the ones whose message can still
    be amended for nothing.
    """
    commits = attribution.read(
        loaded.root,
        [item for item in revisions if item],
        walk=walk,
        remote=_remote(args, loaded),
    )
    found = attribution.findings(commits, allowed=loaded.allowed_attribution)
    if not found:
        reporting.phase(f"Checked {len(commits)} unpushed commit(s) for attribution")
        return False
    if args.allow_tool_attribution:
        # What was let through belongs in the record: the refusal that would
        # have named it never appeared.
        reporting.warning(
            f"publishing {len(found)} tool attribution(s); "
            "--allow-tool-attribution was given",
            problems=attribution.describe(found),
        )
        return False
    affected = len({finding.revision for finding in found})
    reporting.error(
        f"{affected} commit(s) would publish a tool attribution:",
        problems=attribution.describe(found),
        hint=(
            "Amend the message before publishing, or pass "
            "--allow-tool-attribution to publish it as it stands."
        ),
    )
    return True


def _add_quiet(parser: argparse.ArgumentParser) -> None:
    """Accept --quiet here as well as before the command.

    ``SUPPRESS`` keeps the subcommand's default out of the namespace, so
    ``release --quiet tag create`` is not overwritten by the inner parser.
    """
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print the result only, without narrating the work",
    )


def _accept_quiet_everywhere(parser: argparse.ArgumentParser) -> None:
    """Add --quiet to every command that runs something.

    Walking the tree instead of naming each subparser means a command added
    later cannot forget the flag.
    """
    pending = [parser]
    while pending:
        current = pending.pop()
        groups = [
            action
            for action in current._actions
            if isinstance(action, argparse._SubParsersAction)
        ]
        if not groups:
            if current is not parser:
                _add_quiet(current)
            continue
        for group in groups:
            pending.extend(group.choices.values())


def _add_project(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="project root holding the release declaration (default: .)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the `release` parser with every subcommand registered."""
    parser = argparse.ArgumentParser(
        prog="release", description="Prepare, check and verify software releases."
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="print the installed version of release and exit",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="print the result only, without narrating the work",
    )
    commands = parser.add_subparsers(
        dest="command", required=True, metavar="COMMAND", title="commands"
    )
    config_parser = commands.add_parser(
        "config", help="inspect the release declaration"
    )
    config_commands = config_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    config_check = config_commands.add_parser(
        "check",
        help="validate the declaration and every file it names",
        description=config.__doc__,
    )
    _add_project(config_check)
    config_check.set_defaults(run=_run_config_check)
    version_parser = commands.add_parser(
        "version", help="check or bump every declared version site"
    )
    version_commands = version_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    version_check = version_commands.add_parser(
        "check",
        help="every site, the lockfile, the pins and the tag on HEAD agree",
        description=version.__doc__,
    )
    _add_project(version_check)
    version_check.add_argument(
        "--expect", metavar="VERSION", help="the version the sites must state"
    )
    version_check.set_defaults(run=_run_version_check)
    version_bump = version_commands.add_parser(
        "bump",
        help="rewrite every site and lockstep pin, then run uv lock",
        description="Print a unified diff of every rewritten file to stderr.",
    )
    _add_project(version_bump)
    version_bump.add_argument("version", metavar="VERSION", help="the new version")
    version_bump.add_argument(
        "--force",
        action="store_true",
        help="rewrite version files that have uncommitted changes",
    )
    version_bump.add_argument(
        "--no-lock", action="store_true", help="do not run uv lock afterwards"
    )
    _add_dry_run(version_bump, "no file is written")
    version_bump.set_defaults(run=_run_version_bump)
    changelog_parser = commands.add_parser(
        "changelog", help="check, show or release Keep a Changelog sections"
    )
    changelog_commands = changelog_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    changelog_check = changelog_commands.add_parser(
        "check",
        help="sections, dates, order and link definitions are consistent",
        description=changelog.__doc__,
    )
    _add_project(changelog_check)
    changelog_check.add_argument(
        "--version", metavar="VERSION", help="also require this latest release"
    )
    changelog_check.set_defaults(run=_run_changelog_check)
    changelog_show = changelog_commands.add_parser(
        "show", help="print one version's section, for a release description"
    )
    _add_project(changelog_show)
    changelog_show.add_argument("version", metavar="VERSION", help="or Unreleased")
    changelog_show.set_defaults(run=_run_changelog_show)
    changelog_release = changelog_commands.add_parser(
        "release",
        help="turn the Unreleased entries into a dated version section",
    )
    _add_project(changelog_release)
    changelog_release.add_argument("version", metavar="VERSION", help="the version")
    _add_dry_run(changelog_release, "the changelog is not written")
    changelog_release.add_argument(
        "--date", metavar="YYYY-MM-DD", help="release date (default: today)"
    )
    changelog_release.add_argument(
        "--placeholder",
        default=changelog.PLACEHOLDER,
        help="entry for the fresh Unreleased section",
    )
    changelog_release.set_defaults(run=_run_changelog_release)
    artifacts_parser = commands.add_parser(
        "artifacts", help="inspect distributions and record their digests"
    )
    artifacts_commands = artifacts_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    artifacts_check = artifacts_commands.add_parser(
        "check",
        help="version, file names, description links, litter and unsafe members",
        description=artifacts.__doc__,
    )
    _add_artifact_arguments(artifacts_check)
    artifacts_check.set_defaults(run=_run_artifacts_check)
    artifacts_manifest = artifacts_commands.add_parser(
        "manifest", help="check the files and record their SHA-256 digests"
    )
    _add_artifact_arguments(artifacts_manifest)
    artifacts_manifest.add_argument(
        "--out",
        type=Path,
        metavar="PATH",
        help="write the manifest here (default: stdout)",
    )
    artifacts_manifest.add_argument(
        "--revision",
        metavar="SHA",
        help="the source revision the files were built from",
    )
    artifacts_manifest.add_argument(
        "--repository", metavar="OWNER/NAME", help="override the declared repository"
    )
    _add_dry_run(artifacts_manifest, "the manifest is shown, not written")
    artifacts_manifest.set_defaults(run=_run_artifacts_manifest)
    artifacts_verify = artifacts_commands.add_parser(
        "verify", help="files beside a manifest match its digests exactly"
    )
    artifacts_verify.add_argument("manifest", type=Path, help="the manifest file")
    artifacts_verify.add_argument(
        "--directory",
        type=Path,
        help="where the files are (default: beside the manifest)",
    )
    artifacts_verify.set_defaults(run=_run_artifacts_verify)
    build_command = commands.add_parser(
        "build",
        help="build distributions from an exported revision",
        description=build.__doc__,
    )
    _add_project(build_command)
    build_command.add_argument(
        "--revision",
        default="HEAD",
        metavar="REV",
        help="what to export (default: HEAD)",
    )
    build_command.add_argument(
        "--out",
        type=Path,
        required=True,
        metavar="DIR",
        help="new directory for the distributions and their manifest",
    )
    build_command.add_argument(
        "--expect", metavar="VERSION", help="the version the revision must state"
    )
    build_command.add_argument(
        "--allow-local-sources",
        action="store_true",
        help="build although a dependency resolves from a local directory",
    )
    _add_dry_run(build_command, "nothing is built and no directory is written")
    build_command.set_defaults(run=_run_build)
    tag_parser = commands.add_parser(
        "tag", help="create, check or delete a release tag"
    )
    tag_commands = tag_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    tag_create = tag_commands.add_parser(
        "create",
        help="annotated tag on a clean tree whose version sites agree",
        description=tag.__doc__,
    )
    _add_tag_arguments(tag_create)
    tag_create.add_argument(
        "--revision", default="HEAD", metavar="REV", help="what to tag (default: HEAD)"
    )
    tag_create.add_argument(
        "--manifest",
        type=Path,
        help="refuse unless the revision is the one these artifacts were built from",
    )
    _add_remote(tag_create, "the remote that must not have the tag yet")
    _add_dry_run(tag_create, "no tag is created")
    _add_allow_tool_attribution(tag_create)
    tag_create.set_defaults(run=_run_tag_create)
    tag_check = tag_commands.add_parser(
        "check", help="the tag is annotated, worded and placed as a release tag"
    )
    _add_tag_arguments(tag_check)
    tag_check.add_argument(
        "--revision", default="HEAD", metavar="REV", help="where it must point"
    )
    _add_remote(tag_check, "the remote to compare the tag with")
    tag_check.set_defaults(run=_run_tag_check)
    tag_delete = tag_commands.add_parser(
        "delete", help="delete the tag while no release exists for it"
    )
    _add_tag_arguments(tag_delete)
    tag_delete.add_argument(
        "--local", action="store_true", help="do not delete the tag on the remote"
    )
    _add_remote(tag_delete, "the remote to delete the tag from")
    _add_dry_run(tag_delete, "no tag is deleted")
    tag_delete.set_defaults(run=_run_tag_delete)
    verify_parser = commands.add_parser(
        "verify",
        help="the index serves the validated files and the forge reports the tag",
        description=verify.__doc__,
    )
    _add_project(verify_parser)
    verify_parser.add_argument(
        "manifest",
        nargs="?",
        type=Path,
        help="the manifest written by release build; optional for Packagist, "
        "none for a project that publishes no artifact",
    )
    verify_parser.add_argument(
        "--version",
        metavar="VERSION",
        help="the version the manifest must record, or the version to verify "
        "without a manifest",
    )
    _add_remote(verify_parser, "the remote that must hold the release tag")
    verify_parser.add_argument(
        "--distribution", metavar="NAME", help="which distribution to install and query"
    )
    verify_parser.add_argument(
        "--no-install", action="store_true", help="skip the isolated install"
    )
    verify_parser.set_defaults(run=_run_verify)
    status_parser = commands.add_parser(
        "status",
        help="report which steps of a release are done, pending or broken",
        description=status.__doc__,
    )
    _add_project(status_parser)
    status_parser.add_argument("version", metavar="VERSION", help="the release version")
    status_parser.add_argument(
        "--manifest",
        type=Path,
        help="the manifest written by release build, for digest comparison",
    )
    _add_remote(status_parser, "the remote to ask about the tag")
    status_parser.add_argument(
        "--offline", action="store_true", help="do not query the index or the forge"
    )
    status_parser.add_argument(
        "--no-wait",
        action="store_true",
        help="do not retry a forge release or a Packagist version that is not "
        "yet visible",
    )
    status_parser.set_defaults(run=_run_status)
    push_parser = commands.add_parser(
        "push",
        help="publish the release branch and its tag together",
        description=push.__doc__,
    )
    _add_project(push_parser)
    push_parser.add_argument("version", metavar="VERSION", help="the release version")
    _add_remote(push_parser, "where to push")
    push_parser.add_argument(
        "--dry-run", action="store_true", help="ask the remote without sending anything"
    )
    _add_allow_tool_attribution(push_parser)
    push_parser.set_defaults(run=_run_push)
    publish_parser = commands.add_parser(
        "publish",
        help="upload exactly the files a manifest names, or notify Packagist",
        description=publish.__doc__,
    )
    _add_project(publish_parser)
    publish_parser.add_argument(
        "manifest", type=Path, help="the manifest written by release build"
    )
    publish_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list the files or show the notification without sending anything",
    )
    publish_parser.set_defaults(run=_run_publish)
    forge_parser = commands.add_parser("forge", help="the forge's own release entry")
    forge_commands = forge_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    forge_create = forge_commands.add_parser(
        "release-create",
        help="create the release entry from the changelog and the manifest",
        description=forge_release.__doc__,
    )
    _add_project(forge_create)
    forge_create.add_argument("version", metavar="VERSION", help="the release version")
    forge_create.add_argument(
        "--manifest", type=Path, help="attach these validated files to the entry"
    )
    forge_create.add_argument(
        "--offline", action="store_true", help="do not ask whether a release exists"
    )
    forge_create.add_argument(
        "--dry-run", action="store_true", help="print the command without running it"
    )
    _add_allow_tool_attribution(forge_create)
    forge_create.set_defaults(run=_run_forge_release_create)
    quay_parser = commands.add_parser(
        "quay", help="publish to the Quay container registry"
    )
    quay_commands = quay_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    _add_quay_description_set(
        quay_commands.add_parser(
            "description-set",
            help="publish the README as the repositories' description",
            description=quay.__doc__,
        )
    )
    markdown_parser = commands.add_parser(
        "markdown", help="prepare Markdown and maintain requirement identifiers"
    )
    markdown_commands = markdown_parser.add_subparsers(
        dest="subcommand", required=True, metavar="SUBCOMMAND", title="subcommands"
    )
    _add_markdown_prepare(
        markdown_commands.add_parser(
            "prepare",
            help="rewrite relative destinations to absolute URLs",
            description=markdown.__doc__,
        )
    )
    _add_requirements(
        markdown_commands.add_parser(
            "requirements", help="check, assign and list stable requirement identifiers"
        )
    )
    _accept_quiet_everywhere(parser)
    return parser


def _same_bytes_everywhere() -> None:
    """Write UTF-8 with LF, whatever the platform and the locale prefer.

    A console codepage that cannot encode a character would otherwise stop a
    command mid-sentence, and a platform that ends a line with CRLF would put
    that into the record a redirected run keeps.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the non-interactive CLI; reserve stdout for generated output.

    Stdout carries the result data. Stderr carries what is being done, every
    command that changes something and every request to a forge. ``--quiet``
    drops that narration; errors are never dropped.
    """
    _same_bytes_everywhere()
    args = build_parser().parse_args(argv)
    run = cast(Runner, args.run)
    if getattr(args, "quiet", False):
        return run(args)
    root = cast("Path | None", getattr(args, "project", None))
    with reporting.to(sys.stderr, root=root):
        return run(args)
