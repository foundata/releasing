# releasing (helpers and tooling for software releases)

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The `releasing` Python package installs the `release` command for maintainers
who publish software from Git. Use its subcommands to check versions, prepare a
changelog, build from a commit, tag it and verify what users can download. Your
project sets the order of those steps and runs its own tests.

> **Important:** This tooling is built for foundata's own release processes. You
> are welcome to use it but requests to adapt our toolset to different release
> policies or processes are out of scope.

To work on `releasing` itself, see the [development guide](./DEVELOPMENT.md).
The [repository tools](#repository-tools) for reviewing commits and maintaining
Markdown configuration run from a clone.

<!-- rumdl-disable MD033 -->
<!-- HTML for consistent rendering across limited platform parsers -->
<div align="center" id="project-readme-header">
<br>
<br>

**⭐ Found this useful? Support open-source and star this project:**

[![GitHub repository](https://img.shields.io/github/stars/foundata/releasing.svg)](https://github.com/foundata/releasing)

<br>
</div>
<!-- rumdl-enable MD033 -->


## Table of contents<a id="toc"></a>

- [Installation](#installation)
- [Release guides](#release-guides)
- [Commands](#commands)
  - [`release`](#release)
- [Output](#output)
- [Repository tools](#repository-tools)
- [Releasing this package](#releasing-this-package)
- [Development](#development)
- [Licensing, copyright](#licensing-copyright)
- [Author information](#author-information)


## Installation<a id="installation"></a>

[![PyPI package version](https://img.shields.io/pypi/v/releasing.svg?logo=pypi)](https://pypi.org/project/releasing)

Use Python 3.11 through 3.14. For recurring releases, add `releasing` to your
project's development dependencies in `pyproject.toml`. If you already have a
`dev` group, append `"releasing"` to it.

```toml
[dependency-groups]
dev = ["releasing"]
```

With uv, run `uv run release --version` to check the installed version. To
explore the commands without adding a dependency, run the tool directly from
Git.

```sh
uvx --from git+https://github.com/foundata/releasing release --help
```

The minimum is Python 3.11 because some projects use this package on Debian 12,
which ships 3.11. The foundata Python guide normally uses 3.12 as its baseline.


## Release guides<a id="release-guides"></a>

Choose the procedure that matches how users get your software.

- [Python package](./docs/python-packages.md) builds a source distribution and a
  wheel for PyPI.
- [Ansible collection](./docs/ansible-collections.md) uses antsibull-changelog
  and publishes a collection tarball to Ansible Galaxy.
- [Composer package](./docs/composer-packages.md) notifies Packagist of the tag.
  The GitHub release hosts the archive and checksum.
- [DokuWiki plugin or template](./docs/dokuwiki.md) publishes a dated
  installation ZIP on GitHub.
- [Source repository](./docs/source-repositories.md) releases the code at a Git
  tag without building or uploading a package.

Each guide uses a [release declaration](./docs/config.md) to describe the
project. Put it in exactly one place, either the `[tool.releasing]` table in
`pyproject.toml` or the top level of `releasing.toml` or `.releasing.toml`. Once
you have a declaration, check it from the project root.

```sh
uv run release config check
```

The check prints the effective settings, including defaults. Confirm the
repository, package index and version files before making changes. The check
fails if a declared file is missing.


## Commands<a id="commands"></a>

### `release`<a id="release"></a>

The command reference uses `release` directly. With a project dependency, prefix
each command with `uv run`.


#### Prepare a release<a id="prepare"></a>

- `release config check` validates the [declaration](./docs/config.md) and
  checks that the files it names exist.
- `release version check` compares the [version sites](./docs/version.md),
  lockfile, dependency pins and any release tag on the current commit.
  `release version bump` updates version sites, lockstep pins and the lockfile.
  Tagging is a separate step.
- `release changelog check` validates [changelog sections](./docs/changelog.md),
  dates and links. Use `show` to print release notes and `release` to turn
  unreleased entries into a dated section. For collections using
  antsibull-changelog, the commands work with its release data.
- `release build` [exports a commit](./docs/build.md), prepares Markdown for the
  index where applicable, builds and checks the files, then records their
  digests and revision in a manifest. Ansible builds require passing sanity
  sessions on that commit.
- `release artifacts check`, `manifest` and `verify`
  [inspect distributions](./docs/artifacts.md), record digests and compare them
  later. Checks include versions, relative links in package descriptions and
  unwanted files. Supply `--version` to run `check` or `manifest` without a
  declaration. `verify` always works from the manifest.


#### Tag and publish<a id="publish"></a>

- `release tag create` creates an annotated [release tag](./docs/tag.md). Use
  `check` to validate it. By default, `delete` removes the local and remote tags
  and refuses if a GitHub release exists.
- `release push` [checks the branch and tag](./docs/push.md), then pushes the
  branch first and the tag second.
- `release publish` [uploads the validated files](./docs/publish.md) to PyPI or
  Galaxy. It refuses missing, changed or extra files. For Packagist it sends a
  notification without uploading files.
- `release forge release-create` creates the
  [GitHub release](./docs/forge-release.md) from the tagged changelog and
  attaches the manifest and its files when supplied.


#### Check progress and results<a id="progress"></a>

- `release status` reports [where a release stands](./docs/status.md). It
  distinguishes unfinished steps from errors and services it could not reach.
- `release verify` [checks the published release](./docs/verify.md) against the
  manifest and checks that GitHub lists the tag as the latest release. For PyPI,
  it also tests an isolated installation. For a source repository, it checks the
  remote tag and latest release. For Composer, it checks the commit on Packagist
  and, with a manifest, the GitHub release assets. For DokuWiki, it downloads
  the public ZIP and prints the directory fields to update.


#### Maintain documentation<a id="documentation"></a>

These commands work without a release declaration.

- `release markdown prepare` converts relative links and image paths to absolute
  URLs [for package indexes](./docs/markdown.md) without reformatting the
  document. It can also replace Mermaid diagrams with images.
- `release markdown requirements check`, `assign`, `list` and `unlabeled`
  validate [requirement identifiers](./docs/requirements.md), assign new ones,
  export an inventory or list items without IDs.
- `release quay description-set` publishes a README from a tag, branch or commit
  as the [Quay repository description](./docs/quay.md). It strips raw HTML that
  Quay would display as text or discard, then reads the description back.


## Output<a id="output"></a>

Redirect stdout to save a result, such as a changelog section or manifest JSON.
Progress goes to stderr, including commands that change files or publish content
and requests to a forge or package index.

Some checks also print results. `config check` prints the effective settings,
`version check` prints the version and `artifacts check` prints a summary per
file. Checks with no result data leave stdout empty. Use the exit status to
decide whether a check passed.

In this example, only the final line, `v2.2.0`, goes to stdout.

```console
$ release tag create 2.2.0 --manifest ../dist-2.2.0/artifacts.json
» Found artifacts built from 41db3420c2d6 in the manifest
» Verified the working tree is clean
» Exporting 41db3420c2d6 into a temporary directory
$ git -C /home/example/project archive --format=tar 41db3420c2d6...
» Checking version sites, lockfile, pins and changelog in the export
» GET https://api.github.com/repos/foundata/releasing/releases/tags/v2.2.0 → 404
$ git -C /home/example/project tag -a v2.2.0 41db3420c2d6 -m 'version 2.2.0'
v2.2.0
```

`--quiet` (`-q`), accepted before or after the command, keeps stdout and drops
the progress on stderr. It never suppresses an error. Redirecting stderr with
`2>/dev/null` discards errors as well as progress. Use `2>&1 | tee release.log`
to keep both streams together.

Use `--dry-run` on commands that make changes to preview their actions and see
which commands they would run. Checks can still contact remote services.
Read-only commands omit this flag.

The exit status is `0` for success, `1` for a failed check or operation and `2`
for invalid usage.


## Repository tools<a id="repository-tools"></a>

Run these helpers from a clone of this repository. The Python package excludes
[`tools/`](./tools/).

- [`git-review-unpushed.sh`](./tools/git-review-unpushed.sh): visit the
  commits the current branch has not pushed yet, oldest first, and edit their
  messages before they are published. Works in any Git repository and never
  pushes. See its [README](./tools/git-review-unpushed-README.md).
- [`markdown-config-drift.sh`](./tools/markdown-config-drift.sh): compare every
  repository's `.rumdl.toml` with the one the foundata Markdown guide shows,
  name the stale copies, and with `-w` rewrite them. See
  [Markdown configuration](./DEVELOPMENT.md#markdown-config).


## Releasing this package<a id="releasing-this-package"></a>

`releasing` releases itself with its own commands. The procedure is in the
[development guide](./DEVELOPMENT.md#releases); the recipe it follows is
[Releasing a Python package](./docs/python-packages.md). The declaration is
the `[tool.releasing]` table in `pyproject.toml`.


## Development<a id="development"></a>

See the [development guide](./DEVELOPMENT.md) for the checks, the test layout
and the corpus maintenance.


## Licensing, copyright<a id="licensing-copyright"></a>

<!--REUSE-IgnoreStart-->
<!-- should match SPDX-PackageSupplier -->
Copyright (c) 2026, foundata GmbH <https://foundata.com>

This project is licensed under the GNU General Public License v3.0 or later
(SPDX-License-Identifier: `GPL-3.0-or-later`), see
[`LICENSES/GPL-3.0-or-later.txt`](./LICENSES/GPL-3.0-or-later.txt) for the full
text.

The [`REUSE.toml`](./REUSE.toml) file provides detailed licensing and copyright
information in a human- and machine-readable format. This includes parts that
may be subject to different licensing or usage terms, such as third-party
components. The repository conforms to the
[REUSE specification](https://reuse.software/spec/). You can use
[`reuse spdx`](https://reuse.readthedocs.io/en/latest/readme.html#cli) to
create an
[SPDX software bill of materials (SBOM)](https://en.wikipedia.org/wiki/Software_Package_Data_Exchange).
<!--REUSE-IgnoreEnd-->

[![REUSE status](https://api.reuse.software/badge/github.com/foundata/releasing)](https://api.reuse.software/info/github.com/foundata/releasing)


### Trademarks<a id="trademarks"></a>

Third-party trademarks used in this repository:

- Ansible® is a trademark of Red Hat, LLC, registered in the United States and
  other countries.
- Debian® is a trademark of Software in the Public Interest, Inc., registered in
  Germany and the United States.
- Linux® is a trademark of Linus Torvalds, registered in Germany, the European
  Union and the United States.
- Windows® is a trademark of Microsoft Corporation, registered in Germany, the
  European Union and the United States.

Their use here is purely descriptive and does not imply any affiliation with or
endorsement by the trademark holders.

Own and licensed trademarks used in this repository:

- foundata® is a trademark of [IPAM GmbH](https://ipam-services.com/),
  registered in Germany and the European Union, licensed to
  [foundata GmbH](https://foundata.com/).


## Author information<a id="author-information"></a>

This [project](https://foundata.com/en/projects/) was created and is maintained
by [foundata](https://foundata.com/).
