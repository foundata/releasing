# Releasing a Composer package

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The order below is the one the commands assume. Each step produces a result
the next one depends on, so a skipped step is a missing result rather than a
shortcut.

A Composer package, such as a Roundcube plugin, is published by
[Packagist](https://packagist.org/), which reads it from the repository at the
release tag; nothing is uploaded there. For whoever installs without Composer,
`release` packs the tagged tree into an archive, attaches it and its checksum
to the forge release, and tells Packagist to read the new tag.

A PHP repository has no Python project to hold `releasing` as a development
dependency, so run `release` as an installed tool, for example after
`uv tool install releasing`.

## Table of contents<a id="toc"></a>

- [Declaring the release](#declaring-the-release)
- [What the release needs](#what-the-release-needs)
- [Before the release](#before-the-release)
- [The release](#the-release)
- [The archive](#the-archive)
- [Why this order](#why-this-order)
- [If something goes wrong](#if-something-goes-wrong)

## Declaring the release<a id="declaring-the-release"></a>

The declaration goes into `.releasing.toml` or `releasing.toml` at the
repository root, beside `composer.json`:

```toml
repository = "foundata/roundcube-plugin-identity-from-directory"
ecosystem = "composer"
```

That ecosystem sets `index = "packagist"`, `version-files = ["composer.json"]`
and a Keep a Changelog `CHANGELOG.md`. Commit the declaration: the build and
`tag create` read it from the committed revision. It ships in the archive
unless `export-ignore` in `.gitattributes` keeps it out, which the release does
not mind. See [The release declaration](./config.md) for everything else it
can say.

The version lives in the `"version"` key at the top level of `composer.json`,
written with a `v` the way the tag is:

```json
{
    "name": "foundata/identity_from_directory",
    "version": "v2.3.0"
}
```

`release version bump` replaces only the number and keeps the `v`; every
comparison reads the version after it. See [Version sites](./version.md). The
tags are `v2.3.0` and so on, the default `tag-format`.

Packagist names the package after the `name` in `composer.json`, which may
differ from the repository's name, as `foundata/identity_from_directory` and
`foundata/roundcube-plugin-identity-from-directory` do. `verify` and `status`
read it from `composer.json` at the release tag, never from a second key.

`release config check` prints the effective declaration and fails on a file it
names but cannot find.

## What the release needs<a id="what-the-release-needs"></a>

- `gh` for the GitHub release entry, already authenticated.
- Push access to the remote the release branch tracks.
- The package submitted to Packagist once, at
  <https://packagist.org/packages/submit>, and a user who maintains it there.
- That user's name and safe API token in a file only you can read, named by
  `PACKAGIST_TOKEN_PATH`; see
  [The Packagist credential](./publish.md#packagist-credential).

## Before the release<a id="before-the-release"></a>

Run the project's own checks first, such as its unit tests on the lowest and
the newest supported PHP version. `release` does not replace them and knows
nothing about them.

Decide the version according to [Semantic Versioning](https://semver.org/).

## The release<a id="the-release"></a>

```sh
version="<major.minor.patch>"

# 1. Move the version and the changelog to the new release.
release version bump "${version}"
release changelog release "${version}"

# 2. Review and commit. The tag will name this commit.
git diff
git add --all
git commit -m "release: prepare ${version}"
git status --short

# 3. Build the archive and its checksum from the committed revision.
release build --out "../dist-${version}" --expect "${version}"

# 4. Tag the revision that was built, then publish branch and tag together.
release tag create "${version}" \
  --manifest "../dist-${version}/artifacts.json"
release push "${version}"

# 5. Tell Packagist to read the tag. The file holds USERNAME:API_TOKEN.
export PACKAGIST_TOKEN_PATH="${HOME}/.config/packagist-token"
release publish "../dist-${version}/artifacts.json"

# 6. Create the forge release entry with the archive and its checksum.
release forge release-create "${version}" \
  --manifest "../dist-${version}/artifacts.json"

# 7. Verify what Packagist lists and what the forge release carries.
release verify "../dist-${version}/artifacts.json"

# At any point, ask where the release stands.
release status "${version}" --manifest "../dist-${version}/artifacts.json"
```

Step 5 sends one request,
`POST https://packagist.org/api/update-package`, with the credential in its
`Authorization` header only; its narration and its `--dry-run` show the token
as `********`. It is sent on every release, also where a GitHub hook tells
Packagist about each push, because a hook that missed one leaves the release
unlisted without anyone noticing. Packagist's safe API token is enough for it.
See [Notifying Packagist](./publish.md#packagist).

Step 6 hands the manifest, the archive and the checksum file to one
`gh release create` call. `gh` creates such a release as a draft, uploads
every file and publishes the release only then, so it never appears with a
file missing. See [The forge's release entry](./forge-release.md).

Step 7 checks that the remote holds the tag, that Packagist lists the version
at the commit the tag names, that the forge release carries exactly the
manifest and the files it records with the same SHA-256, and that the forge
reports the tag as its latest release. See
[Verifying a published release](./verify.md#packagist).

## The archive<a id="the-archive"></a>

```text
../dist-2.3.0/
├── artifacts.json
├── identity_from_directory-v2.3.0.tar.gz
└── identity_from_directory-v2.3.0.tar.gz.sha256
```

The archive is the committed tree as `git archive` exports it, so
`export-ignore` in `.gitattributes` keeps development files such as tests out
of it. Every member lies below one directory, the part of the package name
after the slash, `identity_from_directory/` here, which is the directory
Roundcube expects a plugin in. `archive-prefix` in the declaration names
another one. The file name is that directory and the release tag. Its README
is the repository's own: Packagist renders the README from the repository, so
nothing is prepared.

The checksum file holds one line in the format of `sha256sum`, with the plain
file name, so this works wherever both files are downloaded to:

```sh
sha256sum -c identity_from_directory-v2.3.0.tar.gz.sha256
```

The build checks the archive before recording it: one top directory, no link,
absolute path or `..`, a `composer.json` naming the package, and a version, if
it states one, that is the release's. `artifacts.json` records both files with
their digests and sizes and the commit they came from, and
`release artifacts verify` also checks that the checksum file states the
archive's digest.

The same tag packs to the same bytes. Every header comes from the commit: its
time on every member and in the gzip header, owner `root` with id 0, the modes
`git archive` writes by default, and the members in the order `git archive`
writes them. Neither the build machine's clock, user, umask or temporary
directory nor Git's `tar.umask` reaches the archive. The compressed bytes
also depend on the zlib that Python uses, so another interpreter build can
compress the identical tar differently; the tar inside stays the same.

## Why this order<a id="why-this-order"></a>

The build runs after the commit and before the tag, as for
[a Python package](./python-packages.md#why-this-order): a failing build leaves
no tag to delete, and the manifest given to `tag create` makes sure the tag
names the commit the archive came from.

Packagist reads the tag, not the archive, and a notification can be sent again
at no cost; the forge release is created once and spends the version. Notifying
first means a credential problem is found before that point. `verify` runs last
because it asks what Packagist and the forge now serve.

## If something goes wrong<a id="if-something-goes-wrong"></a>

Run `release status` with the version and the manifest to identify the
unfinished or broken steps.

Before the tag is pushed, fix the problem, commit and repeat from the build;
delete the old build directory first, since `build` refuses to write into an
existing one.

After the tag is pushed but before a forge release exists, a tag that names
the wrong commit can still be removed:

```sh
release tag delete "${version}"   # local and remote
```

Packagist may already list the version at that commit; the notification sent
after the new tag is pushed asks it to read the tag again. After a forge
release exists, the version is spent: use a new patch version.

A lost build directory before step 6 is rebuilt from the same commit, which
gives the same archive on the same machine. A notification that got no answer
may still have arrived; sending it again is harmless.
