# Where a release stands

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

Reports what is true of one version: its changelog entry, its tag locally and
on the remote, what the index serves and whether the forge has a release. It
performs no step and writes nothing.

```sh
release status "${version}" --manifest "../dist-${version}/artifacts.json"
```

```text
ok       changelog          CHANGELOG.md documents 2.0.0
ok       tag                v2.0.0 at 59031c0cb666
unknown  tag pushed         git ls-remote timed out after 20s
ok       artifact revision  artifacts were built from the tag
ok       index              pypi serves the validated files
ok       forge release      github has a release for v2.0.0
```

## Table of contents<a id="toc"></a>

- [The four states](#the-four-states)
- [Exit status](#exit-status)
- [What it needs](#what-it-needs)

## The four states<a id="the-four-states"></a>

`ok` is done. `pending` is not done yet, with nothing wrong. `problem` is done
wrongly and needs attention rather than continuation, such as a lightweight tag,
a tag that differs between the remote and this repository, artifacts built from
a commit the tag does not name, an index or a Composer package's forge release
serving different bytes than were validated, or Packagist listing another
commit than the tag names. `unknown` is
a service that could not be reached, which is neither progress nor breakage.

## Exit status<a id="exit-status"></a>

`0` only when every fact is `ok`, otherwise `1`. Mid-release a non-zero exit
is the normal answer, so a script that only wants the report should append
`|| true`. Whether the release is unfinished or broken is in the report, not
the exit code.

## What it needs<a id="what-it-needs"></a>

The version, and the release declaration for the repository, tag format and
index. With `--manifest` it also compares the recorded digests against what
the index serves and the recorded revision against the tag, which is the check
that catches artifacts built from the wrong commit.

For a [DokuWiki release](./dokuwiki.md#publish), the `release ZIP` row replaces
the index row. It stays `unknown` without `--manifest`. With it, the command
checks the ZIP entry and compares the GitHub assets against the manifest. Run
[verification](./verify.md#dokuwiki) to test the public download too.

For `index = "packagist"` the index row needs no manifest. It compares the
commit Packagist lists for the version with the commit the local tag names,
under the package name `composer.json` states at that commit, as
[`release verify`](./verify.md#packagist) does. Without a local tag the row is
`pending`; a version or package Packagist does not list is `pending` as well.

```text
ok       index              packagist lists foundata/identity_from_directory v2.2.1 at 2aba9008ce08
```

For a `composer` package with `--manifest`, the forge release row also compares
the files attached to the release with the manifest and the manifest file
itself, as
[`release verify`](./verify.md#packagist) does, since the forge release is
where the archive is served. A missing, altered or unexpected file is a
`problem`; a release that does not exist yet stays `pending`.

```text
ok       forge release      github has a release for v2.3.0 with the validated files
```

The remote asked about the tag is the one the current branch tracks, and
`origin` when the branch tracks nothing; `--remote NAME` names another one.

When every other step is `ok`, a missing forge release is checked up to three
more times, waiting five seconds between attempts. A version Packagist does not
list yet is checked the same way when every step before the index is `ok`.
Success stops the retries; API errors stop them with `unknown`. `--no-wait`
checks once.

Retries add at most 15 seconds of waiting each for Packagist and the forge,
plus HTTP request time. Progress goes to stderr unless `--quiet` is set; stdout
contains only the final report.

`--offline` queries neither the remote, the index nor the forge, and reports
those facts as `unknown`. Without it, an unreachable service degrades to
`unknown` on its own rather than failing the report. The forge request uses
the login described in
[How the forge is asked](./forge-release.md#how-the-forge-is-asked).
