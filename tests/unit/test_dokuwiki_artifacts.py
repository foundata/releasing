# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import stat
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from releasing import artifacts
from releasing.artifacts import ArtifactError

DATE = "2024-02-29"
REPOSITORY = "foundata/dokuwiki-plugin-metaheaders"
FILENAME = f"dokuwiki-plugin-metaheaders-{DATE}.zip"
INFO = f"base metaheaders\ndate {DATE}\n"
DESCRIPTOR = "metaheaders/plugin.info.txt"


def archive(tmp_path: Path, **members: str) -> Path:
    path = tmp_path / FILENAME
    with zipfile.ZipFile(path, "w") as packed:
        for name, text in members.items():
            packed.writestr(name, text)
    return path


def test_dokuwiki_artifact_reports_base_and_calendar_version(tmp_path: Path) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO, "metaheaders/": ""})
    found = artifacts.inspect(path)
    assert (found.kind, found.prefix, found.name, found.version) == (
        "dokuwiki",
        "metaheaders",
        "metaheaders",
        DATE,
    )
    assert artifacts.check([found], version=DATE, names=["metaheaders"]) == []
    assert artifacts.check([found], version=DATE, names=["other"]) == [
        "no artifact for other among metaheaders"
    ]
    assert artifacts.check([found], version="2025-02-28") == [
        f"{FILENAME}: metadata version {DATE} != 2025-02-28",
        f"{FILENAME}: file name does not carry version 2025-02-28",
    ]


@pytest.mark.parametrize(
    "filename", [f"-{DATE}.zip", f"example-1{DATE}.zip", f"example-{DATE}-dev.zip"]
)
def test_dokuwiki_filename_has_a_name_and_a_final_date(
    tmp_path: Path, filename: str
) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO}).rename(tmp_path / filename)
    assert artifacts.check([artifacts.inspect(path)], version=DATE) == [
        f"{filename}: file name does not carry version {DATE}"
    ]


@pytest.mark.parametrize(
    "members,error",
    [
        ({"plugin.info.txt": INFO}, "expected one"),
        ({DESCRIPTOR: INFO, "metaheaders/template.info.txt": INFO}, "expected one"),
        ({"other/plugin.info.txt": INFO}, "under metaheaders/"),
        ({DESCRIPTOR: INFO, "README": ""}, "under metaheaders/"),
        ({DESCRIPTOR: INFO, "second/action.php": ""}, "under metaheaders/"),
        ({DESCRIPTOR: INFO.replace(DATE, "2023-02-29")}, "date must"),
        ({DESCRIPTOR: INFO, "metaheaders/VERSION": "2023-02-28"}, "VERSION states"),
        ({DESCRIPTOR: INFO, "metaheaders/../file": ""}, "unsafe ZIP member"),
        ({DESCRIPTOR: INFO, "metaheaders//action.php": ""}, "unsafe ZIP member"),
        ({DESCRIPTOR: INFO, "metaheaders/C:file": ""}, "unsafe ZIP member"),
        ({DESCRIPTOR: INFO, "metaheaders/./file": ""}, "unsafe ZIP member"),
        (
            {DESCRIPTOR: INFO, "metaheaders/a": "", "metaheaders/a/": ""},
            "duplicate ZIP member",
        ),
    ],
)
def test_dokuwiki_zip_requires_one_extension_directory(
    tmp_path: Path, members: dict[str, str], error: str
) -> None:
    with pytest.raises(ArtifactError, match=error):
        artifacts.inspect(archive(tmp_path, **members))


def test_dokuwiki_zip_refuses_links(tmp_path: Path) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO})
    with zipfile.ZipFile(path, "a") as packed:
        info = zipfile.ZipInfo("metaheaders/link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        packed.writestr(info, "plugin.info.txt")
    with pytest.raises(ArtifactError, match="unsafe ZIP member"):
        artifacts.inspect(path)


def test_inspection_reads_payload_beyond_the_descriptor(tmp_path: Path) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO, "metaheaders/action.php": "<?php"})
    path.write_bytes(path.read_bytes().replace(b"<?php", b"!!!!!"))
    with pytest.raises(
        ArtifactError, match=r"corrupt ZIP member metaheaders/action\.php"
    ):
        artifacts.inspect(path)
    path.write_bytes(b"not a zip")
    with pytest.raises(ArtifactError, match="cannot read DokuWiki ZIP"):
        artifacts.inspect(path)


def test_dokuwiki_manifest_binds_one_zip_to_the_release_and_commit(
    tmp_path: Path,
) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO})
    manifest = artifacts.build_manifest(
        [path], repository=REPOSITORY, version=DATE, source_revision="a" * 40
    )
    artifacts.check_dokuwiki_manifest(manifest, REPOSITORY, DATE)
    other = replace(manifest.artifacts[0], filename="other.zip")
    for changed, error in [
        (replace(manifest, version=""), "release date"),
        (replace(manifest, repository=""), "expected repository"),
        (replace(manifest, source_revision=None), "source revision"),
        (replace(manifest, source_revision="HEAD"), "source revision"),
        (replace(manifest, artifacts=()), "must list only"),
        (replace(manifest, artifacts=(other,)), "must list only"),
        (replace(manifest, artifacts=(*manifest.artifacts, other)), "must list only"),
    ]:
        with pytest.raises(ArtifactError, match=error):
            artifacts.check_dokuwiki_manifest(changed, REPOSITORY, DATE)


def test_a_second_zip_is_unlisted_for_a_dokuwiki_release(tmp_path: Path) -> None:
    path = archive(tmp_path, **{DESCRIPTOR: INFO})
    manifest = artifacts.build_manifest(
        [path], repository=REPOSITORY, version=DATE, source_revision="b" * 40
    )
    (tmp_path / "other.zip").write_bytes(b"")
    assert artifacts.verify_manifest(manifest, tmp_path) == []
    assert artifacts.verify_manifest(manifest, tmp_path, dokuwiki_zip=True) == [
        "other.zip: not in the manifest"
    ]
