# Developing release helpers

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The repository is the `releasing` Python package: the `release` command and the
`releasing` import package under `src/`. One module per release step, with
`markdown`, `requirements`, `changelog`, `version`, `config` and `artifacts`
free of Git, network and subprocess use so they also work inside an exported
tree. Python 3.11 to 3.14 are supported; the 3.11 floor exists for consumers
that target Debian 12. Use `uv` for development environments and for running the
command.

## Table of contents<a id="toc"></a>

- [Glossary](#glossary)
- [Setup and checks](#setup-and-checks)
- [Shell checks](#shell-checks)
- [Checking on Windows](#checking-on-windows)
- [Dependencies](#dependencies)
- [Coverage](#coverage)
- [Test layout](#test-layout)
- [Corpus maintenance](#corpus-maintenance)
- [Releases](#releases)
- [Licensing and commits](#licensing-and-commits)

## Glossary<a id="glossary"></a>

Vocabulary that recurs in the code and the docs and does not explain itself
from `--help`.

- **Forge**: where the source lives. It owns the tags, the release entries and
  the URLs a prepared README points at. GitHub today; the `forge` key selects
  it.
- **Index**: where an artifact is published. PyPI or Ansible Galaxy; the
  `index` key selects it, and `none` means the project publishes no artifact.
  Packagist is an index too, but one that reads the repository at the tag
  rather than receiving the artifact, so publishing there is a notification.
- **Ecosystem**: which build tool and which defaults apply, `python`,
  `ansible-collection`, `composer` or `source-repository`. It sets `index`,
  `version-files` and the changelog format unless the declaration overrides
  them. A source repository builds nothing and is released as its tag. A
  Composer package builds an archive of its tagged tree, which only the forge
  release serves.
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

A published artifact takes its name from the packaging metadata on the index
side, never from the repository it was built in. The forge name and the
published name are allowed to differ, and usually do:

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


## Setup and checks<a id="setup-and-checks"></a>

[`scripts/release-check.sh`](./scripts/release-check.sh) runs everything in this
section and under "Shell checks" on every supported Python version, then builds
the distributions with `release build` and smoke-tests the installed wheel.
Outside the checkout, each installed command must accept the built wheel and
source distribution and reject a wheel with a relative README link. Run the
gate before a release; the individual commands below stay useful while working:

```sh
scripts/release-check.sh            # the whole gate
scripts/release-check.sh 3.12       # one interpreter while iterating
```

```sh
uv sync --locked --python 3.11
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

Run these commands sequentially: selecting another Python version replaces the
development environment. `--locked` refuses to run when `uv.lock` no longer
matches `pyproject.toml`, so a changed constraint cannot be checked against the
packages of a stale lock. The checks are local and include real builds of
temporary sample projects and workspaces. They do not upload artifacts, run
other projects' release gates or change other projects.

Apply Python lint fixes before formatting:

```sh
uv run --locked ruff check --fix .
uv run --locked ruff format .
uv run --locked python tests/check_markdown.py --format
```

The Markdown check runs `rumdl` with [`.rumdl.toml`](./.rumdl.toml), a verbatim
copy of the foundata guide's file; naming it explicitly makes `rumdl` ignore any
other configuration. `tests/unit/test_dependencies.py` compares the copy with
the guide byte for byte whenever the guidelines are checked out beside this
repository, or at `FOUNDATA_GUIDELINES`, and skips where they are not. The
check covers every Markdown file in the repository except those under
`tests/fixtures`: the corpus snapshots and their expected output are
deliberately excluded, because formatting them would invalidate the comparison.

Every other foundata repository commits the same copy. The container drill
compares it in its own `hack/check.sh`, using the same guide-checkout convention
as the test above; the Ansible collections and the skeletons have nothing to
notice a change in the guide.
[`tools/markdown-config-drift.sh`](./tools/markdown-config-drift.sh) compares
them all at once, so a guide change is one command away from naming every file
to refresh:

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

## Shell checks<a id="shell-checks"></a>

For the POSIX scripts under `tools/`, use the foundata shell guide's exact
checks. Both scripts below take the same options:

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

The package supports Windows. A run on Windows Server 2025 with Python 3.14 on
2026-09-23 recorded 714 passed and 19 skipped tests. Development and release
commands can run on Linux; checking native Windows behavior requires a Windows
run.

`reporting.program()`, `reporting.render()` and `reporting.wants_colour()` take
`platform=` instead of reading `sys.platform`, so both sets of rules are
asserted from any host: the name a program is echoed under, the quoting of a
command line, and whether the console allows colour. What stays native is
`_enable_windows_sequences()`, which calls the Windows console API; only a run
there covers it.

Run the suite on Windows before releasing a change to `reporting`, `processes`
or `_source_export`. Any Windows host with Git and uv will do, reached however
you reach one. The work does not have to be pushed first:

```sh
git bundle create ../releasing.bundle main
```

Copy that bundle to the host by any means, then, on the host:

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

Four things decide whether that run means anything:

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

## Dependencies<a id="dependencies"></a>

The direct runtime dependencies are `markdown-it-py`, `packaging`,
`typing-extensions` and `PyYAML` on every supported Python version.
`packaging` parses wheel and source-distribution filenames and compares their
version fields. `typing-extensions` supplies the `override` decorator through
one unconditional import, including on Python 3.11.
`PyYAML` reads collection changelog data and is imported only when that data is
needed. Archive, JSON, hashing and HTTP handling use the standard library.

Every question put to a forge or a package index goes through the
`fetch` module, so one place decides how a request is made: a revalidated GET, a
bounded wait and one narrated line per request. The parser decides which text is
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

Coverage is measured only for the modules whose tests exercise them in the same
process, and the threshold is 90%. The command-line layer and everything that
drives Git, uv or a forge is tested by running the real command in a
subprocess, which coverage cannot observe: `build.py` reports 17% although
`tests/integration/test_build.py` performs real exports, real builds and real
manifest checks. Counting those files would produce a number that says nothing
about how well they are tested, and a threshold on it would reward replacing
end-to-end tests with weaker in-process ones. `pyproject.toml` lists the
excluded files.

Measuring the subprocesses is possible in principle, with coverage's parallel
mode and its start-up hook, but the child processes then write `.coverage`
files into the trees under test, which breaks the assertions that a build
leaves the working tree untouched, for a number that would say no more than
the current one.

## Test layout<a id="test-layout"></a>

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

Tests that need a symbolic link, a device file, a permission bit or a path
Windows cannot name carry `POSIX_ONLY` from `tests/support.py` and skip
elsewhere. Fixtures are written through `write_lf()`, because Python ends a line
with CRLF on Windows and a fixture written that way would put those bytes into
the commit a test reads back. Output is compared through `captured()`, which
reads a captured stream as text with the platform's line endings normalized,
because Python ends a line with CRLF on Windows; the paths whose exact bytes are
the contract are still compared as bytes.

Tests import the installed package (`uv sync` installs it in editable mode)
and use temporary directories; they never edit checked-in fixtures. The complete
suite requires Git and `uv`, but no network, existing Git checkout or sibling
repository. Dash is also needed for the full
commit-review compatibility matrix. Pure transformation tests can run
separately:

```sh
uv run --locked pytest tests/unit
```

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

The expectations are a change detector, not the authority on correctness. They
were first produced by the shell script this package replaces, then audited
against the current rules: none of the 42 files contains a repository-relative
destination, and the current implementation reproduces each one exactly.
Correctness is established elsewhere: `tests/fixtures/cases.json` and the
mixed-content fixtures cover the behaviour that deliberately departs from the
old shell script, and the renderer tests prepare each corpus README afresh and
assert on the rendered HTML without consulting the frozen files. Changing an
expectation is therefore a deliberate fixture change, reviewed in the commit
that changes the behaviour.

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

The maintainer performing a release needs an authenticated `gh` installation,
an authorized PyPI publishing identity and push access to `origin`.

The package releases itself: every `release` command below runs this working
tree's own code through its editable install, so a defect in the release path
shows up here before it reaches a consumer. The declaration is the
`[tool.releasing]` table in `pyproject.toml`; it names the repository only,
because the version lives in `pyproject.toml` alone and `releasing.__version__`
reads it from the installed distribution metadata. There is no second version
site to edit.

Release only a clean, committed revision. The build output goes to a temporary
directory. Step 7 attaches the manifest and both distributions to the GitHub
release and PyPI serves the same bytes, so nothing in that directory needs
keeping once step 8 passes.

1. **Run the checks and decide the version.** The gate runs everything under
   "Setup and checks" and "Shell checks" on all supported Python versions and
   must pass before a release starts. It also builds the distributions with
   `release build` and smoke-tests the installed wheel, so a broken artifact is
   caught here rather than after the upload.

   ```sh
   version="<CHANGEME version>" # major.minor.patch

   scripts/release-check.sh
   ```

   Follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) against
   what consumers depend on: the command surface, the exit statuses, the
   manifest format, the release declaration, and the modules conclear imports
   as a library (`releasing.artifacts`, `releasing.build` and
   `releasing.config`). A check that starts rejecting input it used to accept
   is a major version, even when the rejection is the fix.

2. **Move the version and the changelog to the new release.**

   ```sh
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

   ```sh
   git diff --check
   git diff
   git add --all
   git commit -m "release: prepare ${version}"

   revision="$(git rev-parse --verify HEAD)"
   git status --short # must print nothing
   ```

4. **Build from the committed revision.**

   ```sh
   dist="${TMPDIR:-/tmp}/releasing-${version}/dist"
   mkdir -p "$(dirname "${dist}")"

   uv run --locked release build --out "${dist}" --expect "${version}"
   ```

   The build exports the commit with `git archive` and prepares `README.md`
   inside that export, so the committed README keeps the relative links that
   work on GitHub and the working tree is never modified. The source
   distribution is built from the export and the wheel from that source
   distribution; both are checked, and their SHA-256 digests are recorded in
   `artifacts.json`. The destination itself must not exist beforehand, so a
   repeat needs `rm -rf "${dist}"` first. The path is predictable rather than
   random, so the remaining steps can be retyped in another shell.

5. **Tag the revision that was built, then publish branch and tag.**

   ```sh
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

   Before any artifact is uploaded to PyPI and while no GitHub release exists, a
   tag that named the wrong revision can be removed and the procedure restarted
   from step 3:

   ```sh
   uv run --locked release tag delete "${version}"
   ```

6. **Publish the validated files to PyPI.** Keep a token out of shell history
   and process arguments:

   ```sh
   printf 'PyPI API token: '
   read -rs UV_PUBLISH_TOKEN
   printf '\n'
   export UV_PUBLISH_TOKEN

   uv run --locked release publish "${dist}/artifacts.json"

   unset UV_PUBLISH_TOKEN
   ```

   `publish` re-checks every digest against the bytes on disk and uploads
   exactly the files the manifest names, so an unvalidated file beside them is
   a refusal rather than an extra upload. A version can be uploaded only once.
   A broken release cannot be replaced, only
   [yanked](https://pypi.org/help/#yanked), and the fix needs a new version.

7. **Create the GitHub release.**

   ```sh
   uv run --locked release forge release-create "${version}" \
     --manifest "${dist}/artifacts.json"
   ```

   The notes are the changelog section for the version and the attached files
   are the ones already published, both taken from sources that cannot drift
   from what was validated. The write goes through `gh`, which owns the
   authenticated session.

8. **Verify what PyPI and GitHub now serve.**

   ```sh
   uv run --locked release verify "${dist}/artifacts.json" \
     --version "${version}"

   uv run --locked release status "${version}" \
     --manifest "${dist}/artifacts.json"

   rm -rf "${TMPDIR:-/tmp}/releasing-${version}"
   ```

   `verify` answers three questions: does PyPI serve files for this version
   whose digests match the manifest, does an isolated install of that version
   report it, and does GitHub report the tag as the latest release. `status`
   reports the same release as six separate steps and exits non-zero while any
   of them is unfinished, which is also how to resume after an interruption at
   any point above.

If the temporary directory is lost mid-release, repeat step 4 while nothing has
been uploaded yet. After the upload, fetch the published files into `${dist}`
and record them there instead, then continue with step 7:

```sh
uv run --locked release artifacts manifest \
  "${dist}"/*.tar.gz "${dist}"/*.whl \
  --revision "${revision}" --out "${dist}/artifacts.json"
```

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
