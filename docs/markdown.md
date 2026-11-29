# Preparing Markdown for package indexes

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

`release markdown prepare` rewrites repository-relative Markdown and HTML
destinations to absolute URLs. It preserves the document around those
destinations, including HTML image dimensions. It writes in place, so use it on
a temporary copy or write a separate output file. `release build` prepares the
declared documents inside an exported tree instead, which is what a release
uses.

## Table of contents<a id="toc"></a>

- [Running the command](#running-the-command)
- [Previewing changes](#previewing-changes)
- [Existing in-place usage](#existing-in-place-usage)
- [Branches, tags and source paths](#branches-tags-and-source-paths)
- [Supported transformations](#supported-transformations)
- [Strict validation](#strict-validation)
- [Optional local file checks](#optional-local-file-checks)
- [Optional HTML simplification](#optional-html-simplification)
- [Optional HTML stripping](#optional-html-stripping)
- [Optional absolute anchors](#optional-absolute-anchors)
- [Optional Mermaid images](#optional-mermaid-images)
- [Compatibility and tests](#compatibility-and-tests)

## Running the command<a id="running-the-command"></a>

The command is part of the `releasing` package; see the [README](../README.md)
for installation. Markdown preparation uses `markdown-it-py` and
`typing-extensions`. The package also depends on `PyYAML` for collection
changelog data; see [Dependencies](../DEVELOPMENT.md#dependencies).

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --strict --output /tmp/example-pypi.md ./README.md
```

Transformation is offline, non-interactive and deterministic for the same
input and arguments. It never invokes Git or consults `.git`.

Write Markdown to stdout instead:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --strict --stdout ./README.md
```

`--output -` is equivalent to `--stdout`. Both require one input. Stdout
contains only the transformed Markdown; diagnostics go to stderr. Out-of-place
operation requires explicit organization and repository names, or both custom
URL bases. The output must not alias the input, including through a hard link or
symlink.

## Previewing changes<a id="previewing-changes"></a>

Use `--dry-run` to validate the inputs and show a unified diff without writing
any files:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --strict --dry-run ./README.md
```

Diffs and unchanged-file notices go to stderr; stdout stays empty. A successful
preview returns `0`, whether or not changes are needed. Validation errors return
`1`. Every input in a batch is validated before any diff is shown.

Combine `--dry-run` with `--output PATH` to preview a separate output file. The
diff compares the input with the proposed transformation, not with any existing
output file. No output or temporary file is created or replaced. Output alias
and parent-directory checks still apply; a preview does not test write access.
`--stdout` and `--output -` cannot be combined with `--dry-run`.

The displayed diff uses LF line endings and marks missing final newlines. This
does not change the line endings retained in the generated Markdown.

## Existing in-place usage<a id="existing-in-place-usage"></a>

The old positional-file interface remains available, including multiple files:

```sh
release markdown prepare \
  -b main -o foundata -r example ./README.md ./CHANGELOG.md
```

`--in-place` makes that default mode explicit. In this mode only, omitted
organization and repository names default to the current directory's parent name
and current directory name. The branch defaults to `main`. A changed file
produces a unified diff on stderr. Unchanged files are not replaced. Changed
files are replaced atomically while retaining permissions. In-place symlink
inputs are refused.

All inputs are read and transformed before any file is written, so a strict
validation failure leaves the complete batch unchanged. A later filesystem
failure can leave earlier successful replacements in place; multi-file writes
are not a filesystem transaction.

## Branches, tags and source paths<a id="branches-tags-and-source-paths"></a>

`-b` / `--branch` accepts a branch name. `--ref` accepts `refs/heads/NAME`,
`refs/tags/NAME`, or a full commit SHA. The options are mutually exclusive. Use
an explicit commit SHA when links must identify an exact source revision; tags
remain subject to repository tag-management policy. No ref is resolved or
checked remotely.

For `-b main`, the default bases are:

- Images: `https://raw.githubusercontent.com/ORG/REPO/refs/heads/main/`.
- Links: `https://github.com/ORG/REPO/blob/main/`.

With `--ref`, the supplied ref is used in both bases. Ordinary Markdown links
use the GitHub file viewer even when the destination is a PDF, archive or image.
Markdown images use raw URLs regardless of extension. HTML `href` uses the UI
base; `src` and `poster` use the raw base.

`--source-path` is the input document's path relative to the repository root. It
defaults to `README.md`, regardless of the input or output filesystem location.
Set it when transforming a document from a subdirectory:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --source-path docs/README.md --strict \
  --output /tmp/example-docs.md ./docs/README.md
```

Here `../LICENSES/GPL-3.0-or-later.txt` resolves from `docs/` to the repository
root. Moving the output into a package directory does not change that
resolution. `--source-path` requires a single input.

For another forge or custom routing, supply both bases. Trailing slashes are
normalized:

```sh
release markdown prepare \
  -a https://gitlab.example/org/repo/-/raw/v1.0.0/ \
  -u https://gitlab.example/org/repo/-/blob/v1.0.0/ \
  --strict --output /tmp/example.md ./README.md
```

## Supported transformations<a id="supported-transformations"></a>

The parser uses CommonMark. Supported destinations include inline links and
images, titled or angle-bracketed destinations, balanced or escaped parentheses,
nested images inside links, and reference-style definitions. Fragments and
queries are retained. Repository paths are normalized and URL-encoded where
necessary.

Reference definitions retain their labels, titles and layout. Definitions used
by images get the raw base; other definitions get the UI base. A definition
shared by a link and an image uses the raw base so that the image loads. Unused
and duplicate definitions are also prepared.

HTML attributes are parsed as HTML. Quoting, spacing, tag spelling and unrelated
attributes are preserved. Attributes such as `data-src` are not treated as
`src`. HTML comments, fenced and indented code blocks, inline code spans,
external URLs and autolinks remain unchanged. Comments stay unless
[HTML stripping](#optional-html-stripping) is requested, local `#anchors`
stay unless [absolute anchors](#optional-absolute-anchors) are, and Mermaid
code blocks stay unless [Mermaid images](#optional-mermaid-images) are. Line
endings and
the presence or absence of a final newline are preserved during destination
rewriting.

This is not a Markdown formatter, HTML sanitizer or remote link checker. By
default it does not check file existence; `--repo-root` enables an optional
local check. It never resolves remote refs, fetches URLs or promises to
understand every publishing extension. GFM tables in the corpus are covered by
the independent publishing-renderer tests; arbitrary extensions require their
own fixtures.

## Strict validation<a id="strict-validation"></a>

`--strict` fails if a parsed repository-relative destination cannot be resolved,
such as a root-relative `/docs/file.md` or a `../` path escaping the repository.
Diagnostics identify the input file and original line and column. A second parse
checks for remaining active relative destinations. Literal examples inside code
and comments are exempt.

Strict mode also refuses HTML `srcset`, whose multi-URL syntax is outside this
tool's supported attribute scope. Without strict mode, unresolved destinations
and unsupported attributes remain untouched. Source-mapping errors always fail
instead of guessing which characters to replace.

Strict mode is optional for compatibility, and recommended for generated package
descriptions. A successful check establishes the supported syntax contract; it
does not establish that remote files or anchors exist. Input and output must be
UTF-8 without a byte-order mark or NUL characters.

Exit status is `0` on success, `1` for transformation or file errors, and `2`
for invalid command-line syntax.

## Optional local file checks<a id="optional-local-file-checks"></a>

`--repo-root DIRECTORY` additionally checks repository-relative destinations
against an explicit local directory. This can be a plain exported tree with no
Git metadata. The input itself may be a temporary file elsewhere:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --repo-root /tmp/exported-project --source-path docs/README.md \
  --strict --dry-run /tmp/input-readme.md
```

Resolution uses `--source-path`, not the input's filesystem location. Its
default is still `README.md`, including for each file in a legacy batch. Supply
an explicit source path and process documents individually when their repository
locations differ.

Links may name regular files or directories; images and HTML `src`/`poster`
targets must name regular files. Trailing slashes require directories. Symlinks
are accepted only when they resolve inside the supplied root. Missing targets,
broken or looping symlinks, paths escaping the root and special files fail the
check. URL-encoded paths are decoded once, using the same path resolution as the
rewriter. Queries and fragments are excluded from filesystem lookup.

The check covers supported relative destinations in the original input,
including reference definitions and images that simplification would remove.
Code and comments, external URLs and local `#anchors` are exempt. Remote files,
refs and anchors are not verified; the caller must provide the intended tree.
Unsupported syntax such as `srcset` still requires `--strict` to be rejected.

Local-check errors fail even without `--strict` and include original source
locations. All batch inputs are checked before writing anything. Without
`--repo-root`, transformation does not inspect destination files. The reusable
`releasing.markdown.prepare_markdown()` function remains filesystem-free;
`validate_local_files()` provides the separate optional check.

## Optional HTML simplification<a id="optional-html-simplification"></a>

Two independent flags control simplification:

1. `--simplify-badges` converts inline linked Markdown images such as
   `[![badge](image)](page)` to `[badge](page)` throughout active document
   content. It applies to every such image link, not only badge services.
2. `--collapse-header` collapses a `div` with the exact ID
   `project-readme-header` into one line, trimming blank lines and standalone
   `br` tags. It does not simplify the linked images inside it.

`-s` / `--simplify` remains the compatibility shorthand for both operations,
with badges simplified first. All flags are opt-in; combining `-s` with either
individual flag is harmless. For example, keep a centered header but replace
its linked Markdown badges with text links:

```sh
release markdown prepare \
  -o foundata -r example --simplify-badges --dry-run ./README.md
```

Other HTML inside the header is retained. Linked HTML screenshot images remain
HTML, including their dimensions. There is no Python-only conversion from HTML
images to Markdown. Code and comments remain protected even when `-s` is
enabled.

When header collapse is requested, malformed, unclosed, nested or inline header
blocks are refused. Headers containing code blocks, comments or multiline code
spans are also refused rather than collapsed destructively. Badge-only mode
leaves these headers intact. Leave simplification off when the publishing
platform already renders the original structure correctly.

## Optional HTML stripping<a id="optional-html-stripping"></a>

Some targets render Markdown but show raw HTML as literal text: the newer web
interface of Quay prints comments, heading anchors and `<br>` in a repository
description as written.
`--strip-html` prepares a document for such a target:

- HTML comments are removed, including those inside HTML blocks, such as an
  SPDX license header or a linter directive.
- Empty anchors without `href`, such as `<a id="usage"></a>` after a heading,
  are removed.
- `<br>` at the end of a line inside a paragraph becomes a backslash, the
  Markdown hard break, so stacked lines such as several copyright notices stay
  apart. Between two words it becomes a space, because a hard break there would
  need a new line with the container's indentation and a table cell cannot hold
  one. Ending a paragraph, in a table row, next to other whitespace or alone on
  its line, it disappears.
- A line left empty by these removals is removed. Between two blank lines, one
  of them goes as well; a removed HTML block between two text lines leaves one
  blank line, so the blocks around it stay separate.
- Any other raw HTML outside code fails with its location, with or without
  `--strict`, because the target would print it. There is no conversion from
  HTML to Markdown. That includes the `project-readme-header` block unless
  `--collapse-header` or `-s` collapses it first.

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --collapse-header --strip-html --strict --dry-run ./README.md
```

Code blocks and inline code are not changed. After stripping, the output is
parsed again, and any raw HTML still left fails the command rather than reaching
the target. Without the switch, comments and anchors stay exactly as written;
PyPI, for example, hides the comments and uses the anchors itself.

## Optional absolute anchors<a id="optional-absolute-anchors"></a>

An in-page link such as `[Usage](#usage)` works only where the target page
carries that anchor. Quay generates no heading IDs, and HTML stripping removes
the `<a id="usage"></a>` that GitHub uses. `--absolute-anchors` points such
links at the same anchor in the document on the forge, under the link base,
the ref and `--source-path`:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --collapse-header --strip-html --absolute-anchors --strict \
  --output /tmp/example-description.md ./README.md
```

Here `[Usage](#usage)` becomes
`[Usage](https://github.com/foundata/example/blob/refs/tags/v1.0.0/README.md#usage)`.
Markdown links, reference definitions and HTML `href` attributes are rewritten;
images are not. Every link keeps working, at the cost of leaving the target page
for the forge. A target that generates matching heading IDs needs neither this
switch nor the anchors.

## Optional Mermaid images<a id="optional-mermaid-images"></a>

GitHub draws a code block declared as `mermaid`. PyPI, Ansible Galaxy and Quay
show its source as code, and GitHub offers no URL that returns a README's
diagram as an image.
`--kroki-url` names a [Kroki](https://kroki.io/) service that draws the diagram
instead:

```sh
release markdown prepare \
  -o foundata -r example --ref refs/tags/v1.0.0 \
  --kroki-url https://kroki.io --strict \
  --output /tmp/example.md ./README.md
```

Each Mermaid block becomes one line, a centered image that links to the
document on the forge:

```html
<p align="center"><a href="https://github.com/foundata/example/blob/refs/tags/v1.0.0/README.md#design"><img src="https://kroki.io/mermaid/png/eNpLL0os..." alt="Diagram"></a></p>
```

GitHub centers a diagram, so the image is centered too. The line is HTML
throughout, not Markdown inside an HTML element: Ansible Galaxy's renderer
leaves Markdown inside a raw HTML block unparsed. PyPI keeps the alignment;
Galaxy drops the `align` attribute and shows the image left-aligned. With
[`--strip-html`](#optional-html-stripping), for a target that shows no raw
HTML, the line is a Markdown image instead:

```markdown
[![Diagram](https://kroki.io/mermaid/png/eNpLL0os...)](https://github.com/foundata/example/blob/refs/tags/v1.0.0/README.md#design)
```

A text line directly before or after the block is separated from the image by
an empty line.

The image URL carries the diagram's source, compressed, so nothing is uploaded
or fetched while preparing. The link goes to the last `<a id="…"></a>` anchor
before the block, under the link base, the ref and `--source-path`, or to the
document itself where no anchor precedes the block. The Mermaid source is not
kept in the output.

The commands that prepare a document for one of those targets do this without
any configuration, with the public service `https://kroki.io`:

|           Target            |            Command             |                     Another service                     | Keep the code |
| :-------------------------- | :----------------------------- | :------------------------------------------------------ | :------------ |
| PyPI, Ansible Galaxy        | `release build`                | `kroki-url` in a [`readmes`](./config.md#readmes) entry | `mermaid-images = false` there |
| Quay repository description | `release quay description-set` | `--kroki-url`                                           | `--no-mermaid-images` |

The command described here names no target and replaces nothing unless
`--kroki-url` is given.

A block is recognized by the first word after the opening fence, `mermaid` in
lowercase. Two kinds of block cannot be replaced: one inside a list or a block
quote, and one whose image URL would exceed 4096 characters, the longest
request a Kroki service accepts by default. With `--strict`, and so in
`release build`, either fails with the block's line; without it the block stays
as code.

What the replacement brings with it:

- Every view of the index page fetches the images from the named service, and
  the diagram's source is part of that request. A published description cannot
  be changed, so the images of a released version depend on the service for as
  long as that version is listed. The link to the forge keeps working without
  it. The base URL may name a self-hosted Kroki.
- The image is a PNG. Mermaid's SVG output leaves label text to the reader's
  fonts and clips labels where those are wider than the service's, so the
  diagram is drawn completely on the service instead, at a fixed resolution.
- The service draws with its own Mermaid version, which can lag behind
  GitHub's. Open the prepared document's image URLs once before a release that
  uses new diagram syntax.
- The compressed part of the URL depends on the zlib library of the Python that
  runs the build, so two machines can produce different URLs for the same
  diagram. Both draw the same image.

## Compatibility and tests<a id="compatibility-and-tests"></a>

All 21 frozen project READMEs match their expected output with and without
`-s`. The 19 without HTML images also match their expected output with
`--collapse-header --strip-html --absolute-anchors`; ansible-docsmith and
ScanMole are refused in that form because of their HTML screenshots. The corpus
includes conclear, ansible-docsmith, ScanMole and 18 OCI integration-test
repositories. Their source revisions and SHA-256 values are recorded with the
fixtures.

Approved fixes beyond the original shell behaviour are covered by focused
fixtures: protected code/comments; fragment-bearing images and HTML attributes;
arbitrary image extensions; reference definitions; titled links; nested image
links; path normalization; and preservation of HTML formatting, file permissions
and line endings. These cases are intentional corrections, not a general
formatting pass.

The [development guide](../DEVELOPMENT.md) describes the fixture suite, the
corpus, rendering checks, licensing and repeatable `uv` commands. These
checks use temporary files. Package integration tests also build disposable
sample projects; they do not upload artifacts, run other projects' release
gates or rewrite committed READMEs.
