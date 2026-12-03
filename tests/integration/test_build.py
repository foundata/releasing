# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import pytest

from releasing import build, processes
from releasing.artifacts import load_manifest, sha256_file
from tests.support import POSIX_ONLY, captured, write_lf

pytestmark = pytest.mark.integration
GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
README = """# Sample

See the [development guide](./DEVELOPMENT.md) and the
![logo](assets/logo.svg) it ships.

[![badge](https://img.example/b.svg)](https://example.test/)
"""
CHANGELOG = """# Changelog

## [Unreleased]

- Nothing worth mentioning right now.


## [1.0.0] - 2026-09-01

- All functionality.


[unreleased]: https://github.com/foundata/sample/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/foundata/sample/releases/tag/v1.0.0
"""
PYPROJECT = """[project]
name = "sample"
version = "1.0.0"
description = "A sample project."
readme = "README.md"
requires-python = ">=3.11"

[build-system]
requires = ["uv_build>=0.12.3,<0.13.0"]
build-backend = "uv_build"

[tool.releasing]
repository = "foundata/sample"
version-files = ["pyproject.toml", "src/sample/__init__.py"]
"""


def git(cwd: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *arguments],
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout


def release(cwd: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-m", "releasing", *arguments],
        cwd=cwd,
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        timeout=900,
        check=False,
    )


@pytest.mark.parametrize("module", ["_source_export", "tag"])
def test_source_export_and_tag_do_not_import_the_build_step(module: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            f"import releasing.{module}; import sys; "
            "assert 'releasing.build' not in sys.modules",
        ],
        capture_output=True,
        timeout=30,
        check=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    if shutil.which("uv") is None:
        pytest.skip("uv is required to build distributions")
    root = tmp_path / "sample"
    (root / "src" / "sample").mkdir(parents=True)
    (root / "assets").mkdir()
    write_lf(
        root / "src" / "sample" / "__init__.py",
        '"""Sample."""\n\n__version__ = "1.0.0"\n',
    )
    write_lf(root / "assets" / "logo.svg", "<svg></svg>\n")
    write_lf(root / "README.md", README)
    write_lf(root / "DEVELOPMENT.md", "# Development\n")
    write_lf(root / "CHANGELOG.md", CHANGELOG)
    write_lf(root / "pyproject.toml", PYPROJECT)
    write_lf(root / "notes.txt", "private\n")
    write_lf(root / ".gitattributes", "notes.txt export-ignore\n")
    git(root.parent, "init", "-q", "-b", "main", str(root))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "project: establish the sample")
    return root


