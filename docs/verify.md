# Verifying a published release

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

`release verify` checks the published artifacts and the forge release, stopping
at the first failure. For PyPI, it also checks an isolated installation. A
project that uploads nothing verifies its tag instead of artifacts; see
[A release that is a tag](#a-release-that-is-a-tag). A Composer package is
verified against the commit Packagist lists; see
[A release Packagist reads](#packagist).

```sh
release verify "../dist-${version}/artifacts.json"
```

First, the index has to serve the validated files. Every manifest file for the
selected distribution must be published with the same SHA-256, and the index
must serve no other file for that distribution and version. This compares the
bytes that were built and checked against
the bytes the index hands to users, which a version number alone cannot do.
PyPI reports a digest per file; Ansible Galaxy reports one for the collection
artifact.

For PyPI only, an isolated install then has to report the version.
`uv run --isolated --no-project --refresh-package NAME --with NAME==VERSION`
installs the published distribution into a throwaway environment and reads its
installed metadata. The index listing is refreshed rather than taken from the
local cache, because this check runs moments after an upload, when a cached
listing still predates the version and the resolver would report it as
nonexistent. `--no-install` skips this step; the index and forge checks still
require network access. Ansible Galaxy verification does not install the
collection.

Finally, the forge has to report the version's tag as its latest release. That
catches a release someone forgot to create, or left as a draft.

`--distribution` selects which name to query and which manifest entries to
compare when a manifest holds several distributions, such as a workspace
releasing two packages. Run the command once per distribution to verify the
whole workspace. A single distribution is inferred from the artifact names;
Python names match regardless of case or hyphen, underscore and dot spelling.
The manifest needs no additional fields and the local artifacts are not needed.
`--version` supplies the version for a compatible manifest without one, or
asserts which version the manifest records, so a stale manifest cannot be
verified by accident.

## A DokuWiki ZIP<a id="dokuwiki"></a>

For a [DokuWiki extension](./dokuwiki.md), supply the build manifest. The
command checks the annotated tag locally and on the remote, the tagged commit
against the manifest, the GitHub release assets and the latest release tag. It
downloads the public ZIP without authentication and compares its SHA-256 digest
with the build manifest. Only then does it print `lastupdate` and the
version-specific `downloadurl` for the manual directory update.

## A release that is a tag<a id="a-release-that-is-a-tag"></a>

A `source-repository` with `index = "none"` publishes no artifact, so there is
no index to ask and the command takes no manifest. The tag is the release, and
the checks are what that leaves to verify: the release tag exists here as an
annotated tag with the project's message, the remote holds the identical tag
object, and the forge reports it as latest.

```sh
release verify --version "${version}"
```

Without `--version`, the newest released section of the changelog names the
release. The remote is the one the current branch tracks, and `origin` when
the branch tracks nothing; `--remote NAME` names another one.

The command only reads. It creates no release and uploads nothing. The forge
request uses a token from the environment, the logged-in `gh`, or goes
anonymous, in that order; see
[How the forge is asked](./forge-release.md#how-the-forge-is-asked).

## A release Packagist reads<a id="packagist"></a>

Packagist serves no file of its own: it reads the repository at the tag. For
`index = "packagist"` the command checks that the release tag is published as
for [a release that is a tag](#a-release-that-is-a-tag), that Packagist lists
the version at the commit that tag names, that the forge release carries the
files a given manifest records, and that the forge reports the tag as latest.

```sh
release verify --version "${version}"
release verify "../dist-${version}/artifacts.json"
```

The package name is the `name` that `composer.json` at the repository's root
states at the tagged commit, because Packagist takes it from there. The command
reads
[Packagist's metadata of tagged versions](https://packagist.org/apidoc#get-package-metadata-v2),
`https://repo.packagist.org/p2/VENDOR/PACKAGE.json`, restores the entries
Packagist stores as changes from the one before, and finds the version with or
without a leading `v`, since Packagist spells it the way the tag or the
`version` in `composer.json` does. The entry's `source.reference` must be the
tag's commit.

Packagist reads the repository after [the notification](./publish.md#packagist)
rather than while answering it. A version it does not list yet is therefore
asked for again up to six more times, ten seconds apart, before the command
gives up; a package it does not know at all is reported with the address that
submits it.

The manifest is optional here. It names the version, and the revision it
records must be the tag's commit. Without a manifest, `--version` names the
version, and without either, the version sites do. `--distribution` and
`--no-install` do not apply.

With a manifest, the forge release has to carry the files it records, because
the forge release is what serves the archive
[`release build`](./build.md#composer-archives) made. Every file the manifest
names, and the manifest file itself, must be attached with the same SHA-256,
which GitHub reports per asset, and no other file may be attached beside them.
This runs after the Packagist check and before the latest-release check:

```text
» GET https://api.github.com/repos/OWNER/NAME/releases/tags/v2.3.0 → 200
» Verified the github release v2.3.0 carries the validated files
```

An asset GitHub reports no digest for, as for files uploaded before it began
to record them, fails the check rather than passing unverified.
