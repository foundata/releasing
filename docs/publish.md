# Uploading what was validated

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

```sh
release publish "../dist-${version}/artifacts.json"
```

Uploads the files the manifest names, after re-checking each digest against
the bytes on disk. A file beside them that the manifest does not name is a
refusal:

```text
Error: the files beside the manifest are not the validated set:
  releasing-1.0.2.tar.gz: not in the manifest
```

It also refuses a file the manifest names but the directory lacks, and one
whose content no longer matches its recorded digest.

Before invoking an upload tool, every input is copied into a private temporary
directory and the copy is checked against the planned digest. Changes between
planning and staging abort the upload; later changes to the originals cannot
change the copies being sent. All staged copies are removed after success,
failure or interruption. A dry run creates no staging files.

The declaration's `index` decides which tool does the upload: `uv publish` for
PyPI, `ansible-galaxy collection publish` for Ansible Galaxy, one file at a
time. Packagist takes no upload and is notified instead; see
[Notifying Packagist](#packagist). An ecosystem that publishes nothing is
refused rather than silently skipped.

`--dry-run` lists what would be sent and uploads nothing.

Galaxy publication, including its dry run, requires passing `ansibleSanity`
evidence from [the build gate](./build.md#ansible-sanity). The tested revision
and artifact digests must match the manifest. Old manifests and those created
with `release artifacts manifest` have no such evidence: rebuild the release
with `release build` before publishing. There is no skip flag. PyPI publication
continues to accept the existing manifest format.

## Interrupted uploads

An upload failure reports three sets: files confirmed by successful tool calls,
files whose remote outcome is unconfirmed, and files not yet attempted. For
Galaxy, a later failure retains the successful earlier calls and stops before
the remaining files. A failed PyPI batch leaves every file in that batch
unconfirmed; a lost response does not prove the server rejected the upload.

The command does not retry or automatically skip files. Inspect the index before
retrying. An existing filename may be skipped only after its remote SHA-256
matches the original manifest; a mismatch requires investigation, not an
overwrite. Keep the original manifest as the release record. Library callers
can inspect `UploadError.completed`, `.uncertain` and `.pending`.

## Credentials

The index's own tool reads them: from the environment, from trusted publishing,
or from its own configuration. This command accepts no credential as an
argument, and warns before an upload when it can find none. Packagist has no
such tool; see [The Packagist credential](#packagist-credential).

For PyPI that is `UV_PUBLISH_TOKEN`. For Ansible Galaxy there is no single
variable: `ansible-galaxy` builds the name from the server's own name and reads
it only for a server `ANSIBLE_GALAXY_SERVER_LIST` names, so all three belong
together.

```sh
export ANSIBLE_GALAXY_SERVER_LIST=galaxy
export ANSIBLE_GALAXY_SERVER_GALAXY_URL=https://galaxy.ansible.com/api/
export ANSIBLE_GALAXY_SERVER_GALAXY_TOKEN="${token}"
```

The name `galaxy` is a label of your choosing; it only has to match in all
three. A token file works too: `ANSIBLE_GALAXY_TOKEN_PATH` pointing at a file
that holds `token: ...`.

```sh
printf 'PyPI API token: '
read -rs UV_PUBLISH_TOKEN
printf '\n'
export UV_PUBLISH_TOKEN

release publish "../dist-${version}/artifacts.json"

unset UV_PUBLISH_TOKEN
```

A version can be uploaded only once. Run `release artifacts verify` or this
command's dry run first if you want to see the set before it leaves.

## Notifying Packagist<a id="packagist"></a>

Packagist reads a Composer package from its repository at the release tag, so
there is nothing to upload. For `index = "packagist"` the command sends one
notification instead, the
[update request Packagist documents](https://packagist.org/apidoc#update-package):

```text
POST https://packagist.org/api/update-package
Authorization: Bearer USERNAME:API_TOKEN
Content-Type: application/json

{"repository": "https://github.com/OWNER/NAME"}
```

The repository URL is the forge's page for the declaration's `repository`. The
notification is sent on every release, also where a GitHub hook tells Packagist
about each push, because a hook that missed one leaves the release unlisted
without anyone noticing. The manifest supplies the version for the narration.
The files beside it are neither checked nor read: Packagist does not receive
them, and `release forge release-create` checks them when it attaches them.

Packagist answers once it has queued the update, before it reads the
repository, so a success means queued rather than listed;
[`release verify`](./verify.md#packagist) checks what Packagist lists. A
refusal names Packagist's reason. HTTP 403 means the credential was not
accepted. HTTP 404 means Packagist knows no package at that URL that the user
maintains; a new package is submitted once at
<https://packagist.org/packages/submit>. A notification that got no answer may
still have arrived, and sending it again is harmless.

### The Packagist credential<a id="packagist-credential"></a>

The notification needs a Packagist user name and one of the API tokens on that
user's profile page. Packagist offers a safe token and a main token, and its
[update request](https://packagist.org/apidoc#update-package) accepts either.
Use the safe one: Packagist
[recommends it](https://packagist.org/apidoc#authentication) wherever a token
might not stay secret, because a leaked safe token does little harm. The main
token is required only for the requests Packagist marks unsafe, such as
creating or editing a package.

The credential comes from a file, never from an argument or the value of a
variable. `PACKAGIST_TOKEN_PATH` names a file that holds `USERNAME:API_TOKEN`
on one line, belongs to you and grants nothing to anyone else (`chmod 600`).
A file that others may read, a symbolic link, a missing file or one that holds
anything else is refused before any request is made, and the refusal never
quotes the file's content.

```sh
token_file="${HOME}/.config/packagist-token"
(umask 077 && touch "${token_file}")
chmod 600 "${token_file}" # also narrows a file that already existed
printf 'Packagist safe API token: '
read -rs token
printf '\n'
printf '%s:%s\n' "<CHANGEME username>" "${token}" > "${token_file}"
unset token

export PACKAGIST_TOKEN_PATH="${token_file}"
release publish "../dist-${version}/artifacts.json"
```

The token is sent only in the `Authorization` header, which Packagist
recommends because it keeps the token out of URLs and logs, and the header is
not repeated on a redirect. It appears in no argument, narration or message,
and where Packagist's answer quotes it, the token is replaced by `********`.

A dry run shows the request it would send with the token replaced the same
way:

```text
» Would send POST https://packagist.org/api/update-package with Authorization: Bearer maintainer:******** and {"repository": "https://github.com/foundata/roundcube-plugin-identity-from-directory"}
» Would publish 2.2.1 to packagist
```

The dry run still reads and checks the file `PACKAGIST_TOKEN_PATH` names, so a
file the real run would refuse is refused now. Without the variable, it warns
and shows `USERNAME` in place of the user name; the real run refuses.
