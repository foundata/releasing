# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import re
from pathlib import Path

import pytest

from releasing.config import load_release_config
from releasing.version import (
    Site,
    VersionError,
    bump,
    check,
    find_sites,
    is_version,
    locked_versions,
)

PYPROJECT = '[project]\nname = "example"\nversion = "1.2.3"\n'
INIT = '"""Example."""\n\n__version__ = "1.2.3"\n'
LOCK = (
    'version = 1\n\n[[package]]\nname = "example"\nversion = "1.2.3"\n'
    'source = { editable = "." }\n'
)
DATA = '{\n  "productVersion": "1.2.3",\n  "x": 1\n}\n'
GUI = (
    "[project]\r\nname = 'gui'\r\nversion = '1.2.3'\r\n"
    "dependencies = ['example >= 1.2.3 , <2']\r\n"
)
# A top-level version among nested ones, after a string whose brackets between
# escaped quotes, and whose escaped final backslash, must not move the depth.
COMPOSER_NESTED = """{
    "description": "A \\"]\\" or \\"}\\" ends nothing, nor does \\\\",
    "name": "foundata/example",
    "version": "v2.2.1",
    "repositories": [
        {
            "type": "package",
            "package": {
                "name": "vendor/asset",
                "version": "1.0.0"
            }
        }
    ],
    "require": {
        "php": "^7.3 || ^8.0",
        "version": "v9.9.9"
    },
    "extra": {
        "version": "v2.2.1"
    }
}
"""
# Shaped like Composer's vendor/composer/installed.json: every version nested.
INSTALLED = """{
    "packages": [
        {
            "name": "vendor/one",
            "version": "v1.0.0",
            "type": "library"
        },
        {
            "name": "vendor/two",
            "version": "2.0.0"
        }
    ],
    "dev": true
}
"""


def project(
    tmp_path: Path, declaration: str = "", files: dict[str, str] | None = None
) -> Path:
    (tmp_path / "README.md").write_text("# Example\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        PYPROJECT
        + '\n[tool.releasing]\nrepository = "foundata/example"\n'
        + declaration,
        encoding="utf-8",
    )
    for name, content in (files or {}).items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
    return tmp_path


@pytest.mark.parametrize(
    "value", ["1.0.0", "10.20.30", "1.0.0rc1", "1.0.0.dev0", "1.0.0-rc.1", "2.0.0a1"]
)
def test_accepted_versions(value: str) -> None:
    assert is_version(value)


@pytest.mark.parametrize("value", ["1.0", "v1.0.0", "1.0.0.0", "latest", "1.0.0 "])
def test_rejected_versions(value: str) -> None:
    assert not is_version(value)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('version = "1.2.3"', "1.2.3"),
        ("version = '1.2.3'", "1.2.3"),
        ('__version__ = "1.2.3"', "1.2.3"),
        ('VERSION = "1.2.3"', "1.2.3"),
        ('  "productVersion": "1.2.3",', "1.2.3"),
        ('version: "1.2.3"', "1.2.3"),
        ("version: 1.2.3", "1.2.3"),
        ("version = 1.2.3   ", "1.2.3"),
    ],
)
def test_site_spellings(tmp_path: Path, line: str, expected: str) -> None:
    root = project(
        tmp_path,
        'version-files = ["SITE"]\n',
        {"SITE": f"# heading\n{line}\ntrailer\n"},
    )
    assert find_sites(root, load_release_config(root)) == [Site("SITE", 2, expected)]


@pytest.mark.parametrize(
    "content",
    [
        "no version here\n",
        'version = "1.2.3"\nversion = "1.2.3"\n',
        'version = "1.2.3" # comment\n',
        'version = "one.two.three"\n',
        'the version = "1.2.3"\n',
    ],
)
def test_files_without_exactly_one_site_are_errors(
    tmp_path: Path, content: str
) -> None:
    root = project(tmp_path, 'version-files = ["SITE"]\n', {"SITE": content})
    with pytest.raises(VersionError, match="expected exactly one version line"):
        find_sites(root, load_release_config(root))


