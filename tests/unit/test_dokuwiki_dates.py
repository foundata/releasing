# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

from datetime import date
from pathlib import Path

import pytest

from releasing import changelog, dokuwiki, version
from releasing.config import ReleaseConfig, load_release_config
from releasing.forges import forge_for

PENDING = "# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- A bug.\n"
INFO = (
    "base     mnml-blog\r\ndesc     Last updated 2024-02-29.\r\ndate\t 2024-02-29  \r\n"
)
REPOSITORY = "foundata/dokuwiki-template-mnml-blog"


def extension(root: Path, *, plugin: bool = False) -> ReleaseConfig:
    (root / ".releasing.toml").write_text(
        f'repository = "{REPOSITORY}"\necosystem = "dokuwiki"\n', encoding="utf-8"
    )
    (root / "CHANGELOG.md").write_text(PENDING, encoding="utf-8")
    info = "plugin.info.txt" if plugin else "template.info.txt"
    (root / info).write_bytes(INFO.encode())
    if not plugin:
        (root / "VERSION").write_bytes(b"2024-02-29")
    return load_release_config(root)


@pytest.mark.parametrize(
    "bad",
    ["20230228", "2024-W09-4", "2024-2-29", "2023-02-29", "2024-02-29 ", "1.0.0"],
)
def test_calendar_versions_require_iso_dates(bad: str) -> None:
    assert not version.is_version(bad, date_based=True)
    assert version.is_version("2024-02-29", date_based=True)
    assert not version.is_version("2024-02-29")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("date 2024-02-29", "missing base"),
        ("base example", "missing date"),
        (INFO + "date", "duplicate date"),
        (INFO + "base example", "duplicate base"),
        ("base example\ndate 2023-02-29", "date must be YYYY-MM-DD"),
        ("base example\ndate", "date must be YYYY-MM-DD"),
        ("base ../demo\ndate 2024-02-29", "single extension directory"),
        ("base example\ndate 2024-02-29 extra", "date must be YYYY-MM-DD"),
    ],
)
def test_descriptor_requires_one_base_and_date(text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        dokuwiki.parse_info(text)


@pytest.mark.parametrize("text", ["", "2024-02-29\n\n", "2024-02-31", "v2024-02-29"])
def test_version_file_requires_one_date(text: str) -> None:
    with pytest.raises(ValueError, match="one YYYY-MM-DD line"):
        dokuwiki.parse_version(text)


def test_plugin_bump_does_not_add_a_version_file(tmp_path: Path) -> None:
    config = extension(tmp_path, plugin=True)
    assert version.find_sites(tmp_path, config) == [
        version.Site("plugin.info.txt", 3, "2024-02-29")
    ]
    assert version.project_names(tmp_path, config) == {"plugin.info.txt": "mnml-blog"}
    version.bump(tmp_path, config, "2025-01-01")
    assert version.check(tmp_path, config, tags_on_head=["2025-01-01"]) == "2025-01-01"
    with pytest.raises(version.VersionError, match="tag 2025-01-01"):
        version.check(tmp_path, config, tags_on_head=["v2025-01-01"])
    assert not (tmp_path / "VERSION").exists()


def test_bump_preserves_layout_and_only_rewrites_date_sites(tmp_path: Path) -> None:
    config = extension(tmp_path)
    assert version.check(tmp_path, config) == "2024-02-29"
    info = tmp_path / "template.info.txt"
    other = tmp_path / "VERSION"
    planned = version.bump(tmp_path, config, "2024-03-01", dry_run=True)
    assert info.read_bytes() == INFO.encode()
    assert other.read_bytes() == b"2024-02-29"
    assert version.bump(tmp_path, config, "2024-03-01") == planned
    assert info.read_bytes() == INFO.replace("\t 2024-02-29", "\t 2024-03-01").encode()
    assert other.read_bytes() == b"2024-03-01"


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("2023-02-29", "YYYY-MM-DD"),
        ("1.0.0", "YYYY-MM-DD"),
        ("2024-02-29", "already state"),
        ("2024-02-28", "not newer"),
    ],
)
def test_bump_requires_a_later_date(tmp_path: Path, target: str, error: str) -> None:
    config = extension(tmp_path)
    with pytest.raises(version.VersionError, match=error):
        version.bump(tmp_path, config, target)
    assert version.check(tmp_path, config) == "2024-02-29"


