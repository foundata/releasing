# Version sites

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

A project states its version in more than one place: `pyproject.toml`, an
`__version__` constant, a `galaxy.yml`, generated JSON. Each such line is a
version site. The declaration's `version-files` lists the files; every listed
file must contain exactly one site, so a file whose spelling drifted fails the
check instead of passing unnoticed.

A site is a line whose key is `version`, `__version__`, `VERSION` or
`"productVersion"`, followed by `=` or `:`, the version, optionally quoted, and
optionally a trailing comma:

```text
version = "1.2.3"
__version__ = "1.2.3"
version: 1.2.3
  "productVersion": "1.2.3",
```

A shell script that keeps its version in a constant states it the same way,
with a declaration word before the key: `readonly`, `export`, `declare` or
`typeset`. `declare` and `typeset` may carry the options `-r`, `-x` and `-g`,
alone or combined:

```sh
readonly VERSION='1.2.3'
export VERSION="1.2.3"
declare -rx VERSION='1.2.3'
```

A declaration is a site only in a file that has no plain site, that is, no
site without a declaration word. Beside a plain site, the declaration is
ignored: the plain line stays the file's one site, and a bump leaves the
declaration as it is. Two declarations without a plain site are as ambiguous as
two plain sites. A line without a value, such as `readonly VERSION` after the
assignment, is not a site. Neither is `local`, because a function's variable is
not the file's version, nor `declare` or `typeset` with another option such as
`-i` or `-a`, which changes what the value means.

In a file whose name ends in `.json`, such as Composer's `composer.json`, the
quoted key `"version"` of the top-level object is a site too, and its value may
start with `v`:

```json
{
    "name": "foundata/identity_from_directory",
    "version": "v2.2.1",
    "require": {
        "php": "^7.3 || ^8.0"
    }
}
```

The version is what follows the `v`: this site states `2.2.1`, which the tag
`v2.2.1`, the changelog and every other site are compared with. A bump replaces
only the version, so `"v2.2.1",` becomes `"v2.3.0",` and a value written without
the `v` stays without it. No other form takes a `v`; `version = "v1.2.3"` is
not a site.

The key counts only on a line of its own, and only in the top-level object. The
file must parse as JSON, and the nesting depth at the start of the line tells
the top-level key from a `"version"` nested deeper, such as in a package entry
or in `"extra"`, whatever the indentation; a nested key is never a site. A
top-level object that states `"version"` twice fails instead of having one
picked. Like a declaration, the key counts only in a file without another site,
so a JSON file whose `"productVersion"` line is its site keeps that site.

[DokuWiki extensions](./dokuwiki.md#declaration) use `YYYY-MM-DD` throughout.
The version sites are the descriptor's `date` field and the optional root
`VERSION` file. A bump requires a later calendar date and leaves any development
`uv.lock` alone.

For other ecosystems, accepted versions are `X.Y.Z` with an optional pre-release
suffix such as `rc1`, `.dev0` or `-rc.1`.

## Table of contents<a id="toc"></a>

- [`release version check`](#version-check)
- [`release version bump X.Y.Z`](#version-bump)

## `release version check`<a id="version-check"></a>

Prints the one version every site states, or fails naming every
disagreement:

- Sites that state different versions, with file and line.
- A `--expect X.Y.Z` that the sites do not state.
- A `uv.lock` beside the declaration that records another version for a
  declared project; the remedy is `uv lock`.
- A lockstep pin (`dependency-pins`) whose lower bound is not the version.
- In a Git checkout, a release tag on `HEAD` that is not the version's tag.
  Without a checkout, such as in an exported tree, the tag check is skipped.

The check reads files only. In a checkout it also runs `git tag --points-at
HEAD`; nothing is written or fetched.

A project without version sites, such as a `source-repository`, states its
version in the changelog. The command prints the newest released section,
compares `--expect` with it, and still runs the lockfile, pin and tag checks
against that version. Before the first release there is no version to print
and the command fails saying so.

## `release version bump X.Y.Z`<a id="version-bump"></a>

Rewrites every site and raises every lockstep pin's lower bound to the new
version, keeping declaration words, quoting, a `v` before the version, spacing,
line endings and trailing commas as they were, then runs `uv lock` when a
`uv.lock` exists so the lockfile records the new version. A unified diff of
every rewritten file goes to stderr, with the rest of the narration. `--dry-run`
shows the same diff and writes nothing.

The bump refuses to run while a version file or pinned file has uncommitted
changes, because it rewrites them; `--force` overrides that. Other uncommitted
changes, such as an edited changelog, do not block it. `--no-lock` skips the
lockfile update. The changelog is not touched; see `release changelog`.

A project without version sites has nothing to rewrite. The command refuses
and names `release changelog release X.Y.Z` as the step that moves the
version, since the dated section it creates is where the version lives.