@pytest.mark.parametrize(
    "line",
    [
        "readonly VERSION='1.2.3'",
        'readonly VERSION="1.2.3"',
        "readonly VERSION=1.2.3",
        "readonly\tVERSION='1.2.3'",
        "  readonly VERSION='1.2.3'",
        "readonly version='1.2.3'",
        "export VERSION='1.2.3'",
        "declare VERSION='1.2.3'",
        "declare -r VERSION='1.2.3'",
        "declare -rx VERSION='1.2.3'",
        "declare -r -x VERSION='1.2.3'",
        "declare -gr VERSION='1.2.3'",
        "typeset -r VERSION='1.2.3'",
        "typeset -x VERSION='1.2.3'",
    ],
)
def test_shell_declarations_are_sites_that_bump_in_place(
    tmp_path: Path, line: str
) -> None:
    content = f'#!/usr/bin/env bash\n{line}\nmain "$@"\n'
    root = project(tmp_path, 'version-files = ["tool.sh"]\n', {"tool.sh": content})
    config = load_release_config(root)
    assert find_sites(root, config) == [Site("tool.sh", 2, "1.2.3")]
    assert check(root, config) == "1.2.3"
    bump(root, config, "2.0.0")
    assert (root / "tool.sh").read_bytes() == content.replace("1.2.3", "2.0.0").encode()
    assert find_sites(root, config) == [Site("tool.sh", 2, "2.0.0")]


@pytest.mark.parametrize(
    "line",
    [
        "local VERSION='1.2.3'",
        "local -r VERSION='1.2.3'",
        "declare -i VERSION='1.2.3'",
        "declare -a VERSION='1.2.3'",
        "declare -u VERSION='1.2.3'",
        "declare +x VERSION='1.2.3'",
        "declare -- VERSION='1.2.3'",
        "typeset -l VERSION='1.2.3'",
        "export -n VERSION='1.2.3'",
        "readonly -a VERSION='1.2.3'",
        "readonly export VERSION='1.2.3'",
        "alias VERSION='1.2.3'",
        "env VERSION='1.2.3'",
        "Readonly VERSION='1.2.3'",
        "readonlyVERSION='1.2.3'",
        "readonly VERSION",
        "readonly VERSION=",
        'readonly VERSION="${RELEASE}"',
        "readonly VERSION='1.2.3' # comment",
        "readonly VERSION='1.2.3';",
    ],
)
def test_other_shell_words_and_valueless_declarations_are_not_sites(
    tmp_path: Path, line: str
) -> None:
    root = project(
        tmp_path, 'version-files = ["tool.sh"]\n', {"tool.sh": f"#!/bin/sh\n{line}\n"}
    )
    with pytest.raises(VersionError, match=r"tool\.sh: expected exactly one version"):
        find_sites(root, load_release_config(root))


def test_a_declaration_bump_keeps_crlf_line_endings(tmp_path: Path) -> None:
    content = "#!/bin/sh\r\nreadonly VERSION='1.2.3'\r\nexit 0\r\n"
    root = project(tmp_path, 'version-files = ["tool.sh"]\n', {"tool.sh": content})
    config = load_release_config(root)
    assert find_sites(root, config) == [Site("tool.sh", 2, "1.2.3")]
    bump(root, config, "2.0.0")
    assert (root / "tool.sh").read_bytes() == (
        b"#!/bin/sh\r\nreadonly VERSION='2.0.0'\r\nexit 0\r\n"
    )


