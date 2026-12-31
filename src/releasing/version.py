# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Version sites: find, compare and rewrite every place a project states its version.

A site is one line in a declared file whose key is ``version``,
``__version__``, ``VERSION`` or ``"productVersion"``, followed by ``=`` or
``:`` and the version, optionally quoted, optionally followed by a comma. In a
shell constant such as ``readonly VERSION='1.2.3'``, the key follows
``readonly``, ``export``, ``declare`` or ``typeset``; ``declare`` and
``typeset`` may carry the options ``-r``, ``-x`` and ``-g``. ``local`` does not
count: a function's variable is not the file's version.

In a ``.json`` file, a quoted ``"version"`` key of the top-level object, as in
Composer's ``"version": "v2.2.1",``, is a site too. Only this form lets the
value start with ``v``: the version compared is the one after it, and a bump
keeps it. The same key nested deeper, as in a package entry or an ``"extra"``
block, is not a site.

DokuWiki extensions state a calendar date in their info file's ``date`` field
and, where present, on the one line of ``VERSION``.

Each declared file must contain exactly one site, so a file whose spelling
drifted is an error rather than a silent skip. A declaration counts only in a
file without a plain site, one with no such word before the key; beside a
plain site it is ignored and cannot make the file ambiguous. A JSON key counts
only in a file with neither. Nothing here runs Git or another program; the
command layer adds the tag and working-tree facts.
"""

import json
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from releasing import dokuwiki
from releasing.config import DependencyPin, ReleaseConfig

VERSION = re.compile(r"\d+\.\d+\.\d+(?:(?:-|\.)?(?:a|b|rc|alpha|beta|dev)\.?\d*)?")
# Shell declaration words before a key. declare and typeset take only options
# that keep the value a plain string; -i, -a, -l, -u or -n would change it.
_DECLARATION = r"(?:readonly|export|(?:declare|typeset)(?:[ \t]+-[grx]+)*)[ \t]+"
_SITE = re.compile(
    r"^(?P<prefix>[ \t]*(?P<declaration>" + _DECLARATION + r")?"
    r'(?:"productVersion"|__version__|VERSION|version)[ \t]*[:=][ \t]*)'
    r"(?P<quote>[\"']?)(?P<version>" + VERSION.pattern + r")(?P=quote)"
    r"(?P<suffix>,?[ \t]*)$"
)
# A quoted "version" key, a site only at the top level of a JSON file such as
# composer.json (see _json_sites). Composer accepts a leading v in the value,
# so only here may one stand before the version.
_JSON_SITE = re.compile(
    r'^[ \t]*"version"[ \t]*:[ \t]*"v?(?P<version>' + VERSION.pattern + r')",?[ \t]*$'
)


class VersionError(ValueError):
    """Version sites are missing, ambiguous or disagree."""


@dataclass(frozen=True)
class Site:
    """One version statement: file, one-based line number and the value."""

    file: str
    line: int
    version: str


def is_prerelease(value: str) -> bool:
    """Whether a version carries a pre-release suffix such as ``rc1`` or ``.dev0``."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(.*)", value)
    return bool(match and match.group(2))


def is_version(value: str, *, date_based: bool = False) -> bool:
    """Check a calendar version or, by default, X.Y.Z with optional pre-release."""
    if date_based:
        return dokuwiki.is_date(value)
    return VERSION.fullmatch(value) is not None


def find_sites(root: Path, config: ReleaseConfig) -> list[Site]:
    """Locate the single version site in every declared file.

    A shell declaration is a site only in a file without a plain one, and the
    top-level ``"version"`` key of a ``.json`` file only in a file with
    neither. Raise VersionError naming every file with no site or more than
    one, or whose JSON cannot say which key is the top-level one.
    """
    sites: list[Site] = []
    problems: list[str] = []
    for file in config.version_files:
        text = _read(root / file)
        if config.ecosystem == "dokuwiki":
            try:
                number, value = dokuwiki.version_site(file, text)
                sites.append(Site(file, number, value))
            except ValueError as exc:
                problems.append(f"{file}: {exc}")
            continue
        plain: list[Site] = []
        declared: list[Site] = []
        for number, line in enumerate(text.splitlines(), start=1):
            if (match := _SITE.match(line)) is not None:
                found = declared if match["declaration"] else plain
                found.append(Site(file, number, match["version"]))
        matches = plain or declared
        if not matches and Path(file).suffix == ".json":
            try:
                matches = _json_sites(file, text)
            except VersionError as exc:
                problems.append(str(exc))
                continue
        if len(matches) != 1:
            problems.append(
                f"{file}: expected exactly one version line, found {len(matches)}"
            )
        sites.extend(matches)
    if problems:
        raise VersionError("\n".join(problems))
    return sites


