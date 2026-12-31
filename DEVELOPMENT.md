# Developing release helpers

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

Use this guide to change, test and release the `releasing` Python package and
its `release` command. To release another project, start with the
[release guides](./README.md#release-guides).

The package supports Python 3.11 through 3.14. Projects targeting Debian 12 need
Python 3.11.


## Table of contents<a id="toc"></a>

- [Setup and checks](#setup-and-checks)
  - [Release checks](#release-checks)
  - [Markdown configuration](#markdown-config)
- [Glossary](#glossary)
- [Shell checks](#shell-checks)
- [Checking on Windows](#checking-on-windows)
- [Dependencies](#dependencies)
  - [Markdown parsing](#markdown-parsing)
  - [Changing dependency versions](#dependency-versions)
- [Coverage](#coverage)
- [Test layout](#test-layout)
  - [Unit and integration tests](#test-suites)
  - [Fixtures](#fixtures)
  - [Portable tests](#portable-tests)
  - [Markdown tests](#markdown-tests)
- [Corpus maintenance](#corpus-maintenance)
- [Releases](#releases)
  - [Recovering an interrupted release](#recovery)
  - [Updating consuming projects](#consumers)
- [Licensing and commits](#licensing-and-commits)

## Setup and checks<a id="setup-and-checks"></a>

Run these commands from the repository root with Git and uv on your path. On
Windows, follow [Checking on Windows](#checking-on-windows) first. On Linux,
create the development environment and run the unit tests.

```sh
uv sync --locked --python 3.11
uv run --locked pytest tests/unit
```

`uv sync` installs the package in editable mode. Run
`uv run --locked release --help` to try the command with your changes. The
`--locked` flag prevents uv from running against a stale lockfile.

While working, run the checks relevant to your change. The full test suite
builds sample projects and workspaces in temporary directories. It never uploads
artifacts or runs another project's release checks.

```sh
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy
uv run --locked mypy --platform win32
uv run --locked python tests/check_markdown.py
uv run --locked pytest --cov --cov-report=term-missing
uv run --locked --python 3.11 pytest
uv run --locked --python 3.12 pytest
uv run --locked --python 3.13 pytest
uv run --locked --python 3.14 pytest
uv run --locked --isolated --python 3.11 python tests/check_dependency_floors.py
git diff --check
```

Run the commands above sequentially. Selecting a different Python version for
the shared development environment replaces it. The dependency floor check uses
its own isolated environment.

Apply Python lint fixes before formatting.

```sh
uv run --locked ruff check --fix .
uv run --locked ruff format .
uv run --locked python tests/check_markdown.py --format
```

The last command formats all Markdown covered by the
[Markdown check](#markdown-config). Review the diff before committing.


### Release checks<a id="release-checks"></a>

Before a release, run [`scripts/release-check.sh`](./scripts/release-check.sh)
on Linux with Bash, Git, uv, ShellCheck, shfmt and checkbashisms available.
Commit or stash tracked changes first. The script checks tracked files against
`HEAD` and uses `uv python install` to ensure the selected interpreters are
available.

```sh
scripts/release-check.sh            # the full release gate
scripts/release-check.sh 3.12       # limit the matrix while iterating
```

The script runs the following checks in order and stops at the first failure.

1. Check the release declaration, version and changelog, then run Ruff, mypy
   (including the Windows target), the Markdown check and shell checks once.
2. Run pytest in an isolated environment for each selected Python version. The
   default matrix covers 3.11 through 3.14.
3. Test the [minimum dependency versions](#dependencies) on Python 3.11, even if
   you selected a different interpreter for the matrix.
4. Build the committed revision once with `release build`. Install the wheel in
   a fresh environment for each selected interpreter and test it outside the
   checkout. The installed package must report the declared version. Its command
   must accept both distributions and reject a wheel with a relative README
   link.

The script removes its temporary build on exit. [Release step 4](#releases)
builds the files you publish from the subsequent release preparation commit.


### Markdown configuration<a id="markdown-config"></a>

`tests/check_markdown.py` runs rumdl with [`.rumdl.toml`](./.rumdl.toml)
explicitly so other configurations cannot affect the result. It excludes
`tests/fixtures` because formatting the corpus snapshots or their expected
output would invalidate the comparisons.

The file matches the configuration in the foundata Markdown guide.
`tests/unit/test_dependencies.py` compares them byte for byte when the
guidelines checkout is beside this repository or at `FOUNDATA_GUIDELINES`.
Otherwise the test skips.

When the guide changes, use
[`tools/markdown-config-drift.sh`](./tools/markdown-config-drift.sh) to find
stale copies across foundata repositories. The container drill checks its own
copy in `hack/check.sh` using the same checkout convention. Ansible collections
and skeletons lack that check.

```sh
tools/markdown-config-drift.sh            # every repository beside this one
tools/markdown-config-drift.sh -t ~/git   # somewhere else
tools/markdown-config-drift.sh -w         # rewrite the stale copies
```

`-w` overwrites each stale copy with the guide's block and keeps the file's
mode; it commits nothing, so each repository's commit stays a deliberate step.

Directories named `tmp`, `.nox`, `.tox`, `.venv` and `node_modules` are
skipped wherever they are, because scratch clones and tool build trees keep
copies nobody maintains; `-x DIR` skips another directory, given relative to
the searched one. The command exits `1` when a copy drifted and prints each
one, `2` on invalid usage.

## Glossary<a id="glossary"></a>

- **Forge** hosts the source, tags and release entries. Prepared README links
  point there. The `forge` key currently supports GitHub.
- **Index** tells `release` where users get a package. PyPI and Ansible Galaxy
  accept uploads. Packagist reads the repository at the tag after a
  notification. Set `index` to `none` for a tag-only release.
- **Ecosystem** selects the build tool and defaults for `index`, `version-files`
  and the changelog format. The choices are `python`, `ansible-collection`,
  `composer` and `source-repository`. A Composer archive goes on the forge
  release. A source repository needs only the tagged tree.
- **Declaration**: the `[tool.releasing]` table in `pyproject.toml`, or the
  same keys at the top level of a `releasing.toml` or `.releasing.toml`. Every
  project-aware command reads it; see
  [The release declaration](./docs/config.md).
- **Version site**: one line in a declared file that states the version, such
  as `version = "1.2.3"` in `pyproject.toml` or `galaxy.yml`. Every declared
  file must contain exactly one.
- **Manifest**: `artifacts.json`, the list of files a build validated with
  their SHA-256 digests, the version and the revision they came from. It
  decides what is uploaded and what is compared afterwards.

Package names come from packaging metadata and can differ from repository names.
When checking an artifact, start with the packaging metadata for its ecosystem.

|                 Repository (forge)                  |                       Packaging metadata                        | Published as |
| :-------------------------------------------------- | :-------------------------------------------------------------- | :----------- |
| `foundata/releasing`                                | `[project] name = "releasing"`                                  | `releasing-4.1.0-py3-none-any.whl` |
| `foundata/ansible-docsmith`                         | `[project] name = "ansible-docsmith"`                           | `ansible_docsmith-2.2.0-py3-none-any.whl` |
| `foundata/scanmole`                                 | two members, `scanmole` and `scanmole-gui`                      | `scanmole-1.2.0.tar.gz` and `scanmole_gui-1.2.0.tar.gz` |
| `foundata/ansible-collection-apache-httpd`          | `namespace: foundata`, `name: apache_httpd`                     | `foundata-apache_httpd-1.3.0.tar.gz` |
| `foundata/ansible-skeletons`                        | none; its `pyproject.toml` is development tooling at `0.0.0`    | nothing, the tag `v2.7.0` is the release |
| `foundata/roundcube-plugin-identity-from-directory` | `"name": "foundata/identity_from_directory"` in `composer.json` | `foundata/identity_from_directory` on Packagist, `identity_from_directory-v2.2.1.tar.gz` on the forge release |

A Python distribution therefore has three spellings: the install name
(`ansible-docsmith`), the file name (`ansible_docsmith-...`, escaped by
PEP 427) and the import name (`ansible_docsmith`). PyPI treats runs of `-`,
`_` and `.` as equal, so `verify` normalizes them there; a collection name
cannot contain a hyphen, so `foundata-apache_httpd` splits back at the first
one without ambiguity.


## Shell checks<a id="shell-checks"></a>

Run these checks once for each POSIX script under `tools/`. The release gate
also checks its own Bash syntax and runs shfmt and ShellCheck in Bash mode on
`scripts/release-check.sh`.

```sh
script='tools/git-review-unpushed.sh' # or tools/markdown-config-drift.sh

shfmt --language-dialect posix --indent 2 --case-indent --binary-next-line --simplify --diff "${script}"
shellcheck --shell=sh --severity=style --exclude=SC2292 --exclude=SC3040 --exclude=SC3043 --enable=all "${script}"
checkbashisms "${script}"
dash -n "${script}"
bash -n "${script}"
uv run --locked pytest tests/integration/test_git_review.py tests/integration/test_markdown_config_drift.py
```

Use the same shfmt flags with `--write` instead of `--diff` to format the
script. These tools are development requirements, not new runtime dependencies.
The terminal-driven regression tests use isolated Git configuration, temporary
repositories and local filesystem remotes. Git transport is restricted to local
files in the test environment. Tests never fetch real project remotes or push.
They exercise both Dash and Bash; a missing shell is reported as a skipped
compatibility check.

## Checking on Windows<a id="checking-on-windows"></a>

Run the suite on native Windows before releasing changes to `reporting`,
`processes` or `_source_export`. Other development and release work can run on
Linux.

Check the following prerequisites on the Windows host.

- Git and uv must be on `PATH`. The suite starts both as subprocesses, and a
  missing one appears as dozens of fixture errors rather than as a failure.
- Install the
  [Microsoft Visual C++ v14 x64 Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
  required by `rumdl`. A fresh Windows image may lack `VCRUNTIME140.dll`;
  without it, the Markdown check exits with `0xC0000135` before linting.
- Python 3.11 to 3.13 cannot create the environment there, because
  `readme-renderer[md]` pulls `comrak`, which publishes Windows wheels for
  cp314 only. That is a development dependency; the package itself supports
  every declared version on that platform.
- The POSIX-only tests skip, and the shell-review module skips as a whole for
  want of a pseudo-terminal. A clean run reports skips, never errors.

You can test a local commit without pushing it. For a change committed on
`main`, create a bundle on the development host.

```sh
git bundle create ../releasing.bundle main
```

Copy the bundle to Windows and run these commands there.

```sh
git clone --branch main releasing.bundle releasing
cd releasing
uv run --locked --isolated --python 3.14 python tests/check_windows.py
```

The Windows entry point refuses non-native hosts and dirty tracked files. It
runs declaration, formatting, lint, type, Markdown and pytest checks, builds
from HEAD, then installs and functionally smoke-tests the wheel in a temporary
environment outside the checkout. Each failed command stops the gate; temporary
build and installation directories are removed. POSIX shell checks remain part
of `scripts/release-check.sh` on Linux.

Tests on any host can pass `platform=` to `reporting.program()`,
`reporting.render()` and `reporting.wants_colour()` to exercise program names,
quoting and color rules. Only native Windows exercises the console API in
`_enable_windows_sequences()`. A run on Windows Server 2025 with Python 3.14 on
2026-09-23 recorded 714 passed and 19 skipped tests.


## Dependencies<a id="dependencies"></a>

The import package under [`src/releasing/`](./src/releasing/) has a module for
each release step. Keep `markdown`, `requirements`, `changelog`, `version`,
`config` and `artifacts` independent of Git, the network and subprocesses so
they work in an exported tree.

The direct runtime dependencies are `markdown-it-py`, `packaging`,
`typing-extensions` and `PyYAML` on every supported Python version.
`packaging` parses wheel and source-distribution filenames and compares their
version fields. `typing-extensions` supplies the `override` decorator through
one unconditional import, including on Python 3.11.
`PyYAML` reads collection changelog data and is imported only when that data is
needed. Archive, JSON, hashing and HTTP handling use the standard library.

Every question put to a forge or a package index goes through the
`fetch` module, so one place decides how a request is made: a revalidated GET, a
bounded wait and one narrated line per request.

### Markdown parsing<a id="markdown-parsing"></a>

`markdown-it-py` decides which text is
a link, reference definition, code block, code span or HTML region. The private
`_markdown_syntax` module owns its rule adapter, source coordinates and analysis
records. It constructs the parser and document for each call and imports no
release-step module.

`markdown` uses those records for URL rewriting, simplification and optional
local-file validation. It retains the public analysis imports alongside
`prepare_markdown` and `validate_local_files`. Edits replace destinations in
the original source; the document is never serialized from its syntax tree.
CLI file replacement and build-workspace cleanup stay with their callers.

`requirements` uses CommonMark block and inline tokens to identify normative
list items, code, comments and section boundaries. It uses the same source
normalization map to insert IDs into the original text and validates the
complete result before the CLI replaces a file. Its inventory preserves the
structure consumed by ConClear; it has no dependency on ConClear or a guide
checkout. The module was migrated from the guidelines script under
`GPL-3.0-or-later` with the copyright holder's authorization.


### Changing dependency versions<a id="dependency-versions"></a>

The adapter uses the parser's rule API, so the dependency is bounded below the
next major version and a test checks that the installed parser satisfies the
declared range. The suite passes against `markdown-it-py` 3.0.0 and every 4.x
release; run it against the oldest and newest supported parser after changing
the range, then update the lockfile explicitly with `uv lock`. The
development-only `readme-renderer[md]` dependency supplies an independent
publishing renderer. Twine is neither required nor installed.

`tests/check_dependency_floors.py` reads the direct runtime dependencies and
Python minimum from `pyproject.toml`, creates an isolated uv environment with
each dependency pinned to its declared floor, verifies the installed versions,
then runs the full suite. The Linux release gate runs it in addition to the
locked Python matrix. It leaves the lockfile and development environment alone.
This floor check runs on Python 3.11; it does not claim Windows compatibility
for versions whose development dependencies cannot be installed there.

## Coverage<a id="coverage"></a>

```sh
uv run --locked pytest --cov --cov-report=term-missing
```

The 90% threshold applies to modules tested in the pytest process. See the
coverage exclusions in [`pyproject.toml`](./pyproject.toml). The CLI and modules
that drive Git, uv or a forge run in child processes. For example, `build.py`
showed only 17% coverage even though `tests/integration/test_build.py` exercises
real exports, builds and manifest checks.

Keep these end-to-end tests when changing the CLI. Enabling coverage's parallel
mode and startup hook would write `.coverage` files into the projects under test
and break checks that builds leave the working tree untouched.


## Test layout<a id="test-layout"></a>

Tests import the installed package and use temporary directories. They leave
checked-in fixtures unchanged. Once dependencies are available, the suite needs
Git and uv but no network, existing Git checkout or sibling repository. Install
Dash for the full commit-review compatibility matrix.


### Unit and integration tests<a id="test-suites"></a>

- `tests/unit/`: fixture transformations, parser boundaries and validation
  errors.
- `tests/integration/`: command-line behaviour, temporary Git repositories,
  real builds and independent rendering checks.
- `tests/integration/test_reporting.py`: the stream contract. Result data goes
  to stdout and progress to stderr, `--quiet` drops the progress but never an
  error, a dry run changes nothing, and a library caller narrates nothing.
- `tests/integration/test_forge_release_cli.py`: real CLI and Git calls with a
  fake `gh` executable. The tests exercise repository selection, asset paths,
  missing tags, upload failures and temporary-note cleanup without a network.
- `tests/integration/test_quay_cli.py`: a temporary repository whose working
  tree moved on from its tag, and a fake Quay API in place of `urlopen`. The
  tests check what is sent, to which repository and with which token, without
  reaching quay.io.
- `tests/integration/test_composer_build.py`: real Composer builds of a
  temporary repository, including byte-identical rebuilds under another
  temporary directory, umask and `tar.umask`.


### Fixtures<a id="fixtures"></a>

- `tests/fixtures/cases.json`: small reviewed inputs and exact expected output.
- `tests/fixtures/packagist/`: Packagist's Composer 2 metadata for
  `foundata/identity_from_directory`, recorded from
  `https://repo.packagist.org/p2/`, which the Packagist tests answer with.
- `tests/fixtures/requirements/`: a representative guide and the inventory
  produced by the former guidelines script, preserved as a compatibility
  fixture. Requirement tests also cover invalid exports, retirement records,
  nested explanations, assignment previews and unchanged files on failure.
- `tests/fixtures/mixed-content*.md`: nested containers, references, tables,
  HTML, code and comments with exact expected Markdown and renderer assertions.
- `tests/fixtures/corpus/`: 21 project README snapshots, the reviewed expected
  output of both modes and of the stripped form, and their provenance.


### Portable tests<a id="portable-tests"></a>

Use `POSIX_ONLY` from `tests/support.py` for tests that require symbolic links,
device files, permission bits or paths Windows cannot represent. Write fixtures
with `write_lf()` so Windows line endings do not change bytes committed to test
repositories. Use `captured()` to normalize captured text across platforms.
Compare bytes directly wherever exact bytes are part of the contract.


### Markdown tests<a id="markdown-tests"></a>

CLI tests run `python -I -m releasing markdown prepare` with an empty program
search path, proving that transformation does not invoke Git or external
programs. They cover input preservation, strict
failure before any write, stdout purity, encoding failures, aliases, atomic
replacement and permission preservation. Renderer tests examine actual HTML link
and image destinations, including screenshot dimensions; successful parsing
alone is not the assertion. HTML stripping is checked by rendering each corpus
README through comrak with raw HTML disabled, which marks every HTML node it
leaves out. With absolute anchors, every in-page link of each corpus README
must name an anchor the README defines.

Combination tests place identical active and literal link syntax in nested
lists, block quotes and tables, across LF, CRLF and CR line endings. They check
exact output and idempotence. Simplification tests cover the independent flags
and their equivalence to `-s`.

Dry-run tests verify diffs, exit statuses and unchanged contents, modes, inodes
and timestamps. Local-file checks use disposable directory trees, including
encoded paths, directory links, missing files, symlinks and special files. They
never require destination files from sibling projects or contact remote URLs.

## Corpus maintenance<a id="corpus-maintenance"></a>

Snapshots cover `conclear`, `ansible-docsmith`, `scanmole` and all 18 local
`oci-*-itt` repositories. `manifest.json` records each repository's source
revision, the README SHA-256 and whether it matches that revision. The current
output matches every frozen expectation in both modes, with no corpus
exceptions. `expected-stripped.md` holds the form a Quay description gets
(`--collapse-header --strip-html --absolute-anchors`); ansible-docsmith and
scanmole have none, because stripping refuses their HTML screenshots.

Use the frozen outputs to spot changes. The original shell script produced the
42 expectations for the two main modes. Review confirmed that none contains a
repository-relative destination, and the current implementation reproduces all
42.

Check correctness independently. `tests/fixtures/cases.json` and the
mixed-content fixtures cover intentional differences from the old script.
Renderer tests prepare each README afresh and check the HTML without consulting
frozen output. Review any expectation change in the same commit as the behavior
change.

To deliberately refresh the snapshots from a directory containing those
repositories:

```sh
uv run --locked python tests/corpus.py --refresh-from /path/to/foundata
uv run --locked pytest
```

The refresh reads working-tree READMEs and regenerates the expected output.
Review all resulting fixture changes. A working-tree snapshot that
differs from its recorded commit is identified in the manifest rather than
presented as committed content. Changes in corpus membership require updating
the coverage assertion.

## Releases<a id="releases"></a>

A release of this package consists of:

- one Semantic Versioning `X.Y.Z` version
- one annotated `vX.Y.Z` Git tag
- one GitHub release for that tag
- the source distribution and the wheel published on PyPI for that version.

Use one Bash session from the repository root for the steps below. The hidden
token prompt uses Bash's `read -rs`. You need the
[release check tools](#release-checks), an authenticated GitHub CLI (`gh`), push
access to `origin` and an authorized PyPI publishing identity. Follow the
[Windows checks](#checking-on-windows) when they apply.

Each `release` command runs the code in this checkout through the editable
install. Releasing the package this way helps catch defects before they reach
consumers. The declaration is the `[tool.releasing]` table in `pyproject.toml`;
it names the repository only, because the version lives in `pyproject.toml`
alone and `releasing.__version__` reads it from the installed distribution
metadata. There is no second version site to edit.

Start with a clean, committed revision. Stop if a command fails and
[check the release status](#recovery) before retrying. Keep the build directory
from step 4 until both checks in step 8 pass. The GitHub release includes the
manifest and both distributions, and PyPI serves the same distributions.

1. **Run the checks and decide the version.** Run the
   [full release gate](#release-checks) before preparing the release. Replace
   the placeholder with the version you intend to release.

   ```bash
   version="<CHANGEME version>" # major.minor.patch

   scripts/release-check.sh
   ```

   Follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) against
   what consumers depend on: the command surface, the exit statuses, the
   manifest format, the release declaration, and the modules conclear imports as
   a library (`releasing.artifacts`, `releasing.build` and `releasing.config`).
   A check that starts rejecting input it used to accept is a major version,
   even when the rejection is the fix.

2. **Move the version and the changelog to the new release.**

   ```bash
   uv run --locked release version bump "${version}"
   uv run --locked release changelog release "${version}"

   uv run --locked release version check --expect "${version}"
   uv run --locked release changelog check
   ```

   `version bump` rewrites the version in [`pyproject.toml`](./pyproject.toml)
   and runs `uv lock`, so the lockfile records it too. `changelog release`
   turns the entries under `Unreleased` in [`CHANGELOG.md`](./CHANGELOG.md)
   into a dated section and updates the comparison links at the end of the
   file.

   Then review the documentation the release changes: the command list in
   [`README.md`](./README.md), the page under `docs/` for each new or changed
   command, and this procedure when it moved.

3. **Review and commit the release preparation.** The tag will name this
   commit.

   ```bash
   git diff --check
   git diff
   git add --all
   git commit -m "release: prepare ${version}"

   revision="$(git rev-parse --verify HEAD)"
   git status --short # must print nothing
   ```

4. **Build from the committed revision.**

   ```bash
   dist="${TMPDIR:-/tmp}/releasing-${version}/dist"
   mkdir -p "$(dirname "${dist}")"

   uv run --locked release build --out "${dist}" --expect "${version}"
   ```

   The build exports the commit with `git archive` and prepares `README.md`
   inside that export, so the committed README keeps the relative links that
   work on GitHub and the working tree is never modified. The source
   distribution is built from the export and the wheel from that source
   distribution. The build checks both files and records their SHA-256 digests
   in `artifacts.json`. The destination must not exist. Before repeating the
   build, see [Recovering an interrupted release](#recovery).

5. **Tag the revision that was built, then publish branch and tag.**

   ```bash
   uv run --locked release tag create "${version}" \
     --manifest "${dist}/artifacts.json"
   git show "v${version}"
   uv run --locked release push "${version}"
   ```

   `tag create` refuses a dirty working tree, a version that the declaration,
   the lockfile and the changelog do not all state, or a revision other than the
   one the manifest's artifacts were built from. `push` sends the branch first
   and the tag second, and refuses when the branch does not contain the tagged
   commit.

   If you tagged the wrong commit, stop before uploading and follow the
   [recovery instructions](#recovery).

6. **Publish the validated files to PyPI.** Use the hidden prompt to keep the
   token out of shell history and process arguments. Unset the token even if
   publication fails.

   ```bash
   printf 'PyPI API token: '
   read -rs UV_PUBLISH_TOKEN
   printf '\n'
   export UV_PUBLISH_TOKEN

   uv run --locked release publish "${dist}/artifacts.json"

   unset UV_PUBLISH_TOKEN
   ```

   `publish` re-checks every digest against the bytes on disk and uploads
   exactly the files the manifest names, so an unvalidated file beside them is a
   refusal rather than an extra upload. A version can be uploaded only once. A
   broken release cannot be replaced, only
   [yanked](https://pypi.org/help/#yanked), and the fix needs a new version.

7. **Create the GitHub release.**

   ```bash
   uv run --locked release forge release-create "${version}" \
     --manifest "${dist}/artifacts.json"
   ```

   The notes are the changelog section for the version and the attached files
   are the ones already published, both taken from sources that cannot drift
   from what was validated. The write goes through `gh`, which owns the
   authenticated session.

8. **Verify what PyPI and GitHub now serve.**

   ```bash
   uv run --locked release verify "${dist}/artifacts.json" \
     --version "${version}"

   uv run --locked release status "${version}" \
     --manifest "${dist}/artifacts.json"
   ```

   `verify` checks the PyPI files against the manifest, tests the version
   reported by an isolated install and checks that GitHub lists the tag as the
   latest release. [`status`](./docs/status.md) reports six checks with this
   manifest. It exits nonzero unless every row is `ok`.

   Only after both commands succeed, remove the temporary release directory.

   ```bash
   rm -rf "${TMPDIR:-/tmp}/releasing-${version}"
   ```


### Recovering an interrupted release<a id="recovery"></a>

In a new Bash session, restore `version` from step 1 and `dist` from step 4
using the original temporary directory. If you need `revision`, use the release
preparation commit recorded in step 3. Check that the release tag points to that
commit if it exists.

Run
`uv run --locked release status "${version}" --manifest "${dist}/artifacts.json"`
from step 8. Omit `--manifest` if you no longer have the file. A `pending` step
is unfinished. Investigate a `problem` before continuing. For `unknown`, restore
access to the service and check again.

- **Upload outcome uncertain.** Inspect PyPI before retrying. A failed batch may
  have published some files. Compare the SHA-256 digest of each published file
  with the original manifest. Stop on any mismatch. The command does not
  automatically skip existing files. See
  [Interrupted uploads](./docs/publish.md#interrupted-uploads).
- **Nothing uploaded and no GitHub release.** If the build directory is lost,
  repeat step 4 from the same commit. To correct a bad tag, delete it locally
  and remotely with the command below. If you change the source, repeat the
  relevant checks and resume at step 3 to record the new commit. Before
  rebuilding, confirm that any existing output is disposable and remove it with
  `rm -rf "${dist}"`.

  ```bash
  uv run --locked release tag delete "${version}"
  ```

- **Any artifact uploaded or a GitHub release exists.** Keep the tag and
  validated files. Resume only missing steps. If published content is wrong,
  prepare a new version.
- **Both files published to PyPI but the build directory is lost.** Download the
  published wheel and source distribution into `"${dist}"` and recreate the
  missing manifest with the original revision. Continue at step 7 if the GitHub
  release is missing, then verify in step 8.

  ```bash
  uv run --locked release artifacts manifest \
    "${dist}"/*.tar.gz "${dist}"/*.whl \
    --revision "${revision}" --out "${dist}/artifacts.json"
  ```


### Updating consuming projects<a id="consumers"></a>

Consuming projects pin `releasing` in a development dependency group and pick
the new version up with `uv lock --upgrade-package releasing`. A major version
additionally needs their declared upper bound raised by hand.

## Licensing and commits<a id="licensing-and-commits"></a>

New Python files use the foundata copyright and `GPL-3.0-or-later` SPDX headers.
`REUSE.toml` supplies scoped annotations for metadata, documentation and
fixtures, including the unmodified foundata README snapshots. The GPL text is in
`LICENSES/`.

Use one scoped subject line, such as
`markdown: preserve fragments in prepared links`, and no body unless the
motivation cannot be recovered from the diff. Keep directly related tests and
documentation with the behaviour change. Follow the foundata Python, Markdown
and Git commit guides.
