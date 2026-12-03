# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import releasing
from releasing import cli
from tests.support import POSIX_ONLY, ROOT, captured

pytestmark = pytest.mark.integration
BASE = ["-o", "foundata", "-r", "example"]


def invoke(cwd: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-I", "-m", "releasing", "markdown", "prepare", *arguments],
        cwd=cwd,
        env={**os.environ, "PATH": str(cwd / "no-programs")},
        capture_output=True,
        timeout=15,
        check=False,
    )


def source(tmp_path: Path, content: bytes = b"[guide](./docs.md#start)\n") -> Path:
    path = tmp_path / "README.md"
    path.write_bytes(content)
    path.chmod(0o640)
    return path


def snapshot(path: Path) -> tuple[bytes, int, int, int, int]:
    content = path.read_bytes()
    metadata = path.stat()
    # Reads may change atime; none of these properties should change on a read.
    return (
        content,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


@pytest.mark.parametrize("mode", [["--stdout"], ["--output", "-"]])
def test_stdout_is_only_markdown_and_never_changes_input(
    tmp_path: Path, mode: list[str]
) -> None:
    path = source(tmp_path)
    before = snapshot(path)
    result = invoke(tmp_path, *BASE, "--strict", *mode, str(path))
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == b"[guide](https://github.com/foundata/example/blob/main/docs.md#start)\n"
    )
    assert result.stderr == b""
    assert snapshot(path) == before


@POSIX_ONLY
def test_separate_file_output_preserves_existing_destination_permissions(
    tmp_path: Path,
) -> None:
    path = source(tmp_path)
    output = tmp_path / "prepared.md"
    output.write_bytes(b"old output")
    output.chmod(0o604)
    result = invoke(tmp_path, *BASE, "--output", str(output), str(path))
    assert result.returncode == 0, result.stderr
    assert result.stdout == b""
    assert b"https://github.com/foundata/example/" in output.read_bytes()
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"
    assert stat.S_IMODE(output.stat().st_mode) == 0o604
    assert not list(tmp_path.glob(".prepared.md.*"))


@POSIX_ONLY
def test_in_place_preserves_permissions_and_is_noop_on_second_run(
    tmp_path: Path,
) -> None:
    path = source(tmp_path)
    first = invoke(tmp_path, *BASE, str(path))
    assert first.returncode == 0, first.stderr
    assert first.stdout == b""
    assert b"--- " in first.stderr
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    before = snapshot(path)
    second = invoke(tmp_path, *BASE, str(path))
    assert second.returncode == 0
    assert b"Kept " in second.stderr
    assert snapshot(path) == before


@pytest.mark.parametrize(
    "ref, url_ref, raw_ref",
    [
        (["-b", "feature/docs"], "feature/docs", "refs/heads/feature/docs"),
        (["--ref", "refs/heads/main"], "refs/heads/main", "refs/heads/main"),
        (["--ref", "refs/tags/v1.0.0"], "refs/tags/v1.0.0", "refs/tags/v1.0.0"),
        (["--ref", "a" * 40], "a" * 40, "a" * 40),
    ],
)
def test_explicit_refs_apply_to_both_url_bases(
    tmp_path: Path, ref: list[str], url_ref: str, raw_ref: str
) -> None:
    path = source(tmp_path, b"[guide](docs.md) ![logo](logo.avif)\n")
    result = invoke(tmp_path, *BASE, *ref, "--stdout", str(path))
    assert result.returncode == 0, result.stderr
    assert (
        f"[guide](https://github.com/foundata/example/blob/{url_ref}/docs.md)".encode()
        in result.stdout
    )
    assert (
        f"![logo](https://raw.githubusercontent.com/foundata/example/{raw_ref}/logo.avif)".encode()
        in result.stdout
    )


def test_source_path_is_independent_of_input_and_output_directories(
    tmp_path: Path,
) -> None:
    path = source(tmp_path, b"[guide](../guide.md)\n")
    result = invoke(
        tmp_path,
        *BASE,
        "--strict",
        "--source-path",
        "docs/README.md",
        "--stdout",
        str(path),
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == b"[guide](https://github.com/foundata/example/blob/main/guide.md)\n"
    )