def test_export_uses_the_selected_commit_and_its_export_ignore(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "temporary"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    revision = git(repository, "rev-parse", "HEAD").strip()
    (repository / "README.md").write_text("changed\n", encoding="utf-8")
    (repository / ".gitattributes").write_text("", encoding="utf-8")
    git(repository, "commit", "-qam", "repository: change the source")
    (repository / "untracked").write_bytes(b"not committed")
    destination = tmp_path / "exported"

    build.export(repository, revision, destination)

    assert (destination / "README.md").read_text(encoding="utf-8") == README
    assert not (destination / "notes.txt").exists()
    assert not (destination / "untracked").exists()
    assert not (destination / ".git").exists()
    assert (repository / "README.md").read_text(encoding="utf-8") == "changed\n"
    assert list(scratch.iterdir()) == []


def test_export_ignores_a_line_ending_conversion_the_machine_asks_for(
    repository: Path, tmp_path: Path
) -> None:
    # Git for Windows converts by default, and git archive applies that to the
    # export, so the same commit would produce different artifacts there. The
    # repository decides through its attributes, not the machine.
    git(repository, "config", "core.autocrlf", "true")
    git(repository, "config", "core.eol", "crlf")
    write_lf(
        repository / ".gitattributes", "notes.txt export-ignore\n*.cmd text eol=crlf\n"
    )
    write_lf(repository / "run.cmd", "echo hello\n")
    git(repository, "add", ".")
    git(repository, "commit", "-q", "-m", "repository: declare line endings")
    revision = git(repository, "rev-parse", "HEAD").strip()
    destination = tmp_path / "exported"

    build.export(repository, revision, destination)

    assert (destination / "README.md").read_bytes() == README.encode()
    assert b"\r\n" not in (destination / "pyproject.toml").read_bytes()
    # What the repository declares is still honoured.
    assert (destination / "run.cmd").read_bytes() == b"echo hello\r\n"


@pytest.mark.parametrize("where", ["global", "default", "repository"])
def test_export_ignores_attributes_the_machine_declares(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    # Attributes outside the commit belong to whoever runs the build. An
    # export-ignore among them would drop files from the published artifact.
    expected = tmp_path / "expected"
    build.export(repository, "HEAD", expected)
    attributes = tmp_path / "attributes"
    write_lf(attributes, "README.md export-ignore\n*.py export-ignore\n")
    home = tmp_path / "home"
    (home / "git").mkdir(parents=True)
    configuration = tmp_path / "gitconfig"
    write_lf(configuration, "")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(configuration))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    if where == "global":
        git(
            repository,
            "config",
            "--file",
            str(configuration),
            "core.attributesFile",
            str(attributes),
        )
    elif where == "default":
        # Without core.attributesFile, Git reads this file instead.
        shutil.copyfile(attributes, home / "git" / "attributes")
    else:
        git(repository, "config", "core.attributesFile", str(attributes))
    destination = tmp_path / "exported"

    build.export(repository, "HEAD", destination)

    def members(root: Path) -> list[str]:
        return sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))

    assert "README.md" in members(destination)
    assert members(destination) == members(expected)


def test_export_preserves_the_git_error_for_an_unknown_revision(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "temporary"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    destination = tmp_path / "exported"
    with pytest.raises(
        processes.ProcessError, match="failed with status 128"
    ) as caught:
        build.export(repository, "nonexistent-revision", destination)
    assert "not a valid object name" in str(caught.value)
    assert destination.is_dir()
    assert list(destination.iterdir()) == []
    assert list(scratch.iterdir()) == []


@POSIX_ONLY
def test_build_reports_export_failure_and_cleans_its_workspace(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "temporary"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    unsafe = r"bad\name"
    (repository / unsafe).write_bytes(b"unsafe")
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "repository: add an unsupported filename")
    out = tmp_path / "dist"

    result = release(repository, "build", "--out", str(out), "--quiet")

    assert result.returncode == 1
    assert result.stdout == b""
    assert captured(result.stderr) == f"Error: unsafe archive member {unsafe!r}\n"
    assert not out.exists()
    assert list(scratch.iterdir()) == []
    assert git(repository, "status", "--porcelain") == ""


def test_build_prepares_the_readme_inside_the_export_only(repository: Path) -> None:
    out = repository.parent / "dist"
    result = release(repository, "build", "--out", str(out), "--expect", "1.0.0")
    assert result.returncode == 0, result.stderr
    assert b"Prepared README.md" in result.stderr

    # The committed README keeps its relative links; nothing was restored.
    assert (repository / "README.md").read_text(encoding="utf-8") == README
    assert git(repository, "status", "--porcelain") == ""

    wheel = out / "sample-1.0.0-py3-none-any.whl"
    sdist = out / "sample-1.0.0.tar.gz"
    assert sorted(path.name for path in out.iterdir()) == sorted(
        ["artifacts.json", sdist.name, wheel.name]
    )
    with zipfile.ZipFile(wheel) as archive:
        metadata = next(
            name for name in archive.namelist() if name.endswith("METADATA")
        )
        description = archive.read(metadata).decode()
    assert (
        "https://github.com/foundata/sample/blob/refs/tags/v1.0.0/DEVELOPMENT.md"
        in description
    )
    assert (
        "https://raw.githubusercontent.com/foundata/sample/refs/tags/v1.0.0/assets/logo.svg"
        in description
    )
    assert "](./" not in description

    # export-ignore keeps a tracked file out of the artifacts.
    with tarfile.open(sdist) as archive:
        assert not any(name.endswith("notes.txt") for name in archive.getnames())


@pytest.mark.parametrize(
    "declaration, service",
    [
        ("", "https://kroki.io"),
        ('kroki-url = "https://kroki.example"\n', "https://kroki.example"),
        ("mermaid-images = false\n", None),
    ],
    ids=["default", "another-service", "switched-off"],
)
def test_build_replaces_mermaid_blocks_unless_the_declaration_switches_it_off(
    repository: Path, declaration: str, service: str | None
) -> None:
    write_lf(repository / "README.md", README + "\n```mermaid\ngraph LR\n```\n")
    if declaration:
        write_lf(
            repository / "pyproject.toml",
            PYPROJECT + f"\n[[tool.releasing.readmes]]\n{declaration}",
        )
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "readme: draw the flow")
    out = repository.parent / "dist"

    result = release(repository, "build", "--out", str(out), "--expect", "1.0.0")

    assert result.returncode == 0, result.stderr
    with zipfile.ZipFile(out / "sample-1.0.0-py3-none-any.whl") as archive:
        metadata = next(
            name for name in archive.namelist() if name.endswith("METADATA")
        )
        description = archive.read(metadata).decode()
    if service is None:
        assert "```mermaid\ngraph LR\n```" in description
        assert 'alt="Diagram"' not in description
    else:
        assert "```mermaid" not in description
        assert (
            '<p align="center"><a href="https://github.com/foundata/sample/blob/'
            f'refs/tags/v1.0.0/README.md"><img src="{service}/mermaid/png/'
        ) in description
    assert "```mermaid" in (repository / "README.md").read_text(encoding="utf-8")


