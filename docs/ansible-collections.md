# Releasing an Ansible collection

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The order below is the one the commands assume. Each step produces a result
the next one depends on, so a skipped step is a missing result rather than a
shortcut.

A collection differs from a Python package in three places: the version lives
in `galaxy.yml`, antsibull-changelog owns the changelog, and the artifact is
one tarball published to Ansible Galaxy. The declaration says so once and
every command follows.

## Table of contents<a id="toc"></a>

- [Declaring the release](#declaring-the-release)
- [What the release needs](#what-the-release-needs)
- [Before the release](#before-the-release)
- [The release](#the-release)
- [The changelog](#the-changelog)
- [The README on the Galaxy page](#the-readme-on-the-galaxy-page)
- [Why this order](#why-this-order)
- [If something goes wrong](#if-something-goes-wrong)

## Declaring the release<a id="declaring-the-release"></a>

A collection has no `pyproject.toml`, so the declaration lives in a
`releasing.toml`, or a `.releasing.toml`, beside `galaxy.yml`:

```toml
repository = "foundata/ansible-collection-example"
ecosystem = "ansible-collection"
```

That ecosystem sets `index = "galaxy"`, `version-files = ["galaxy.yml"]` and
`changelog = "antsibull"`. See [The release declaration](./config.md) for
everything else it can say.

Then keep the declaration out of the artifact, under whichever name it carries.
`ansible-galaxy collection build` reads `build_ignore` in `galaxy.yml` and knows
nothing about `export-ignore`, so a file listed only in `.gitattributes` still
ships. `.git` is the only dotfile the build drops on its own, so a
`.releasing.toml` needs the same entry as a `releasing.toml`:

```yaml
build_ignore:
  - ".gitattributes"
  - "releasing.toml"
```

`release config check` prints the effective declaration and fails on a file it
names but cannot find.

## What the release needs<a id="what-the-release-needs"></a>

- `ansible-galaxy`, which builds and publishes the collection.
- `uv` and the collection's Nox sanity prerequisites, including its container
  engine and required Python interpreters. See
  [Ansible sanity](./build.md#ansible-sanity).
- `antsibull-changelog`, which owns `changelogs/`. Only
  `release changelog release` calls it; the checks read the file directly.
- `gh` for the GitHub release entry, already authenticated.
- A Galaxy API token for the upload.

## Before the release<a id="before-the-release"></a>

Run the project's own gate first: `ansible-lint`, the sanity tests, molecule
and whatever else the collection verifies. `release build` additionally runs
the configured sanity sessions on the final release commit and refuses a
failed or skipped run. Product and installed-artifact acceptance remain the
collection's responsibility.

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

# 3. Run sanity on the committed revision and build from it. The build also
#    prepares the README inside the export for Galaxy.
release build --out "../dist-${version}" --expect "${version}"

# Complete the collection's required installed-artifact acceptance with this
# exact archive before continuing. Keep its checksum with the results.

# 4. Tag the revision that was built, then publish branch and tag together.
release tag create "${version}" \
  --manifest "../dist-${version}/artifacts.json"
release push "${version}"

# 5. Publish exactly the file that was validated. ansible-galaxy names the
#    token variable after the server, so the list, the URL and the token
#    belong together; "galaxy" is a label of your choosing.
export ANSIBLE_GALAXY_SERVER_LIST=galaxy
export ANSIBLE_GALAXY_SERVER_GALAXY_URL=https://galaxy.ansible.com/api/
printf 'Galaxy API token: '
read -rs ANSIBLE_GALAXY_SERVER_GALAXY_TOKEN
printf '\n'
export ANSIBLE_GALAXY_SERVER_GALAXY_TOKEN
release publish "../dist-${version}/artifacts.json"
unset ANSIBLE_GALAXY_SERVER_GALAXY_TOKEN

# 6. Create the forge release entry from the changelog and the manifest.
release forge release-create "${version}" \
  --manifest "../dist-${version}/artifacts.json"

# 7. Verify what Galaxy and the forge now serve.
release verify "../dist-${version}/artifacts.json"

# At any point, ask where the release stands.
release status "${version}" --manifest "../dist-${version}/artifacts.json"
```

## The changelog<a id="the-changelog"></a>

antsibull-changelog collects fragments and writes
`changelogs/changelog.yaml`; the commands read that file and never edit it.

`release changelog check` needs `--version X.Y.Z` here, because the question
for a collection is whether the file records that release, not whether a
Markdown structure is consistent:

```sh
release changelog check --version "${version}"
```

`release changelog show X.Y.Z` renders the recorded entry as Markdown, with
the section titles set in `changelogs/config.yaml`. That is the same text
`forge release-create` attaches, so the release entry cannot drift from the
changelog. reStructuredText inline literals become code spans; other markup is
passed through as written.

## The README on the Galaxy page<a id="the-readme-on-the-galaxy-page"></a>

Galaxy renders the collection's `README.md`, where a repository-relative link
resolves against galaxy.ansible.com and breaks. `release build` prepares the
document inside the export, so the shipped README carries absolute URLs at the
version's tag while the committed one keeps the relative links that work on
the forge. Nothing has to be restored afterwards. Galaxy shows a Mermaid
diagram as code, so its block becomes an image there; see
[Optional Mermaid images](./markdown.md#optional-mermaid-images).

A collection whose roles carry their own READMEs can prepare those too; see
`readmes` in [The release declaration](./config.md).

## Why this order<a id="why-this-order"></a>

The build runs sanity after the commit and before packaging. Its manifest
binds the passing evidence to that revision and the archive's digest; Galaxy
publication refuses missing or mismatched evidence. The artifact cannot
contain an uncommitted file. Passing the manifest to `tag create` closes the
window between the two: a commit made in it leaves the tree clean and
`galaxy.yml` correct, so only the manifest's source revision can tell that the
tag would name something no artifact came from.

A version can be uploaded to Galaxy only once, and a published version cannot
be replaced. Step 5 uploads the file whose digest the build recorded and step
7 checks that Galaxy serves that same digest.

## If something goes wrong<a id="if-something-goes-wrong"></a>

Run `release status` with the version and, if available, the manifest to
identify the unfinished or broken steps.

If no artifact has been uploaded and no forge release exists, fix the problem
and repeat from the affected step. Source changes need a new commit and build,
which reruns sanity, followed by the required installed-artifact acceptance;
delete the old build directory first, since `build` refuses to write into an
existing one. If a tag already names the old commit, delete it before tagging
the rebuilt revision:

```sh
release tag delete "${version}"   # local and remote
```

If the artifact has been uploaded or a forge release exists, keep the tag and
validated artifact. For an interrupted publication of a correct artifact, resume
the missing steps, such as creating the forge release, then run verification. If
the published content is wrong, the version is spent: prepare a new patch
version instead of rebuilding or retagging that version.