@pytest.mark.parametrize("options", [[], ["--output", "prepared.md"], ["--stdout"]])
def test_strict_failure_writes_nothing(tmp_path: Path, options: list[str]) -> None:
    path = source(tmp_path, b"[good](./guide.md) [bad](/root.md)\n")
    output = tmp_path / "prepared.md"
    output.write_bytes(b"existing")
    before = snapshot(path)
    result = invoke(tmp_path, *BASE, "--strict", *options, str(path))
    assert result.returncode == 1
    assert b"root-relative" in result.stderr
    assert b"README.md:1:" in result.stderr
    assert result.stdout == b""
    assert snapshot(path) == before
    assert output.read_bytes() == b"existing"


def test_all_batch_inputs_are_validated_before_writing(tmp_path: Path) -> None:
    first = source(tmp_path)
    second = tmp_path / "other.md"
    second.write_text("[bad](/root.md)", encoding="utf-8")
    before = snapshot(first)
    result = invoke(tmp_path, *BASE, "--strict", str(first), str(second))
    assert result.returncode == 1
    assert snapshot(first) == before


@pytest.mark.parametrize(
    "alias", ["same", "hardlink", pytest.param("symlink", marks=POSIX_ONLY)]
)
@pytest.mark.parametrize("dry_run", [False, True])
def test_out_of_place_refuses_aliases_of_input(
    tmp_path: Path, alias: str, dry_run: bool
) -> None:
    path = source(tmp_path)
    output = tmp_path / "alias.md"
    if alias == "same":
        output = path
    elif alias == "hardlink":
        output.hardlink_to(path)
    else:
        output.symlink_to(path)
    result = invoke(
        tmp_path,
        *BASE,
        *(["--dry-run"] if dry_run else []),
        "--output",
        str(output),
        str(path),
    )
    assert result.returncode == 1
    assert b"separate regular file" in result.stderr
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"


@POSIX_ONLY
def test_in_place_refuses_symlink(tmp_path: Path) -> None:
    path = source(tmp_path)
    alias = tmp_path / "alias.md"
    alias.symlink_to(path)
    result = invoke(tmp_path, *BASE, str(alias))
    assert result.returncode == 1
    assert alias.is_symlink()
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"


@pytest.mark.parametrize(
    "data", [b"\xffinvalid", b"\xef\xbb\xbf[x](a)", b"text\0[x](a)"]
)
def test_encoding_failure_does_not_replace_input(tmp_path: Path, data: bytes) -> None:
    path = source(tmp_path, data)
    result = invoke(tmp_path, *BASE, str(path))
    assert result.returncode == 1
    assert path.read_bytes() == data
    assert b"Traceback" not in result.stderr


