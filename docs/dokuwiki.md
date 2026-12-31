# Releasing a DokuWiki plugin or template

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

DokuWiki uses a calendar date to identify an extension release. The descriptor,
changelog, Git tag and DokuWiki.org entry all use the same date. GitHub hosts
the installable ZIP. Run these steps from the extension repository with Git,
[release](../README.md#installation) and an authenticated GitHub CLI (`gh`)
available.


## Declare the extension<a id="declaration"></a>

Commit a [release declaration](./config.md) such as this `.releasing.toml`
alongside `CHANGELOG.md` and the extension descriptor.

```toml
repository = "foundata/dokuwiki-plugin-metaheaders"
ecosystem = "dokuwiki"
```

Keep exactly one of `plugin.info.txt` and `template.info.txt` at the repository
root. Its `base` names the installation directory. Its `date` gives the current
version. If a root `VERSION` file exists, it must contain the same date on a
single line. The tool updates both copies together and leaves an absent
`VERSION` file absent.

```sh
release config check
release changelog check
```

For the first release, a changelog with a `## [Unreleased]` heading and the
changes beneath it is enough. On subsequent releases, run
`release version check` too.


## Prepare the date and notes<a id="prepare"></a>

Use a new date later than the previous release. Replace the example date with
the day you intend to publish. If the descriptor already states that date, skip
the bump.

```sh
version=2026-12-31
release version bump "${version}"
release changelog release "${version}"
release version check --expect "${version}"
release changelog show "${version}"
git diff --check
git diff
```

The new heading is `## [2026-12-31]`. The changelog command adds the tag and
comparison links. Review and commit the descriptor, changelog and any updated
`VERSION` file together.


## Build and test the ZIP<a id="build"></a>

Use a fresh output directory outside the checkout. The build reads the committed
revision.

```sh
dist="../dist-${version}"
release build --out "${dist}" --expect "${version}"
release artifacts verify "${dist}/artifacts.json"
```

For the example above, the build produces
`dokuwiki-plugin-metaheaders-2026-12-31.zip` and `artifacts.json`. Every ZIP
path starts with `metaheaders/`. The build omits the release declaration, Git
metadata, common CI files and root test directories. Use `export-ignore` in
`.gitattributes` for other development files. Keep the descriptor, changelog and
any `VERSION` file in the export.

Check that the ZIP includes the runtime files, including any `.htaccess`,
`deleted.files` and sample configuration files. Test a fresh installation and an
upgrade from the previous release with this ZIP in DokuWiki's Extension Manager.
If a fix changes the commit, build and test again in a new directory.


## Publish and verify<a id="publish"></a>

Start with a clean checkout. Use the same manifest throughout. The GitHub
release carries the ZIP and manifest, so skip `release publish`.

```sh
release tag create "${version}" --manifest "${dist}/artifacts.json"
release push "${version}"
release forge release-create "${version}" --manifest "${dist}/artifacts.json"
release verify "${dist}/artifacts.json" --version "${version}"
release status "${version}" --manifest "${dist}/artifacts.json"
```

[Verification](./verify.md#dokuwiki) checks the published tag and downloads the
ZIP anonymously. After both checks succeed, copy the printed `lastupdate` and
`downloadurl` fields into the extension's DokuWiki.org entry. This is a manual
edit. Keep the URL pinned to that release.

If a step fails, inspect `release status` with the same version and manifest
before retrying. Once a release is public, use a later date for corrections.
