# Building from an exported revision

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

`release build` exports the committed revision with `git archive`, prepares the
package-index Markdown inside that export, builds there, checks the result and
records a manifest. The working tree stays untouched, so nothing has to be
restored afterwards and an uncommitted file cannot reach an artifact.

```sh
release build --out "../dist-${version}"
```

## Table of contents<a id="toc"></a>

- [What it does](#what-it-does)
- [Composer archives](#composer-archives)
- [Ansible sanity](#ansible-sanity)
- [Local dependency sources](#local-dependency-sources)
- [Output](#output)
- [Verifying and publishing what was built](#verifying-and-publishing)

## What it does<a id="what-it-does"></a>

1. Resolves `--revision` (default `HEAD`) to a full commit and exports it.
   `export-ignore` in `.gitattributes` keeps a tracked file out of the
   artifacts. The export ignores the machine's `core.autocrlf` and `core.eol`,
   which Git for Windows sets to convert line endings by default, so the same
   commit produces the same bytes everywhere; an `eol` attribute the
   repository declares still decides. It also ignores the attributes the
   machine declares, in the file `core.attributesFile` names or Git's default
   `~/.config/git/attributes`, and in the system-wide file, so an
   `export-ignore` there cannot drop a file from the artifacts. Git offers no
   way to ignore `.git/info/attributes`, which still applies; keep it free of
   `export-ignore` and other export attributes.
2. Reads the release declaration from the commit, so `export-ignore` may keep
   it out of the artifacts, and runs `version check` in the export, so the
   version that ships is the committed one. `--expect X.Y.Z`
   pins what that version has to be. A `source-repository` stops here: it is
   released as its tag and builds no artifact, and the command says so.
3. Runs the changelog check for that version. For an Ansible collection, also
   runs its sanity sessions on that exact commit before building.
4. Prepares every declared document: relative destinations are validated against
   the exported tree, rewritten against the forge at the version's tag ref, and
   copied over the documents named in `copies`. Document paths, including
   symbolic links in their parent directories, must resolve inside the export;
   this is checked during dry runs too. Composer and DokuWiki skip this step and
   keep the committed README.
5. Builds the distributions. For Python that is a source distribution from the
   export and a wheel from that source distribution, so what is published is
   what installing from source produces. For an Ansible collection it is
   `ansible-galaxy collection build`. For a Composer package it is an archive of
   the export; see [Composer archives](#composer-archives). A
   [DokuWiki build](./dokuwiki.md#build) packs a dated ZIP under the extension
   directory.
6. Runs the artifact checks and writes the files plus `artifacts.json` into
   `--out`, which must not exist yet. The directory appears complete or not at
   all.

## Composer archives<a id="composer-archives"></a>

A `composer` build packs the members `git archive` exported into
`PREFIX-TAG.tar.gz`, every member below `PREFIX/`, and writes
`PREFIX-TAG.tar.gz.sha256` beside it, one line in the format of `sha256sum`
with the plain file name. `PREFIX` is `archive-prefix` from the declaration or
the part of `composer.json`'s `name` after the slash, and `TAG` is the release
tag, so `identity_from_directory-v2.3.0.tar.gz` for
`foundata/identity_from_directory` 2.3.0. The manifest records both files.

The archive must have one top directory equal to `PREFIX`, regular files and
directories only, and a `composer.json` naming the package the export's
`composer.json` names; a `version` there, if it states one, must be the
release's, with or without a `v`. A symbolic link in the tree stops the build.

The same revision packs to the same bytes, run after run. Every header comes
from the commit rather than from the machine: the committer time on every
member and in the gzip header, owner `root` with uid and gid 0, mode `0664`
for files and `0775` for directories and executables (what `git archive`
writes with its default `tar.umask`), the member order `git archive` writes,
and a global header recording the commit as `git archive`'s does, so
`git get-tar-commit-id` reads it back. The gzip header names no file. The
temporary directory, the umask and Git's `tar.umask` therefore change nothing.
The compression itself is zlib's: a Python built against another zlib, such as
zlib-ng, compresses the identical tar to other bytes, so compare the
uncompressed tar across machines.

## Ansible sanity<a id="ansible-sanity"></a>

Ansible collection builds require `uv` and a committed `noxfile.py` with the
`ansible-test-sanity` session provided by `antsibull-nox`. The script must
declare its dependencies using inline script metadata. Its selected concrete
`ansible-test-sanity-*` sessions determine the matrix and configured exceptions;
`release` adds no core versions. The existing container engine, Python
interpreters and network access those sessions need must be available.

The checks run in a temporary local clone of the selected commit, with all
tracked test files retained even when `export-ignore` excludes them from the
package. The clone is separate from the packaging export and the developer's
checkout. The command is:

```sh
CI=true ANTSIBULL_CHANGE_DETECTION=false uv run --quiet --no-project --script noxfile.py \
  -s ansible-test-sanity --error-on-missing-interpreters --report <report.json>
```

`release` discovers the selected sessions first and requires a successful Nox
report for every one. Empty selections, skips, missing interpreters, failed
commands, missing reports and changes to tracked files stop the build. Change
detection is disabled so release checks cover the whole collection. These are
the project's trusted sanity sessions; the report is not an independent audit
of their implementation or configured exceptions.

The sanity command has a two-hour timeout. Its combined output goes to the
diagnostic path printed before it starts. Failure leaves that directory and
its reports available for inspection; success removes it. Diagnostics can
contain private dependency locations or tool output, so review them before
sharing and remove them when no longer needed. No artifact output directory
is created for a failed gate.

The manifest records `ansibleSanity`: passing session names, the tested commit,
`releasing`, `uv` and Nox versions, and the built artifact digests. Galaxy
publication requires evidence matching the manifest's source and files. It is
a local release record, not a cryptographically signed attestation. Python
builds and PyPI publication are unchanged.

Installed-artifact acceptance against the real product remains a separate
collection-specific step after building and before publication.

## Local dependency sources<a id="local-dependency-sources"></a>

A `[tool.uv.sources]` entry with a `path` records a directory from the machine
that wrote it, in `pyproject.toml` and in the lockfile. Both can ship inside a
source distribution, so the build refuses a revision that has one:

```text
Error: this revision resolves dependencies from local directories, so its
artifacts would publish a path from this machine:
  pyproject.toml: releasing = /home/user/dev/releasing
```

`--allow-local-sources` builds anyway and prints a warning on every run, for a
throwaway build while a dependency is not published yet. Those artifacts must
never be uploaded. Workspace sources name no directory and are not affected.

## Output<a id="output"></a>

```text
../dist-1.0.0/
├── artifacts.json
├── sample-1.0.0-py3-none-any.whl
└── sample-1.0.0.tar.gz
```

A Composer package's output holds its archive and checksum instead:

```text
../dist-2.3.0/
├── artifacts.json
├── identity_from_directory-v2.3.0.tar.gz
└── identity_from_directory-v2.3.0.tar.gz.sha256
```

The artifact paths go to stdout, one per line, so a publishing step can read
them, followed by the path of the manifest. Everything else, including the
commands that built them, goes to stderr.

`--dry-run` exports the revision and checks its metadata and README links, then
reports the sanity and build commands, or the Composer archive it would pack,
without running them. It writes no output
directory or passing sanity evidence and records no artifact digests.

Because the build runs before the tag exists, the prepared links point at the
version's tag ref (`refs/tags/vX.Y.Z` by default). The tag is pushed with the
release, or the artifacts are never uploaded.

## Verifying and publishing what was built<a id="verifying-and-publishing"></a>

`release publish` re-checks every digest against the bytes on disk and uploads
exactly the files the manifest names, so a file beside them that nothing
validated is a refusal rather than an extra upload:

```sh
release publish "../dist-${version}/artifacts.json"
```

`release artifacts verify` makes the same comparison without uploading, for a
check that stands on its own. See
[Uploading what was validated](./publish.md).