# A plain site wins whatever declarations stand beside it, so a file that had
# one site before declarations counted keeps it and bumps to the same bytes.
@pytest.mark.parametrize(
    ("content", "line", "bumped"),
    [
        ("VERSION='1.2.3'\n", 1, "VERSION='2.0.0'\n"),
        (
            "VERSION='1.2.3'\nexport VERSION='1.2.3'\n",
            1,
            "VERSION='2.0.0'\nexport VERSION='1.2.3'\n",
        ),
        (
            "readonly VERSION='0.9.0'\nVERSION='1.2.3'\n",
            2,
            "readonly VERSION='0.9.0'\nVERSION='2.0.0'\n",
        ),
        (
            "VERSION='1.2.3'\nreadonly VERSION\n",
            1,
            "VERSION='2.0.0'\nreadonly VERSION\n",
        ),
    ],
)
def test_a_plain_site_takes_precedence_over_declarations(
    tmp_path: Path, content: str, line: int, bumped: str
) -> None:
    root = project(tmp_path, 'version-files = ["tool.sh"]\n', {"tool.sh": content})
    config = load_release_config(root)
    assert find_sites(root, config) == [Site("tool.sh", line, "1.2.3")]
    bump(root, config, "2.0.0")
    assert (root / "tool.sh").read_bytes() == bumped.encode()


@pytest.mark.parametrize(
    ("content", "found"),
    [
        ("readonly VERSION='1.2.3'\nexport VERSION='1.2.3'\n", 2),
        ("VERSION='1.2.3'\nVERSION='1.2.3'\nreadonly VERSION='1.2.3'\n", 2),
        ("readonly VERSION\n", 0),
    ],
)
def test_files_without_exactly_one_site_stay_errors(
    tmp_path: Path, content: str, found: int
) -> None:
    root = project(tmp_path, 'version-files = ["tool.sh"]\n', {"tool.sh": content})
    with pytest.raises(
        VersionError,
        match=rf"tool\.sh: expected exactly one version line, found {found}$",
    ):
        bump(root, load_release_config(root), "2.0.0")
    assert (root / "tool.sh").read_bytes() == content.encode()


@pytest.mark.parametrize(
    ("content", "line"),
    [
        (
            '{\n    "name": "foundata/example",\n    "version": "v2.2.1",\n'
            '    "type": "roundcube-plugin"\n}\n',
            3,
        ),
        ('{\n    "name": "foundata/example",\n    "version": "2.2.1"\n}\n', 3),
        ('{\r\n\t"version" : "v2.2.1",\r\n\t"name": "foundata/example"\r\n}\r\n', 2),
        ('{\n  "description": "One\u2028two",\n  "version": "v2.2.1"\n}\n', 4),
        (COMPOSER_NESTED, 4),
    ],
)
def test_a_top_level_json_version_is_a_site_that_bumps_in_place(
    tmp_path: Path, content: str, line: int
) -> None:
    root = project(
        tmp_path, 'version-files = ["composer.json"]\n', {"composer.json": content}
    )
    config = load_release_config(root)
    assert find_sites(root, config) == [Site("composer.json", line, "2.2.1")]
    assert check(root, config, expect="2.2.1", tags_on_head=["v2.2.1"]) == "2.2.1"
    edits = bump(root, config, "2.3.0")
    lines = content.splitlines(keepends=True)
    lines[line - 1] = lines[line - 1].replace("2.2.1", "2.3.0")
    assert (root / "composer.json").read_bytes() == "".join(lines).encode()
    assert [edit.file for edit in edits] == ["composer.json"]
    assert find_sites(root, config) == [Site("composer.json", line, "2.3.0")]


