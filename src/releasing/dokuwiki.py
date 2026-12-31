# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""DokuWiki's extension directory name and calendar version, in source and ZIP."""

from datetime import date

from releasing.config import is_archive_prefix


def is_date(value: str) -> bool:
    """Whether the value is a calendar date written exactly as YYYY-MM-DD."""
    try:
        # fromisoformat alone would also accept a week date or YYYYMMDD.
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _info(text: str) -> tuple[str, str, int]:
    fields: dict[str, tuple[str, int]] = {}
    # DokuWiki's linesToHash strips an initial BOM and inline comments.
    for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), start=1):
        parts = line.partition("#")[0].split(maxsplit=1)
        if not parts or parts[0] not in {"base", "date"}:
            continue
        key = parts[0]
        if key in fields:
            raise ValueError(f"duplicate {key} on line {number}")
        fields[key] = (parts[1].rstrip() if len(parts) == 2 else "", number)
    for key in ("base", "date"):
        if key not in fields:
            raise ValueError(f"missing {key}")
    base, _ = fields["base"]
    version, line_number = fields["date"]
    if not is_archive_prefix(base):
        raise ValueError(f"base must name a single extension directory: {base!r}")
    if not is_date(version):
        raise ValueError(f"date must be YYYY-MM-DD: {version!r}")
    return base, version, line_number


def parse_info(text: str) -> tuple[str, str]:
    """Read the base and date from plugin.info.txt or template.info.txt."""
    base, version, _ = _info(text)
    return base, version


def parse_version(text: str) -> str:
    """Read the single date in an extension's optional VERSION file."""
    lines = text.splitlines()
    if len(lines) != 1 or not is_date(lines[0]):
        raise ValueError("expected one YYYY-MM-DD line")
    return lines[0]


def version_site(file: str, text: str) -> tuple[int, str]:
    """Return the one-based line number and date to edit in a version file."""
    if file == "VERSION":
        return 1, parse_version(text)
    _, version, number = _info(text)
    return number, version
