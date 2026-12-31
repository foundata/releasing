# The release declaration

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

Project-aware `release` commands share one declaration: the facts that differ
between projects, stated once. It lives in `[tool.releasing]` of
`pyproject.toml`. A repository without a `pyproject.toml` uses the same keys at
the top level of a `releasing.toml` beside it, or of a `.releasing.toml` where
the configuration belongs with the other dotfiles. Both names are read and mean
the same thing. Exactly one file may declare it; where two do, the refusal
names them both instead of a search order picking one.

`release config check` loads the declaration, applies every default, verifies
that every file it names exists and prints the effective values. The
`version`, `changelog`, `build`, `tag` and `verify` commands also load and
validate it. Loading never runs Git or another program, so it works in an
exported source tree.

`release build` and `release tag create` check a committed revision in its
`git archive` export, but read that revision's declaration from the commit
itself. `export-ignore` in `.gitattributes` may therefore keep the
declaration file out of archives, together with the other repository
mechanics; the files the declaration names are still checked in the export.

The declaration must be a regular file, in the working tree and in the commit.
A symbolic link is refused: it may name a file outside the revision, even
outside the repository, and the release would follow whatever that file holds.

`markdown prepare` and `artifacts verify` run without a declaration.
`artifacts check` and `artifacts manifest` load it only when `--version` is
omitted; supplying that option makes the artifact operations independent of
the project configuration.

## Table of contents<a id="toc"></a>