def test_a_json_site_is_compared_without_its_v(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'version-files = ["pyproject.toml", "composer.json"]\n',
        {"composer.json": '{\n  "version": "v1.2.3"\n}\n'},
    )
    config = load_release_config(root)
    assert check(root, config, tags_on_head=["v1.2.3"]) == "1.2.3"
    (root / "composer.json").write_text(
        '{\n  "version": "v1.2.4"\n}\n', encoding="utf-8"
    )
    with pytest.raises(VersionError) as excinfo:
        check(root, config)
    message = str(excinfo.value)
    assert "pyproject.toml:3: 1.2.3" in message
    assert "composer.json:2: 1.2.4" in message


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("installed.json", INSTALLED),
        ("composer.json", '[\n  {\n    "version": "1.2.3"\n  }\n]\n'),
        ("composer.json", '{\n  "extra": {\n    "version": "v1.2.3"\n  }\n}\n'),
        ("composer.json", '{"name": "x", "version": "v1.2.3"}\n'),
        ("composer.json", '{\n  "version": "v1.2.3", "name": "x"\n}\n'),
        ("composer.json", '{\n  "version": "dev-main"\n}\n'),
        ("composer.json", '{\n  "version": "V1.2.3"\n}\n'),
        ("composer.json", '{\n  "version": "vv1.2.3"\n}\n'),
        ("composer.json", '{\n  "version": v1.2.3\n}\n'),
        ("composer.json", "{\n  'version': 'v1.2.3'\n}\n"),
        ("composer.lock", '{\n  "version": "v1.2.3"\n}\n'),
        ("SITE", '"version": "1.2.3"\n'),
    ],
)
def test_nested_or_misspelled_json_keys_are_not_sites(
    tmp_path: Path, name: str, content: str
) -> None:
    root = project(tmp_path, f'version-files = ["{name}"]\n', {name: content})
    with pytest.raises(
        VersionError,
        match=rf"^{re.escape(name)}: expected exactly one version line, found 0$",
    ):
        find_sites(root, load_release_config(root))


@pytest.mark.parametrize(
    "line",
    [
        'version = "v1.2.3"',
        "__version__ = 'v1.2.3'",
        "VERSION=v1.2.3",
        '  "productVersion": "v1.2.3",',
        "readonly VERSION='v1.2.3'",
        'version: "v1.2.3"',
    ],
)
@pytest.mark.parametrize("name", ["SITE", "data.json"])
def test_only_the_json_key_may_carry_a_v(tmp_path: Path, line: str, name: str) -> None:
    root = project(tmp_path, f'version-files = ["{name}"]\n', {name: f"{line}\n"})
    with pytest.raises(VersionError, match="expected exactly one version line"):
        find_sites(root, load_release_config(root))


@pytest.mark.parametrize(
    "content",
    [
        '{\n  "version": "v1.2.3",\n  "version": "v1.2.3"\n}\n',
        '{\n  "version": "v1.2.3",\n  "name": "x", "version": "v2.0.0"\n}\n',
    ],
)
def test_a_json_file_that_repeats_the_top_level_key_is_refused(
    tmp_path: Path, content: str
) -> None:
    root = project(
        tmp_path, 'version-files = ["composer.json"]\n', {"composer.json": content}
    )
    with pytest.raises(
        VersionError,
        match=r'^composer\.json: the top-level object states "version" 2 times$',
    ):
        bump(root, load_release_config(root), "3.0.0")
    assert (root / "composer.json").read_bytes() == content.encode()


def test_a_json_file_that_does_not_parse_is_refused_with_the_others(
    tmp_path: Path,
) -> None:
    root = project(
        tmp_path,
        'version-files = ["composer.json", "SITE"]\n',
        {"composer.json": '{\n  "version": "v1.2.3",\n}\n', "SITE": "none\n"},
    )
    with pytest.raises(VersionError) as excinfo:
        find_sites(root, load_release_config(root))
    first, second = str(excinfo.value).splitlines()
    assert first.startswith("cannot read composer.json: ")
    assert second == "SITE: expected exactly one version line, found 0"


# Before the JSON key counted, a JSON file's site was its other line; it stays
# so, and a bump leaves the key alone.
def test_another_site_in_a_json_file_takes_precedence_over_the_key(
    tmp_path: Path,
) -> None:
    content = '{\n  "version": "v9.9.9",\n  "productVersion": "1.2.3"\n}\n'
    root = project(tmp_path, 'version-files = ["data.json"]\n', {"data.json": content})
    config = load_release_config(root)
    assert find_sites(root, config) == [Site("data.json", 3, "1.2.3")]
    bump(root, config, "2.0.0")
    assert (root / "data.json").read_bytes() == content.replace(
        "1.2.3", "2.0.0"
    ).encode()