def test_explicit_bases_work_without_repository_metadata(tmp_path: Path) -> None:
    path = source(tmp_path)
    result = invoke(
        tmp_path,
        "-a",
        "https://raw.example/r/",
        "-u",
        "https://ui.example/r/",
        "--stdout",
        str(path),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"[guide](https://ui.example/r/docs.md#start)\n"


def test_custom_bases_do_not_depend_on_current_directory_names(tmp_path: Path) -> None:
    path = source(tmp_path)
    result = invoke(
        Path("/"),
        "-a",
        "https://raw.example/r/",
        "-u",
        "https://ui.example/r/",
        "--stdout",
        str(path),
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("in_place", [False, True])
def test_atomic_output_does_not_require_posix_fchmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_place: bool
) -> None:
    path = source(tmp_path)
    output = path if in_place else tmp_path / "prepared.md"
    if not in_place:
        output.write_bytes(b"existing output")
    monkeypatch.delattr(os, "fchmod", raising=False)
    arguments = ["markdown", "prepare", *BASE]
    if not in_place:
        arguments.extend(["--output", str(output)])
    assert cli.main([*arguments, str(path)]) == 0
    assert output.read_bytes() == (
        b"[guide](https://github.com/foundata/example/blob/main/docs.md#start)\n"
    )
    if not in_place:
        assert path.read_bytes() == b"[guide](./docs.md#start)\n"
    assert not list(tmp_path.glob(f".{output.name}.*"))


def test_failed_atomic_replace_cleans_temporary_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = source(tmp_path)
    output = tmp_path / "prepared.md"
    output.write_bytes(b"existing output")

    def fail_replace(source_path: object, target_path: object) -> None:
        raise OSError("injected replacement failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    assert (
        cli.main(["markdown", "prepare", *BASE, "--output", str(output), str(path)])
        == 1
    )
    assert output.read_bytes() == b"existing output"
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"
    assert sorted(item.name for item in tmp_path.iterdir()) == [
        "README.md",
        "prepared.md",
    ]


@POSIX_ONLY
def test_fifo_input_is_rejected_without_reading(tmp_path: Path) -> None:
    path = tmp_path / "input.md"
    if sys.platform != "win32":
        os.mkfifo(path)
    result = invoke(tmp_path, *BASE, "--stdout", str(path))
    assert result.returncode == 1
    assert b"regular file" in result.stderr


def test_out_of_place_refuses_implicit_cwd_defaults(tmp_path: Path) -> None:
    result = invoke(tmp_path, "--stdout", str(source(tmp_path)))
    assert result.returncode == 1
    assert b"requires -o and -r" in result.stderr


def test_legacy_cwd_defaults_remain_available_in_place(tmp_path: Path) -> None:
    result = invoke(tmp_path, str(source(tmp_path)))
    assert result.returncode == 0, result.stderr
    assert (
        f"https://github.com/{tmp_path.parent.name}/{tmp_path.name}/blob/main/".encode()
        in (tmp_path / "README.md").read_bytes()
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["--ref", "main"],
        ["--ref", "refs/tags/../oops"],
        ["-b", "bad branch"],
        ["-b", "main", "--ref", "refs/tags/v1"],
        ["--stdout", "--in-place"],
    ],
)
def test_invalid_ref_or_conflicting_options_fail(
    tmp_path: Path, arguments: list[str]
) -> None:
    path = source(tmp_path)
    result = invoke(tmp_path, *BASE, *arguments, str(path))
    assert result.returncode != 0
    assert b"Traceback" not in result.stderr
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"


def test_missing_input_and_output_parent_fail_cleanly(tmp_path: Path) -> None:
    missing = invoke(tmp_path, *BASE, "absent.md")
    assert missing.returncode == 1
    path = source(tmp_path)
    result = invoke(tmp_path, *BASE, "--output", "absent/prepared.md", str(path))
    assert result.returncode == 1
    assert b"Traceback" not in result.stderr
    assert path.read_bytes() == b"[guide](./docs.md#start)\n"


def test_release_command_is_the_declared_console_script() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["scripts"] == {"release": "releasing.cli:main"}
    assert cli.build_parser().prog == "release"


@pytest.mark.parametrize("mode", [[], ["--in-place"], ["--output", "prepared.md"]])
@pytest.mark.parametrize("output_exists", [False, True])
def test_dry_run_shows_diff_without_changing_any_files(
    tmp_path: Path, mode: list[str], output_exists: bool
) -> None:
    path = source(tmp_path)
    output = tmp_path / "prepared.md"
    if output_exists:
        output.write_bytes(b"existing output")
    before = {entry: snapshot(entry) for entry in tmp_path.iterdir()}
    result = invoke(tmp_path, *BASE, "--dry-run", *mode, str(path))
    assert result.returncode == 0, result.stderr
    assert result.stdout == b""
    assert f"--- {path}\n".encode() in result.stderr
    target = "prepared.md" if mode and mode[0] == "--output" else str(path)
    assert f"+++ {target}\n".encode() in result.stderr
    assert b"-[guide](./docs.md#start)\n" in result.stderr
    assert (
        b"+[guide](https://github.com/foundata/example/blob/main/docs.md#start)\n"
        in result.stderr
    )
    assert {entry: snapshot(entry) for entry in tmp_path.iterdir()} == before


def test_dry_run_unchanged_file_is_successful(tmp_path: Path) -> None:
    path = source(tmp_path, b"[external](https://example.org)\n")
    before = snapshot(path)
    result = invoke(tmp_path, *BASE, "--dry-run", str(path))
    assert result.returncode == 0
    assert result.stdout == b""
    assert captured(result.stderr) == f"Unchanged: {path}\n"
    assert snapshot(path) == before


