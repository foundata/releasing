# Artifacts

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The `artifacts` commands inspect built distributions without extracting them:
wheels, source distributions, Ansible collection tarballs, Composer archives and
DokuWiki ZIPs. The checks cover the defects these projects have shipped before:
an index page whose relative links were never rewritten, and a wheel carrying a
tool cache directory.

## Table of contents<a id="toc"></a>

- [`release artifacts check FILE...`](#artifacts-check)
- [`release artifacts manifest FILE... --out artifacts.json`](#artifacts-manifest)
- [`release artifacts verify artifacts.json`](#artifacts-verify)

## `release artifacts check FILE...`<a id="artifacts-check"></a>

Fails, naming every problem, when any file:

- carries another version in its metadata or its file name than expected;
- has a Markdown description (the index page) with repository-relative link
  or image destinations, found by the same Markdown parser `release markdown
  prepare` uses;
- contains a tool cache, `__pycache__`, bytecode, a `.git` directory, editor or
  patch leftovers;
- contains an absolute path, a `..` component or a symbolic link.

Filename checks compare the version field, not a substring: a `1.0.0`
release cannot carry a file named for `11.0.0` or `1.0.0rc1`. Python filenames
are parsed with `packaging`; wheel build tags are separate from the version.
Collection filenames retain the full version after the namespace and name,
including any prerelease suffix.

Source distributions and collection tarballs must have non-empty descriptions.
An empty wheel description is accepted; a whitespace-only description still
fails. Python descriptions declared as a non-Markdown content type are treated
as absent by these checks.

The expected version is `--version`, or otherwise the version the project's
sites state (`release version check`). With a project, every declared
distribution name must have an artifact. For collection tarballs the README
named in `MANIFEST.json` is the description.

A `.tar.gz` without `MANIFEST.json` or `PKG-INFO` but with a `composer.json`
in its top directory is a Composer archive, as
[`release build`](./build.md#composer-archives) writes one. It must unpack to
exactly one directory, the top directory itself must be one, and its
`composer.json` must name the package as `vendor/name`. The version is the
`version` that file states, read without a leading `v`; a file that states
none passes, since Composer takes the version from the tag. The file name must
start with the top directory and a hyphen and end in the version, so
`identity_from_directory-v2.3.0.tar.gz` carries 2.3.0. A Composer archive has
no description: Packagist renders the README from the repository.

A [DokuWiki ZIP](./dokuwiki.md#build) contains one extension. Every path must
start with the directory named by `base` in the descriptor. The descriptor date,
optional `VERSION` and filename must agree. Use `--version YYYY-MM-DD` to check
a ZIP without a declaration.

## `release artifacts manifest FILE... --out artifacts.json`<a id="artifacts-manifest"></a>

Checks the supplied files, then records the SHA-256 and size of every file.
Unlike `artifacts check` with a project declaration, this command does not
require an artifact for every declared distribution:

```json
{
  "schemaVersion": 1,
  "generator": "releasing",
  "repository": "foundata/example",
  "version": "1.2.3",
  "sourceRevision": "…",
  "created": "2026-09-20T10:00:00+00:00",
  "artifacts": [
    { "filename": "example-1.2.3-py3-none-any.whl", "sha256": "…", "size": 12345 }
  ]
}
```

`--revision` records the commit the files were built from. `--dry-run`
shows the manifest it would record and writes no file. A gate that calls
`releasing.artifacts.dump_manifest()` directly can add producer-specific
top-level keys through its `extra` argument, for example the revision of a guide
the gate implements; they may not shadow the standard keys, and readers of the
standard shape ignore them. The manifest is never overwritten. `release build`
writes it as part of every build; other gates that produce a JSON file with the
same `artifacts` list can be verified with the same tools. Digests are bare
hexadecimal, the spelling package indexes serve; an algorithm prefix such as
`sha256:<hex>` is refused. A manifest without a `version` needs `--version`
when verifying.

Artifact filenames must be unique, non-empty basenames, not paths. Absolute
paths, directory components, Windows drive or stream names and NUL bytes are
refused, including in manifests produced by other tools.

Ansible builds also write the reserved `ansibleSanity` field with the passed
session names, source revision, tool versions and artifact digests. The library
exposes it as `Manifest.ansible_sanity`. Unknown extra fields remain ignored,
but malformed sanity evidence is refused. The `artifacts manifest` command
cannot create this evidence: use [the build gate](./build.md#ansible-sanity).
Galaxy publication requires it; artifact verification alone checks file
integrity and does not certify a sanity run.

## `release artifacts verify artifacts.json`<a id="artifacts-verify"></a>

Fails when a listed file is missing or altered, or when an unlisted wheel or
tarball lies beside the manifest. When the manifest lists both `X` and
`X.sha256`, the checksum file must hold one line in the format of `sha256sum`
that names `X` by its plain file name and states the digest the manifest
records for it. A symbolic link is accepted only when its
target stays inside that directory; an external target is rejected before its
contents are read. Run it directly before uploading, so exactly the validated
bytes are published. Publication commands apply the same verification.