def test_inconsistent_dates_or_bad_descriptor_block_the_bump(tmp_path: Path) -> None:
    config = extension(tmp_path)
    (tmp_path / "VERSION").write_bytes(b"2024-03-03\r\n")
    with pytest.raises(version.VersionError, match="version sites disagree"):
        version.bump(tmp_path, config, "2024-04-04")
    assert (tmp_path / "template.info.txt").read_bytes() == INFO.encode()
    (tmp_path / "template.info.txt").write_bytes(b"base demo\n")
    with pytest.raises(
        version.VersionError, match=r"template\.info\.txt: missing date"
    ):
        version.bump(tmp_path, config, "2024-04-04")
    with pytest.raises(
        version.VersionError, match=r"template\.info\.txt: missing date"
    ):
        version.project_names(tmp_path, config)
    assert (tmp_path / "VERSION").read_bytes() == b"2024-03-03\r\n"


def test_date_heading_and_bare_tag_links_survive_two_releases(tmp_path: Path) -> None:
    config = extension(tmp_path)
    forge = forge_for(config)
    first = changelog.release(
        PENDING,
        "2024-02-29",
        forge=forge,
        tag_format=config.tag_format,
        date_based=True,
    )
    second = changelog.release(
        first.replace(changelog.PLACEHOLDER, "- Another fix."),
        "2025-01-02",
        forge=forge,
        tag_format=config.tag_format,
        date_based=True,
        when=date(2025, 1, 2),
    )
    assert "## [2025-01-02]\n" in second
    assert changelog.show(second, "2024-02-29") == "### Fixed\n\n- A bug.\n"
    assert changelog.show(second, "2025-01-02") == "- Another fix.\n"
    assert changelog.latest_release(second, date_based=True) == "2025-01-02"
    assert second.endswith(
        f"[unreleased]: https://github.com/{REPOSITORY}/compare/2025-01-02...HEAD\n"
        f"[2025-01-02]: https://github.com/{REPOSITORY}/releases/tag/2025-01-02\n"
        f"[2024-02-29]: https://github.com/{REPOSITORY}/releases/tag/2024-02-29\n"
    )
    assert (
        changelog.check(
            second,
            forge=forge,
            tag_format=config.tag_format,
            version="2025-01-02",
            date_based=True,
            today=date(2025, 1, 1),
        )
        == []
    )
    assert changelog.check(second, forge=forge, tag_format=config.tag_format)


@pytest.mark.parametrize(
    ("target", "when", "error"),
    [
        ("2025-02-29", None, "YYYY-MM-DD"),
        ("2024-02-29", None, "already exists"),
        ("2024-02-28", None, "not newer"),
        ("2024-03-02", date(2024, 3, 1), "must match version"),
    ],
)
def test_changelog_requires_one_newer_date(
    tmp_path: Path, target: str, when: date | None, error: str
) -> None:
    config = extension(tmp_path)
    forge = forge_for(config)
    first = changelog.release(
        PENDING,
        "2024-02-29",
        forge=forge,
        tag_format=config.tag_format,
        date_based=True,
    )
    with pytest.raises(changelog.ChangelogError, match=error):
        changelog.release(
            first.replace(changelog.PLACEHOLDER, "- Another fix."),
            target,
            forge=forge,
            tag_format=config.tag_format,
            date_based=True,
            when=when,
        )


def test_changelog_rejects_repeated_date_and_out_of_order_sections(
    tmp_path: Path,
) -> None:
    issues = changelog.check(
        PENDING + "## [2024-02-29] - 2024-02-29\n\n## [2025-01-01]\n",
        forge=forge_for(extension(tmp_path)),
        tag_format="{version}",
        date_based=True,
    )
    assert any("omit the separate release date" in issue for issue in issues)
    assert any("newest first" in issue for issue in issues)