@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_dry_run_diff_separates_lines_without_final_newline(
    tmp_path: Path, newline: bytes
) -> None:
    path = source(tmp_path, b"Title" + newline + b"[x](docs.md)")
    result = invoke(tmp_path, *BASE, "--dry-run", str(path))
    assert result.returncode == 0, result.stderr
    assert (
        b" Title\n-[x](docs.md)\n\\ No newline at end of file\n+[x](https://"
        in result.stderr
    )
    assert result.stderr.endswith(b"\n\\ No newline at end of file\n")
    assert b"\r" not in result.stderr
    assert path.read_bytes() == b"Title" + newline + b"[x](docs.md)"


@pytest.mark.parametrize("mode", [["--stdout"], ["--output", "-"]])
def test_dry_run_refuses_stdout_mode(tmp_path: Path, mode: list[str]) -> None:
    path = source(tmp_path)
    result = invoke(tmp_path, *BASE, "--dry-run", *mode, str(path))
    assert result.returncode == 2
    assert b"--dry-run cannot be combined" in result.stderr
    assert result.stdout == b""


def test_dry_run_validates_whole_batch_before_showing_diffs(tmp_path: Path) -> None:
    path = source(tmp_path)
    second = tmp_path / "bad.md"
    second.write_text("[bad](/root.md)\n", encoding="utf-8")
    before = {entry: snapshot(entry) for entry in tmp_path.iterdir()}
    result = invoke(tmp_path, *BASE, "--dry-run", "--strict", str(path), str(second))
    assert result.returncode == 1
    assert b"root-relative" in result.stderr
    assert b"--- " not in result.stderr
    assert result.stdout == b""
    assert {entry: snapshot(entry) for entry in tmp_path.iterdir()} == before


def test_dry_run_shows_each_valid_batch_input(tmp_path: Path) -> None:
    first = source(tmp_path)
    second = tmp_path / "second.md"
    second.write_bytes(first.read_bytes())
    before = {entry: snapshot(entry) for entry in tmp_path.iterdir()}
    result = invoke(tmp_path, *BASE, "--dry-run", str(first), str(second))
    assert result.returncode == 0, result.stderr
    for path in (first, second):
        assert f"--- {path}\n".encode() in result.stderr
    assert {entry: snapshot(entry) for entry in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    "options", [[], ["--stdout"], ["--output", "prepared.md"], ["--dry-run"]]
)
def test_missing_local_target_fails_without_strict_and_before_writing(
    tmp_path: Path, options: list[str]
) -> None:
    path = source(tmp_path)
    output = tmp_path / "prepared.md"
    output.write_bytes(b"existing")
    before = {entry: snapshot(entry) for entry in tmp_path.iterdir()}
    result = invoke(tmp_path, *BASE, "--repo-root", str(tmp_path), *options, str(path))
    assert result.returncode == 1
    assert b"README.md:1:9:" in result.stderr
    assert b"local target does not exist" in result.stderr
    assert result.stdout == b""
    assert {entry: snapshot(entry) for entry in tmp_path.iterdir()} == before


def test_local_file_check_uses_explicit_root_and_source_path(tmp_path: Path) -> None:
    root = tmp_path / "exported"
    root.mkdir()
    (root / "guide.md").write_text("Guide", encoding="utf-8")
    path = source(tmp_path, b"[guide](../guide.md#unchecked-anchor)\n")
    result = invoke(
        tmp_path,
        *BASE,
        "--repo-root",
        str(root),
        "--source-path",
        "docs/README.md",
        "--strict",
        "--stdout",
        str(path),
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == b"[guide](https://github.com/foundata/example/blob/main/guide.md#unchecked-anchor)\n"
    )
    assert result.stderr == b""
    assert not (root / ".git").exists()


def test_local_file_check_validates_whole_batch_before_writing(tmp_path: Path) -> None:
    first = source(tmp_path)
    (tmp_path / "docs.md").write_text("Guide", encoding="utf-8")
    second = tmp_path / "second.md"
    second.write_text("[missing](missing.md)\n", encoding="utf-8")
    before = {entry: snapshot(entry) for entry in tmp_path.iterdir()}
    result = invoke(
        tmp_path, *BASE, "--repo-root", str(tmp_path), str(first), str(second)
    )
    assert result.returncode == 1
    assert {entry: snapshot(entry) for entry in tmp_path.iterdir()} == before