- [Keys](#keys)
  - [`readmes`](#readmes)
  - [`dependency-pins`](#dependency-pins)
  - [`allowed-attribution`](#allowed-attribution)
  - [`contact`](#contact)
- [Examples](#examples)

## Keys<a id="keys"></a>

|          Key          |          Default          | Meaning |
| :-------------------- | :------------------------ | :------ |
| `repository`          | required                  | `owner/name` on the forge. |
| `forge`               | `github`                  | Where tags and releases live. |
| `ecosystem`           | `python`                  | `python`, `ansible-collection`, `composer`, `dokuwiki` or `source-repository`. |
| `index`               | by ecosystem              | `pypi`, `galaxy`, `packagist` or `none`. |
| `version-files`       | by ecosystem              | Files carrying the version, relative to the project root. |
| `changelog`           | by ecosystem              | A Keep a Changelog file, or `antsibull` for antsibull-changelog. |
| `tag-format`          | `v{version}`              | Tag name template; must contain `{version}`. |
| `tag-message`         | `version {version}`       | Annotated tag message; may use `{version}` and `{tag}`. |
| `dependency-pins`     | none                      | Requirements whose lower bound follows the project's version. |
| `readmes`             | one entry for `README.md` | Documents prepared for the index; unavailable for `composer` and `dokuwiki`. |
| `allowed-attribution` | none                      | Tool attributions the project carries on purpose; see below. |
| `archive-prefix`      | from `composer.json`      | For `composer` only: the directory every member of the archive lies below; see below. |
| `contact`             | none                      | One mail address that every HTTP request for the project carries; see below. |

Ecosystem defaults:

|      Ecosystem       |   `index`   |   `version-files`    | `changelog` |
| :------------------- | :---------- | :------------------- | :---------- |
| `python`             | `pypi`      | `["pyproject.toml"]` | `CHANGELOG.md` |
| `ansible-collection` | `galaxy`    | `["galaxy.yml"]`     | `antsibull` |
| `composer`           | `packagist` | `["composer.json"]`  | `CHANGELOG.md` |
| `dokuwiki`           | `none`      | detected             | `CHANGELOG.md` |
| `source-repository`  | `none`      | `[]`                 | `CHANGELOG.md` |

A [DokuWiki extension](./dokuwiki.md) uses `index = "none"` and
`tag-format = "{version}"`. GitHub hosts the ZIP. The tool detects the
descriptor and optional `VERSION` file. Omit `version-files`, `dependency-pins`
and `readmes`. The changelog must be Markdown.

A `source-repository` is released as its tag: nothing is built or uploaded,
and consumers take the repository at that tag. It has no version site by
default, so its version is the newest released section of the changelog;
`version-files` may still name a file when the repository keeps one. See
[Releasing a source repository](./source-repositories.md).

A `composer` package is published by Packagist, which reads it from the
repository at the release tag; `release publish` only tells Packagist to look,
see [Notifying Packagist](./publish.md#packagist). Packagist names the package
after the `name` in the `composer.json` at the repository's root, so `verify`
and `status` read the name from that file at the release tag rather than from a
key here. The package name and the repository name may differ, as
`foundata/identity_from_directory` and
`foundata/roundcube-plugin-identity-from-directory` do.

`release build` packs a `composer` package's tree into
`PREFIX-TAG.tar.gz`, every member below `PREFIX/`, and writes its checksum
beside it; see [Releasing a Composer package](./composer-packages.md). The
prefix is the part of that `name` after the slash, read from the
`composer.json` of the revision being built, so `identity_from_directory` for
the package above. `archive-prefix` names another directory. It must be one
directory name of letters, digits, `.`, `_` and `-` that starts and ends with a
letter or digit, so it cannot climb out of the directory the archive is
unpacked in, and it is refused for every other ecosystem.

Unknown keys are rejected, so a misspelled key cannot silently fall back to a
default. Paths must be relative, inside the project and without `..`.

### `readmes`<a id="readmes"></a>

An array of tables, one per document that ships in an artifact:

|        Key        |      Default       | Meaning |
| :---------------- | :----------------- | :------ |
| `source-path`     | `README.md`        | The document's path relative to the project root. |
| `ref`             | `refs/tags/{tag}`  | Git ref used in the rewritten URLs; may use `{version}` and `{tag}`. |
| `simplify-badges` | `false`            | Replace linked Markdown images with text links. |
| `collapse-header` | `false`            | Collapse the `project-readme-header` block into one line. |
| `mermaid-images`  | `true`             | Replace Mermaid code blocks with images, for PyPI and Ansible Galaxy alike; see [Optional Mermaid images](./markdown.md#optional-mermaid-images). `false` keeps them as code. |
| `kroki-url`       | `https://kroki.io` | The Kroki service that draws those images, for example a self-hosted one. |
| `copies`          | none               | Paths the prepared document is copied to inside the export. |

The tag ref is the default because the index page of version X should link to
the files of version X. The tag is pushed with the release, or the artifacts are
never uploaded.

A `composer` package prepares no document: Packagist renders the README from
the repository, and the archive keeps the committed one. It needs no
`README.md`, and the key is refused for it, so a declaration cannot list
documents its build never reads.

### `dependency-pins`<a id="dependency-pins"></a>

An array of tables with `file` and `name`. On a version bump, the lower bound
of the named requirement in that file is raised to the new version. This
encodes a lockstep release of workspace members, such as a frontend package
that requires its own engine version or newer.

### `allowed-attribution`<a id="allowed-attribution"></a>

Before `tag create`, `push` and `forge release-create` publish anything, they
read the commits that would become public and that the remote does not have
yet, and refuse a commit whose author or committer is a known tool identity,
whose `Co-authored-by:` names one, that carries an `Assisted-by:` trailer, or
that says it was generated with a tool. A commit message records the work, and
an unpushed message can still be amended for nothing; a published one only
through a history rewrite, which is why the check stops at what the remote
already has.

A project bound by a policy that requires such a disclosure, such as the
[Ansible Community Policy for AI-Assisted Contributions](https://docs.ansible.com/ansible/latest/community/ai_policy.html),
names what it allows here instead of turning the check off. An entry is a rule
name, which allows every value of that rule, or a rule name and a regular
expression, which allows the values that expression finds:

```toml
# Allow the whole rule: any Assisted-by: trailer.
allowed-attribution = ["assisted-by"]

# Or only the values the expression finds, here a disclosure without an
# address. A forge credits a person by the address in the line, so a
# disclosure that names none stays a note in the message.
allowed-attribution = ["assisted-by: ^[^<]*$"]
```

The rules are `identity`, `co-authored-by`, `assisted-by` and
`generated-with`. A pattern is Python's regular-expression syntax, matched
case-insensitively anywhere in the value; it is only ever compiled, never run
as a command, and an expression that does not compile is a declaration error
rather than a rule that silently matches nothing. An entry naming an unknown
rule is refused for the same reason.

`--allow-tool-attribution` permits everything for one invocation and names in
a warning what it let through.

### `contact`<a id="contact"></a>

Every HTTP request `release` makes names the tool and its version in its
`User-Agent` header, `foundata-releasing/X.Y.Z`. `contact` adds one mail
address in the form
[Packagist's API documentation](https://packagist.org/apidoc#best-practices)
asks clients for, so a service can reach whoever runs the release instead of
blocking an address:

```toml
contact = "releases@example.com"
```

```text
User-Agent: foundata-releasing/X.Y.Z (mailto=releases@example.com)
```

The address goes out with every HTTP request the tool makes for that project:

- to PyPI and Ansible Galaxy from `verify` and `status`;
- to Packagist from `publish`, `verify` and `status`;
- to the GitHub API from `tag create`, `tag check`, `tag delete`,
  `forge release-create`, `verify` and `status`;
- to Quay from `quay description-set`, when the repository it reads has a
  declaration.

Without the key, no address is sent. The programs `release` runs send their
own `User-Agent` and no address: `uv`, `ansible-galaxy`, `git`, and `gh`, which
answers the GitHub questions when it is logged in and neither `GH_TOKEN` nor
`GITHUB_TOKEN` is set.

The value must be one plain address, `local@host.example`: no display name,
angle brackets, comment, list or `mailto:` prefix, and only ASCII. Anything
else is refused, because the address goes into a header as it stands.

## Examples<a id="examples"></a>

A repository released as its tag, declared in `.releasing.toml` beside a
development-only `pyproject.toml` whose version is not the project's:

```toml
repository = "foundata/ansible-skeletons"
ecosystem = "source-repository"
```

A single-package Python project:

```toml
[tool.releasing]
repository = "foundata/ansible-docsmith"
version-files = ["pyproject.toml", "src/ansible_docsmith/__init__.py"]
```

A uv workspace releasing two packages in lockstep:

```toml
[tool.releasing]
repository = "foundata/scanmole"
version-files = [
  "packages/scanmole/pyproject.toml",
  "packages/scanmole-gui/pyproject.toml",
]
dependency-pins = [
  { file = "packages/scanmole-gui/pyproject.toml", name = "scanmole" },
]

[[tool.releasing.readmes]]
copies = ["packages/scanmole/README.md", "packages/scanmole-gui/README.md"]
```

A Composer package, in `releasing.toml` beside its `composer.json`:

```toml
repository = "foundata/roundcube-plugin-identity-from-directory"
ecosystem = "composer"
```

The same package, naming the address Packagist, GitHub and the other services
may write to about the tool's requests:

```toml
repository = "foundata/roundcube-plugin-identity-from-directory"
ecosystem = "composer"
contact = "releases@example.com"
```

The same package with its archive unpacking to `identity-plugin/` instead:

```toml
repository = "foundata/roundcube-plugin-identity-from-directory"
ecosystem = "composer"
archive-prefix = "identity-plugin"
```

An Ansible collection, in `releasing.toml` (or `.releasing.toml`):

```toml
repository = "foundata/ansible-collection-linux"
ecosystem = "ansible-collection"

[[readmes]]
collapse-header = true
simplify-badges = true

[[readmes]]
source-path = "roles/auto_update/README.md"
```