@POSIX_ONLY
@pytest.mark.parametrize("destination", ["source", "copy", "copy-parent"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_build_refuses_readme_paths_outside_the_export(
    repository: Path, tmp_path: Path, destination: str, dry_run: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / "README.md"
    write_lf(external, README)
    if destination == "source":
        (repository / "README.md").unlink()
        (repository / "README.md").symlink_to(external)
    else:
        if destination == "copy":
            copy = "copy.md"
            (repository / copy).symlink_to(external)
        else:
            copy = "linked/README.md"
            (repository / "linked").symlink_to(outside, target_is_directory=True)
        write_lf(
            repository / "pyproject.toml",
            PYPROJECT + f'\n[[tool.releasing.readmes]]\ncopies = ["{copy}"]\n',
        )
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "project: link an external document")
    out = tmp_path / "dist"

    result = release(
        repository, "build", "--out", str(out), *(["--dry-run"] if dry_run else [])
    )

    assert result.returncode == 1, result.stderr
    assert b"resolves outside the exported tree" in result.stderr
    assert b"Traceback" not in result.stderr
    assert external.read_bytes() == README.encode()
    assert not out.exists()
    assert git(repository, "status", "--porcelain") == ""


@POSIX_ONLY
def test_build_allows_a_readme_symlink_inside_the_export(repository: Path) -> None:
    (repository / "README.md").rename(repository / "document.md")
    (repository / "README.md").symlink_to("document.md")
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "project: link the project document")

    result = release(
        repository, "build", "--out", str(repository.parent / "dist"), "--dry-run"
    )

    assert result.returncode == 0, result.stderr
    assert (repository / "document.md").read_bytes() == README.encode()


def test_build_records_a_manifest_of_exactly_the_built_files(repository: Path) -> None:
    out = repository.parent / "dist"
    assert release(repository, "build", "--out", str(out)).returncode == 0
    manifest = load_manifest(out / "artifacts.json")
    assert manifest.version == "1.0.0"
    assert manifest.repository == "foundata/sample"
    assert manifest.source_revision == git(repository, "rev-parse", "HEAD").strip()
    assert {entry.filename for entry in manifest.artifacts} == {
        "sample-1.0.0.tar.gz",
        "sample-1.0.0-py3-none-any.whl",
    }
    for entry in manifest.artifacts:
        assert sha256_file(out / entry.filename) == entry.sha256
    assert (
        release(
            repository, "artifacts", "verify", str(out / "artifacts.json")
        ).returncode
        == 0
    )


def test_build_reads_a_declaration_kept_out_of_the_archives(
    repository: Path,
) -> None:
    write_lf(repository / "pyproject.toml", PYPROJECT.partition("[tool.releasing]")[0])
    write_lf(
        repository / "releasing.toml",
        'repository = "foundata/sample"\n'
        'version-files = ["pyproject.toml", "src/sample/__init__.py"]\n',
    )
    write_lf(
        repository / ".gitattributes",
        "notes.txt export-ignore\nreleasing.toml export-ignore\n",
    )
    git(repository, "add", ".")
    git(repository, "commit", "-q", "-m", "release: keep the declaration out")
    out = repository.parent / "dist"

    result = release(repository, "build", "--out", str(out), "--expect", "1.0.0")

    assert result.returncode == 0, result.stderr
    with tarfile.open(out / "sample-1.0.0.tar.gz") as sdist:
        names = sdist.getnames()
    assert "sample-1.0.0/pyproject.toml" in names
    assert not any(name.endswith("releasing.toml") for name in names)


def test_build_uses_the_committed_revision_not_the_working_tree(
    repository: Path,
) -> None:
    (repository / "src" / "sample" / "__init__.py").write_text(
        '"""Sample."""\n\n__version__ = "9.9.9"\n', encoding="utf-8"
    )
    (repository / "uncommitted.txt").write_text("litter\n", encoding="utf-8")
    out = repository.parent / "dist"
    result = release(repository, "build", "--out", str(out))
    assert result.returncode == 0, result.stderr
    assert (out / "sample-1.0.0.tar.gz").is_file()
    with tarfile.open(out / "sample-1.0.0.tar.gz") as archive:
        assert not any("uncommitted" in name for name in archive.getnames())


def test_build_refuses_an_existing_output_and_a_wrong_expectation(
    repository: Path,
) -> None:
    out = repository.parent / "dist"
    out.mkdir()
    result = release(repository, "build", "--out", str(out))
    assert result.returncode == 1
    assert b"must not already exist" in result.stderr
    result = release(
        repository, "build", "--out", str(repository.parent / "d2"), "--expect", "2.0.0"
    )
    assert result.returncode == 1
    assert b"expected 2.0.0, sites state 1.0.0" in result.stderr
    assert not (repository.parent / "d2").exists()


def test_build_stops_on_a_broken_link_and_a_stale_changelog(repository: Path) -> None:
    (repository / "README.md").write_text(
        README + "\nA [missing file](./absent.md).\n", encoding="utf-8"
    )
    git(repository, "commit", "-qam", "repository: link a missing file")
    result = release(repository, "build", "--out", str(repository.parent / "d1"))
    assert result.returncode == 1
    assert b"local target does not exist" in result.stderr
    assert b"Traceback" not in result.stderr

    git(repository, "revert", "--no-edit", "HEAD")
    (repository / "src" / "sample" / "__init__.py").write_text(
        '"""Sample."""\n\n__version__ = "1.1.0"\n', encoding="utf-8"
    )
    (repository / "pyproject.toml").write_text(
        PYPROJECT.replace('version = "1.0.0"', 'version = "1.1.0"'), encoding="utf-8"
    )
    git(repository, "commit", "-qam", "release: prepare 1.1.0")
    result = release(repository, "build", "--out", str(repository.parent / "d2"))
    assert result.returncode == 1
    assert b"latest released section must be [1.1.0]" in result.stderr


def test_build_refuses_a_local_dependency_source(repository: Path) -> None:
    (repository / "pyproject.toml").write_text(
        PYPROJECT
        + '\n[tool.uv.sources]\nhelper = { path = "/home/someone/dev/helper" }\n',
        encoding="utf-8",
    )
    git(repository, "commit", "-qam", "dependencies: resolve the helper locally")
    out = repository.parent / "dist"
    result = release(repository, "build", "--out", str(out))
    assert result.returncode == 1
    assert b"publish a path from this machine" in result.stderr
    assert b"helper = /home/someone/dev/helper" in result.stderr
    assert not out.exists()

    # The escape exists for a throwaway build and says so on every run.
    result = release(repository, "build", "--out", str(out), "--allow-local-sources")
    assert result.returncode == 0, result.stderr
    assert b"WARNING: built with a local dependency source" in result.stderr
    assert b"must never be uploaded" in result.stderr
    assert (out / "sample-1.0.0.tar.gz").is_file()


def test_workspace_sources_are_not_local_paths(repository: Path) -> None:
    (repository / "pyproject.toml").write_text(
        PYPROJECT + "\n[tool.uv.sources]\nmember = { workspace = true }\n",
        encoding="utf-8",
    )
    git(
        repository, "commit", "-qam", "dependencies: take the member from the workspace"
    )
    result = release(repository, "build", "--out", str(repository.parent / "dist"))
    assert result.returncode == 0, result.stderr


WORKSPACE_ROOT = """[tool.uv.workspace]
members = ["packages/*"]

[tool.releasing]
repository = "foundata/product"
version-files = [
  "packages/engine/pyproject.toml",
  "packages/frontend/pyproject.toml",
]
dependency-pins = [
  { file = "packages/frontend/pyproject.toml", name = "engine" },
]

[[tool.releasing.readmes]]
copies = ["packages/engine/README.md", "packages/frontend/README.md"]
"""
MEMBER = """[project]
name = "{name}"
version = "1.0.0"
description = "A workspace member."
readme = "README.md"
requires-python = ">=3.11"
dependencies = [{dependencies}]

[build-system]
requires = ["uv_build>=0.12.3,<0.13.0"]
build-backend = "uv_build"
"""


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    if shutil.which("uv") is None:
        pytest.skip("uv is required to build distributions")
    root = tmp_path / "product"
    root.mkdir()
    (root / "README.md").write_text(README, encoding="utf-8")
    (root / "DEVELOPMENT.md").write_text("# Development\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        CHANGELOG.replace("foundata/sample", "foundata/product"), encoding="utf-8"
    )
    (root / "assets").mkdir()
    (root / "assets" / "logo.svg").write_text("<svg></svg>\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(WORKSPACE_ROOT, encoding="utf-8")
    for name, dependencies in (("engine", ""), ("frontend", '"engine>=1.0.0,<2"')):
        package = root / "packages" / name
        (package / "src" / name).mkdir(parents=True)
        (package / "src" / name / "__init__.py").write_text(
            '"""Member."""\n', encoding="utf-8"
        )
        (package / "README.md").write_text(
            f"# {name}\n\nA pointer.\n", encoding="utf-8"
        )
        (package / "pyproject.toml").write_text(
            MEMBER.format(name=name, dependencies=dependencies), encoding="utf-8"
        )
    git(root.parent, "init", "-q", "-b", "main", str(root))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "project: establish the product")
    return root


def test_build_produces_every_workspace_member(workspace: Path) -> None:
    out = workspace.parent / "dist"
    result = release(workspace, "build", "--out", str(out), "--expect", "1.0.0")
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in out.iterdir()) == sorted(
        [
            "artifacts.json",
            "engine-1.0.0-py3-none-any.whl",
            "engine-1.0.0.tar.gz",
            "frontend-1.0.0-py3-none-any.whl",
            "frontend-1.0.0.tar.gz",
        ]
    )
    # The prepared project README replaced both members' pointer READMEs, so
    # each package index page shows the full project page.
    with zipfile.ZipFile(out / "frontend-1.0.0-py3-none-any.whl") as archive:
        metadata = next(n for n in archive.namelist() if n.endswith("METADATA"))
        description = archive.read(metadata).decode()
    assert "A pointer." not in description
    assert (
        "https://github.com/foundata/product/blob/refs/tags/v1.0.0/DEVELOPMENT.md"
        in description
    )