def test_check_returns_the_agreed_version(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'version-files = ["pyproject.toml", "src/example/__init__.py"]\n',
        {"src/example/__init__.py": INIT, "uv.lock": LOCK},
    )
    config = load_release_config(root)
    assert check(root, config) == "1.2.3"
    assert check(root, config, expect="1.2.3") == "1.2.3"
    assert check(root, config, tags_on_head=["v1.2.3", "x"]) == "1.2.3"


def test_check_reports_every_disagreement(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'version-files = ["pyproject.toml", "src/example/__init__.py"]\n',
        {"src/example/__init__.py": INIT.replace("1.2.3", "1.2.4")},
    )
    with pytest.raises(VersionError) as excinfo:
        check(root, load_release_config(root))
    message = str(excinfo.value)
    assert "version sites disagree" in message
    assert "pyproject.toml:3: 1.2.3" in message
    assert "src/example/__init__.py:3: 1.2.4" in message


def test_check_compares_expectation_lockfile_and_tag(tmp_path: Path) -> None:
    root = project(tmp_path, files={"uv.lock": LOCK.replace("1.2.3", "1.2.2")})
    with pytest.raises(VersionError) as excinfo:
        check(root, load_release_config(root), expect="9.9.9", tags_on_head=["v1.0.0"])
    message = str(excinfo.value)
    assert "expected 9.9.9, sites state 1.2.3" in message
    assert "uv.lock records example 1.2.2" in message
    assert "tag v1.2.3 does not point at the current revision" in message
    assert locked_versions(root) == {"example": "1.2.2"}
    assert locked_versions(tmp_path / "nowhere") == {}


def test_check_verifies_lockstep_pin_bound(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'dependency-pins = [{ file = "gui/pyproject.toml", name = "example" }]\n',
        {"gui/pyproject.toml": 'dependencies = ["example>=1.2.2,<2"]\n'},
    )
    with pytest.raises(VersionError, match=r"lower bound is 1\.2\.2, expected 1\.2\.3"):
        check(root, load_release_config(root))


def test_bump_rewrites_sites_and_pins_preserving_layout(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'version-files = ["pyproject.toml", "src/example/__init__.py", '
        '"gui/pyproject.toml", "data.json"]\n'
        'dependency-pins = [{ file = "gui/pyproject.toml", name = "example" }]\n',
        {"src/example/__init__.py": INIT, "gui/pyproject.toml": GUI, "data.json": DATA},
    )
    edits = bump(root, load_release_config(root), "2.0.0")
    assert sorted(edit.file for edit in edits) == [
        "data.json",
        "gui/pyproject.toml",
        "pyproject.toml",
        "src/example/__init__.py",
    ]
    assert (root / "gui" / "pyproject.toml").read_bytes() == (
        b"[project]\r\nname = 'gui'\r\nversion = '2.0.0'\r\n"
        b"dependencies = ['example >= 2.0.0 , <2']\r\n"
    )
    assert (root / "data.json").read_text(encoding="utf-8") == DATA.replace(
        "1.2.3", "2.0.0"
    )
    assert (root / "src" / "example" / "__init__.py").read_text(
        encoding="utf-8"
    ) == INIT.replace("1.2.3", "2.0.0")
    assert check(root, load_release_config(root)) == "2.0.0"


def test_bump_refuses_bad_or_unchanged_versions_without_writing(tmp_path: Path) -> None:
    root = project(tmp_path)
    with pytest.raises(VersionError, match="not a version"):
        bump(root, load_release_config(root), "two")
    with pytest.raises(VersionError, match=r"already state 1\.2\.3"):
        bump(root, load_release_config(root), "1.2.3")
    assert (root / "pyproject.toml").read_text(encoding="utf-8").startswith(PYPROJECT)