def locked_versions(root: Path) -> dict[str, str]:
    """Package versions recorded in ``uv.lock`` below ``root``, or empty without one."""
    lock = root / "uv.lock"
    if not lock.is_file():
        return {}
    try:
        data = tomllib.loads(lock.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise VersionError(f"cannot read {lock}: {exc}") from exc
    packages = data.get("package", [])
    if not isinstance(packages, list):
        raise VersionError(f"{lock}: package entries must be an array")
    versions: dict[str, str] = {}
    for entry in packages:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            versions[str(entry["name"])] = str(entry.get("version", ""))
    return versions


def project_names(root: Path, config: ReleaseConfig) -> dict[str, str]:
    """Map Python project files or a DokuWiki descriptor to distribution names."""
    if config.ecosystem == "dokuwiki" and config.version_files:
        info = config.version_files[0]
        try:
            base, _ = dokuwiki.parse_info(_read(root / info))
        except ValueError as exc:
            raise VersionError(f"{info}: {exc}") from exc
        return {info: base}
    names: dict[str, str] = {}
    for file in config.version_files:
        if Path(file).name != "pyproject.toml":
            continue
        try:
            data = tomllib.loads((root / file).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise VersionError(f"cannot read {file}: {exc}") from exc
        project = data.get("project")
        if isinstance(project, dict) and isinstance(project.get("name"), str):
            names[file] = str(project["name"])
    return names


def check(
    root: Path,
    config: ReleaseConfig,
    *,
    expect: str | None = None,
    tags_on_head: Sequence[str] | None = None,
) -> str:
    """Return the one version every site agrees on, or raise VersionError.

    ``expect`` is compared against that version. ``tags_on_head`` are the tags
    pointing at the current revision; when given and non-empty, the release tag
    for the version must be among them. The lockfile, when present, must record
    the same version for every declared project.
    """
    sites = find_sites(root, config)
    problems: list[str] = []
    versions = sorted({site.version for site in sites})
    if len(versions) > 1:
        problems.extend(f"{site.file}:{site.line}: {site.version}" for site in sites)
        problems.insert(0, "version sites disagree:")
    version = versions[0] if versions else (expect or "")
    if expect is not None and version != expect:
        problems.append(f"expected {expect}, sites state {version}")
    if version and config.ecosystem != "dokuwiki":
        locked = locked_versions(root)
        for file, name in project_names(root, config).items():
            if name in locked and locked[name] != version:
                problems.append(
                    f"uv.lock records {name} {locked[name]} but {file} states {version}; run uv lock"
                )
        for pin in config.dependency_pins:
            bound = _pin_bound(root, pin)
            if bound != version:
                problems.append(
                    f"{pin.file}: {pin.name} lower bound is {bound}, expected {version}"
                )
    if version and tags_on_head:
        tag = config.tag(version)
        if tag not in tags_on_head:
            problems.append(
                f"tag {tag} does not point at the current revision "
                f"(tags here: {', '.join(tags_on_head)})"
            )
    if problems:
        raise VersionError("\n".join(problems))
    return version


@dataclass(frozen=True)
class Edit:
    """One file rewritten by a bump, with its content before and after."""

    file: str
    before: str
    after: str


def bump(
    root: Path, config: ReleaseConfig, new_version: str, *, dry_run: bool = False
) -> list[Edit]:
    """Rewrite every site and every lockstep pin to ``new_version``; return the edits.

    The current version is taken from the sites, which must agree. Files are
    written only after every edit has been computed. Only the version itself
    is replaced, so declaration words, quoting, a ``v`` before it, spacing,
    line endings and trailing commas are preserved. The changelog and lockfile
    are not touched. ``dry_run`` computes the same edits and writes nothing.
    """
    date_based = config.ecosystem == "dokuwiki"
    if not is_version(new_version, date_based=date_based):
        if date_based:
            raise VersionError(f"expected a YYYY-MM-DD version: {new_version!r}")
        raise VersionError(f"not a version: {new_version!r}")
    old_version = check(root, config)
    if old_version == new_version:
        raise VersionError(f"sites already state {new_version}")
    if date_based and new_version < old_version:
        raise VersionError(f"{new_version} is not newer than {old_version}")
    before: dict[str, str] = {}
    after: dict[str, str] = {}

    def current(file: str) -> str:
        if file not in before:
            before[file] = after[file] = _read(root / file)
        return after[file]

    for site in find_sites(root, config):
        lines = current(site.file).splitlines(keepends=True)
        line = lines[site.line - 1]
        if date_based:
            lines[site.line - 1] = line.replace(site.version, new_version, 1)
        else:
            content = line.rstrip("\r\n")
            match = _SITE.match(content) or _JSON_SITE.match(content)
            assert match is not None
            start, end = match.span("version")
            lines[site.line - 1] = line[:start] + new_version + line[end:]
        after[site.file] = "".join(lines)
    for pin in config.dependency_pins:
        pattern = _pin_pattern(pin)
        text = current(pin.file)
        if len(pattern.findall(text)) != 1:
            raise VersionError(
                f"{pin.file}: expected exactly one {pin.name} lower bound"
            )
        after[pin.file] = pattern.sub(
            lambda m: m["prefix"] + new_version + m["suffix"], text
        )
    edits = [Edit(file, before[file], after[file]) for file in before]
    if dry_run:
        return edits
    for edit in edits:
        (root / edit.file).write_text(edit.after, encoding="utf-8", newline="")
    return edits


def _pin_pattern(pin: DependencyPin) -> re.Pattern[str]:
    return re.compile(
        r"(?P<prefix>[\"']"
        + re.escape(pin.name)
        + r"[ \t]*>=[ \t]*)(?P<version>"
        + VERSION.pattern
        + r")(?P<suffix>[ \t]*,[ \t]*<[^\"']*[\"'])"
    )


def _pin_bound(root: Path, pin: DependencyPin) -> str:
    matches = _pin_pattern(pin).findall(_read(root / pin.file))
    if len(matches) != 1:
        raise VersionError(
            f'{pin.file}: expected exactly one "{pin.name}>=X.Y.Z,<N" requirement, '
            f"found {len(matches)}"
        )
    return str(matches[0][1])


def _read(path: Path) -> str:
    try:
        # Keep line endings as they are; Path.read_text(newline=...) needs 3.13.
        with path.open(encoding="utf-8", newline="") as stream:
            return stream.read()
    except (OSError, UnicodeError) as exc:
        raise VersionError(f"cannot read {path}: {exc}") from exc


def _json_sites(file: str, text: str) -> list[Site]:
    """The quoted ``"version"`` lines of a JSON text that its top-level object holds.

    A line alone cannot tell that key from one nested in a package entry or an
    ``"extra"`` block, whatever the indentation. So the text must parse as
    JSON, and the nesting depth where a line starts decides. A top-level object
    that states the key twice is refused rather than one of them picked, even
    when the second shares a line with other keys.
    """
    candidates = [
        (number, match["version"])
        for number, line in enumerate(text.splitlines(), start=1)
        if (match := _JSON_SITE.match(line)) is not None
    ]
    if not candidates:
        return []
    try:
        # Each object becomes a tuple of its pairs: a repeated key stays
        # visible, and the top level reads apart from an array.
        data = json.loads(text, object_pairs_hook=tuple)
    except ValueError as exc:
        raise VersionError(f"cannot read {file}: {exc}") from exc
    keys = sum(key == "version" for key, _ in data) if isinstance(data, tuple) else 0
    if keys > 1:
        raise VersionError(
            f'{file}: the top-level object states "version" {keys} times'
        )
    if not keys:
        return []
    depths = _json_depths(text)
    return [
        Site(file, number, version)
        for number, version in candidates
        if depths[number - 1] == 1
    ]


def _json_depths(text: str) -> list[int]:
    """How many objects and arrays are open where each line of valid JSON starts.

    Lines break where ``str.splitlines`` breaks them, as for the site's line
    number, even at a U+2028 that JSON allows inside a string.
    """
    depths: list[int] = []
    depth = 0
    in_string = escaped = False
    for line in text.splitlines():
        depths.append(depth)
        for char in line:
            if escaped:
                escaped = False
            elif in_string:
                if char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in "{[":
                depth += 1
            elif char in "}]":
                depth -= 1
    return depths