def test_local_file_check_includes_images_removed_by_simplification(
    tmp_path: Path,
) -> None:
    path = source(tmp_path, b"[![badge](missing.svg)](page.md)\n")
    (tmp_path / "page.md").write_text("Page", encoding="utf-8")
    before = snapshot(path)
    result = invoke(
        tmp_path,
        *BASE,
        "--repo-root",
        str(tmp_path),
        "--simplify-badges",
        "--stdout",
        str(path),
    )
    assert result.returncode == 1
    assert b"'missing.svg': local target does not exist" in result.stderr
    assert result.stdout == b""
    assert snapshot(path) == before


@pytest.mark.parametrize(
    "flags, badges, header",
    [
        (["--simplify-badges"], True, False),
        (["--collapse-header"], False, True),
        (["--simplify-badges", "--collapse-header"], True, True),
        (["-s"], True, True),
    ],
)
def test_cli_simplification_flags(
    tmp_path: Path, flags: list[str], badges: bool, header: bool
) -> None:
    path = source(
        tmp_path,
        b'<div id="project-readme-header">\n\n[![badge](badge.svg)](page.md)\n\n</div>\n',
    )
    result = invoke(tmp_path, *BASE, *flags, "--stdout", str(path))
    assert result.returncode == 0, result.stderr
    assert (b"![badge]" not in result.stdout) is badges
    assert (b"project-readme-header" not in result.stdout) is header
    assert b"https://github.com/foundata/example/blob/main/page.md" in result.stdout


def test_cli_kroki_url_replaces_mermaid_blocks(tmp_path: Path) -> None:
    path = source(tmp_path, b'# T<a id="t"></a>\n\n```mermaid\ngraph LR\n```\n')
    unchanged = invoke(tmp_path, *BASE, "--stdout", str(path))
    assert unchanged.stdout == path.read_bytes()

    result = invoke(
        tmp_path, *BASE, "--kroki-url", "https://kroki.example", "--stdout", str(path)
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        b'# T<a id="t"></a>\n\n<p align="center">'
        b'<a href="https://github.com/foundata/example/blob/main/README.md#t">'
        b'<img src="https://kroki.example/mermaid/png/'
    )
    assert result.stdout.endswith(b'" alt="Diagram"></a></p>\n')


def test_cli_kroki_url_refuses_a_nested_mermaid_block_under_strict(
    tmp_path: Path,
) -> None:
    path = source(tmp_path, b"> ```mermaid\n> graph LR\n> ```\n")
    before = snapshot(path)
    result = invoke(
        tmp_path, *BASE, "--kroki-url", "https://kroki.example", "--strict", str(path)
    )
    assert result.returncode == 1
    assert b"README.md:1:1: Mermaid block inside a list" in result.stderr
    assert snapshot(path) == before


def test_cli_strip_html_removes_comments_anchors_and_breaks(tmp_path: Path) -> None:
    path = source(
        tmp_path,
        b'# Title\n\n<!-- note -->\n\n## Usage<a id="usage"></a>\n\nA<br>B\n',
    )
    result = invoke(tmp_path, *BASE, "--strip-html", "--stdout", str(path))
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"# Title\n\n## Usage\n\nA B\n"


def test_cli_strip_html_refuses_other_raw_html_and_writes_nothing(
    tmp_path: Path,
) -> None:
    path = source(tmp_path, b'Logo: <img src="logo.png">\n')
    before = snapshot(path)
    result = invoke(tmp_path, *BASE, "--strip-html", str(path))
    assert result.returncode == 1
    assert b"README.md:1:7: <img> is raw HTML" in result.stderr
    assert result.stdout == b""
    assert snapshot(path) == before


def test_cli_absolute_anchors_use_the_ref_and_source_path(tmp_path: Path) -> None:
    path = source(tmp_path, b"[Usage](#usage)\n")
    result = invoke(
        tmp_path,
        *BASE,
        "--ref",
        "refs/tags/v1.0.0",
        "--source-path",
        "docs/guide.md",
        "--absolute-anchors",
        "--stdout",
        str(path),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        b"[Usage](https://github.com/foundata/example/blob/refs/tags/v1.0.0/"
        b"docs/guide.md#usage)\n"
    )


def test_version_prints_the_installed_release_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as finished:
        cli.main(["--version"])
    assert finished.value.code == 0
    assert capsys.readouterr().out == f"release {releasing.__version__}\n"
