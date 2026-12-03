# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Upload exactly the files a manifest names, and nothing else.

``uv publish dist/*`` trusts a glob, and a glob picks up whatever the last
build left behind. Taking the manifest instead makes the upload set the
validated set by construction: every file is named, its digest is re-checked
against the bytes on disk, and a file beside them that nobody validated is a
refusal rather than an extra upload.

Packagist takes no upload. It reads a release from the repository at its tag,
so publishing there is a notification: one request asking Packagist to read
the repository again. The files beside the manifest are neither checked nor
sent; the manifest supplies the version.

Credentials for an upload never pass through here. The index tool reads them
from the environment, from trusted publishing, or from its own configuration.
Packagist has no such tool, so the notification reads ``USERNAME:API_TOKEN``
from the file ``PACKAGIST_TOKEN_PATH`` names, which only its owner may read.
It is sent only in the Authorization header, and never appears in an
argument, the narration or a message.
"""

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from releasing import _secret_file, artifacts, fetch, processes, reporting
from releasing._artifact_staging import Upload, stage
from releasing.artifacts import Manifest

# Indexes that take the manifest's files, and those that are only told to look.
_UPLOADED = frozenset({"pypi", "galaxy"})
_NOTIFIED = frozenset({"packagist"})

PACKAGIST_API = "https://packagist.org/api/update-package"
PACKAGIST_TOKEN_PATH = "PACKAGIST_TOKEN_PATH"
_PACKAGIST_SUBMIT = "https://packagist.org/packages/submit"
_MAX_ANSWER_BYTES = 1024 * 1024
_MAX_REASON_CHARS = 300
# How Packagist's own documentation writes a redacted token.
_REDACTED = "********"

# What credential_warning returns: the warning and how to provide a credential.
CredentialWarning = tuple[str, tuple[str, ...]]

# uv reads either a token or a password; both mean a credential is present.
_PYPI_VARIABLES = ("UV_PUBLISH_TOKEN", "UV_PUBLISH_PASSWORD")

# Galaxy has no single variable. ansible-core builds the name from the server's
# own name and only for a server that GALAXY_SERVER_LIST names, so a token set
# under any other name is read by nobody and the upload fails unauthenticated.
_GALAXY_LIST = "ANSIBLE_GALAXY_SERVER_LIST"
_GALAXY_TOKEN_PATH = "ANSIBLE_GALAXY_TOKEN_PATH"


class PublishError(RuntimeError):
    """The manifest's files cannot be published as they stand."""


class UploadError(PublishError):
    """An upload stopped with confirmed, uncertain and unattempted files."""

    def __init__(
        self,
        reason: str,
        *,
        completed: tuple[str, ...],
        uncertain: tuple[str, ...],
        pending: tuple[str, ...],
    ) -> None:
        """Keep the partial result available to CLI and library callers."""
        self.completed = completed
        self.uncertain = uncertain
        self.pending = pending
        super().__init__(
            f"{reason}\n"
            f"Confirmed by the upload tool: {', '.join(completed) or 'none'}\n"
            f"Outcome unconfirmed: {', '.join(uncertain) or 'none'}\n"
            f"Not attempted: {', '.join(pending) or 'none'}\n"
            "Check the index before retrying: an unconfirmed upload may already exist. "
            "Skip an existing file only after its remote digest matches the manifest."
        )


@dataclass(frozen=True)
class PublishPlan:
    """The exact files an upload would send, or the repository to announce.

    ``repository_url`` is set for an index that is notified instead of
    receiving files, and names the repository it is asked to read again.
    """

    index: str
    version: str
    uploads: tuple[Upload, ...]
    repository_url: str | None = None

    @property
    def files(self) -> tuple[Path, ...]:
        """The original paths, for reporting and dry runs only."""
        return tuple(item.path for item in self.uploads)


def plan(
    manifest: Manifest,
    directory: Path,
    *,
    index: str,
    repository_url: str | None = None,
) -> PublishPlan:
    """Re-verify the manifest against the directory and list what to upload.

    Packagist is notified rather than sent files, so for it nothing in the
    directory is read: the plan records the manifest's version and
    ``repository_url``, the forge's URL of the repository Packagist reads.
    """
    if index in _NOTIFIED:
        if not repository_url:
            raise PublishError(f"notifying {index} needs the repository URL")
        return PublishPlan(
            index=index,
            version=manifest.version,
            uploads=(),
            repository_url=repository_url,
        )
    if index not in _UPLOADED:
        raise PublishError(f"the {index} index publishes nothing")
    if index == "galaxy":
        artifacts.require_ansible_sanity(manifest)
    reporting.phase(
        f"Re-checking {len(manifest.artifacts)} file(s) against the manifest"
    )
    problems = artifacts.verify_manifest(manifest, directory)
    if problems:
        raise PublishError(
            "the files beside the manifest are not the validated set:\n  "
            + "\n  ".join(problems)
        )
    uploads = tuple(
        Upload(directory.absolute() / entry.filename, entry.sha256)
        for entry in manifest.artifacts
    )
    return PublishPlan(index=index, version=manifest.version, uploads=uploads)


def execute(
    prepared: PublishPlan,
    *,
    dry_run: bool = False,
    environ: Mapping[str, str] | None = None,
    contact: str | None = None,
) -> list[str]:
    """Upload the planned files through the index's own tool, or notify the index.

    Return the names of the files sent, which for a notification are none.
    A dry run of the notification still reads the token file when
    ``PACKAGIST_TOKEN_PATH`` names one, in ``environ`` or else the process
    environment, so an unusable file is found before the real run. The
    notification's User-Agent carries ``contact``, the declaration's mail
    address, when there is one.
    """
    if prepared.index in _NOTIFIED:
        if not prepared.repository_url:
            raise PublishError(f"notifying {prepared.index} needs the repository URL")
        env = os.environ if environ is None else environ
        _notify_packagist(
            prepared.repository_url, env, dry_run=dry_run, contact=contact
        )
        return []
    if not prepared.uploads:
        raise PublishError("no artifacts are planned for upload")
    if dry_run:
        return [path.name for path in prepared.files]
    with stage(prepared.uploads) as files:
        _upload(prepared.index, files)
    return [path.name for path in prepared.files]


def _upload(index: str, files: tuple[Path, ...]) -> None:
    if index == "pypi":
        uv = str(processes.executable("uv"))
        try:
            processes.run(
                [uv, "publish", *[str(path) for path in files]],
                timeout=1800,
                stream=True,
                echo=True,
            )
        except processes.ProcessError as exc:
            raise UploadError(
                str(exc),
                completed=(),
                uncertain=tuple(path.name for path in files),
                pending=(),
            ) from exc
    else:
        galaxy = str(processes.executable("ansible-galaxy"))
        for position, path in enumerate(files):
            try:
                processes.run(
                    [galaxy, "collection", "publish", str(path)],
                    timeout=1800,
                    stream=True,
                    echo=True,
                )
            except processes.ProcessError as exc:
                raise UploadError(
                    str(exc),
                    completed=tuple(item.name for item in files[:position]),
                    uncertain=(path.name,),
                    pending=tuple(item.name for item in files[position + 1 :]),
                ) from exc


def _notify_packagist(
    repository_url: str,
    env: Mapping[str, str],
    *,
    dry_run: bool,
    contact: str | None = None,
) -> None:
    """Ask Packagist to read the repository again, or say what would be sent."""
    credential = _packagist_credential(env, required=not dry_run)
    body = json.dumps({"repository": repository_url})
    if credential is None or dry_run:
        user = "USERNAME" if credential is None else credential.partition(":")[0]
        reporting.phase(
            f"Would send POST {PACKAGIST_API} with Authorization: Bearer "
            f"{user}:{_REDACTED} and {body}"
        )
        return
    request = urllib.request.Request(
        PACKAGIST_API,
        data=body.encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": fetch.user_agent(contact),
        },
        method="POST",
    )
    # urllib copies ordinary headers onto the request it makes for a redirect;
    # an unredirected one reaches packagist.org and nothing it points to.
    request.add_unredirected_header("Authorization", f"Bearer {credential}")
    try:
        with urllib.request.urlopen(request, timeout=fetch.TIMEOUT) as response:
            content = response.read(_MAX_ANSWER_BYTES + 1)
            status = response.status
            answered = response.url
    except urllib.error.HTTPError as exc:
        reason = _packagist_reason(exc, credential)
        exc.close()
        reporting.request("POST", PACKAGIST_API, exc.code)
        raise PublishError(
            _packagist_refusal(exc.code, reason, repository_url)
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reporting.request("POST", PACKAGIST_API, "failed")
        raise PublishError(
            f"{PACKAGIST_API}: no answer ({_redact(str(exc), credential)}); the "
            "notification may have arrived, and sending it again is harmless"
        ) from exc
    reporting.request("POST", PACKAGIST_API, status)
    if answered != PACKAGIST_API:
        # urllib follows a 301, 302 or 303 with a GET that carries neither the
        # body nor the credential, so the answer is about another request.
        raise PublishError(
            f"{PACKAGIST_API}: Packagist redirected the notification to "
            f"{answered}, whose answer confirms nothing; the notification may "
            "not have arrived"
        )
    try:
        answer = json.loads(content.decode("utf-8"))
    except ValueError:
        answer = None
    if (
        len(content) > _MAX_ANSWER_BYTES
        or not isinstance(answer, dict)
        or answer.get("status") != "success"
    ):
        reason = _message(answer, credential)
        raise PublishError(
            f"{PACKAGIST_API}: Packagist did not confirm the update "
            f"(HTTP {status}){reason}"
        )


def _packagist_credential(env: Mapping[str, str], *, required: bool) -> str | None:
    """``USERNAME:API_TOKEN`` from the file the environment names.

    None when no file is named and ``required`` is false, as in a dry run. A
    named file is always read and checked, so a dry run finds a broken one.
    """
    configured = env.get(PACKAGIST_TOKEN_PATH)
    if not configured:
        if required:
            raise PublishError(
                f"{PACKAGIST_TOKEN_PATH} is unset; it must name the file that "
                "holds USERNAME:API_TOKEN for Packagist"
            )
        return None
    path = Path(configured)
    try:
        credential = _secret_file.read(path)
    except _secret_file.SecretFileError as exc:
        raise PublishError(str(exc)) from exc
    username, separator, token = credential.partition(":")
    # http.client encodes a header as Latin-1 and quotes a value it refuses,
    # so only a plain ASCII credential can never end up in an exception.
    if not separator or not username or not token or not credential.isascii():
        raise PublishError(
            f"the token file {path} must hold USERNAME:API_TOKEN, the Packagist "
            "user name and its API token joined by a colon"
        )
    return credential


def _packagist_reason(error: urllib.error.HTTPError, credential: str) -> str:
    """The reason Packagist gives in an error body, without the credential."""
    try:
        document = json.loads(error.read(64 * 1024).decode("utf-8"))
    except (OSError, ValueError):
        return ""
    return _message(document, credential)


def _message(document: object, credential: str) -> str:
    """Packagist's own short explanation, prefixed for appending to a message.

    The credential is redacted before the text is shortened: a cut through
    the token would leave a part of it that no longer matches.
    """
    if not isinstance(document, dict) or not isinstance(document.get("message"), str):
        return ""
    text = _redact(" ".join(str(document["message"]).split()), credential)
    text = text[:_MAX_REASON_CHARS]
    return f": {text}" if text else ""


def _redact(text: str, credential: str) -> str:
    """Replace the credential and its token wherever an answer quotes them."""
    token = credential.partition(":")[2]
    return text.replace(credential, _REDACTED).replace(token, _REDACTED)


def _packagist_refusal(code: int, reason: str, repository_url: str) -> str:
    if code in (401, 403):
        return (
            f"{PACKAGIST_API}: Packagist did not accept the credential "
            f"(HTTP {code}){reason}; the file {PACKAGIST_TOKEN_PATH} names must "
            "hold the user name and API token of a maintainer of the package"
        )
    if code == 404:
        return (
            f"{PACKAGIST_API}: Packagist knows no package at {repository_url} "
            f"that this user maintains (HTTP 404){reason}; a new package is "
            f"submitted once at {_PACKAGIST_SUBMIT}"
        )
    return f"{PACKAGIST_API}: HTTP {code}{reason}"


def credential_warning(
    index: str, environ: Mapping[str, str] | None = None
) -> CredentialWarning | None:
    """Why the index's tool would find no credential, or None when it will.

    An upload can also be authorised by trusted publishing or by a
    configuration file, so a negative answer is a warning rather than a
    refusal. It exists because the alternative is a rejected upload after the
    tag is already pushed. Packagist's notification has no other way in: its
    warning comes before a dry run, and the real run refuses.
    """
    env = os.environ if environ is None else environ
    check = _CREDENTIAL_CHECKS.get(index)
    return None if check is None else check(env)


def _pypi_warning(env: Mapping[str, str]) -> CredentialWarning | None:
    """The token or password uv reads from the environment."""
    if any(env.get(name) for name in _PYPI_VARIABLES):
        return None
    return (f"{_PYPI_VARIABLES[0]} is unset; uv may use a configured credential", ())


def _galaxy_warning(env: Mapping[str, str]) -> CredentialWarning | None:
    """The Galaxy credential a named server or a token file provides."""
    for name in (part.strip() for part in env.get(_GALAXY_LIST, "").split(",")):
        if not name:
            continue
        prefix = f"ANSIBLE_GALAXY_SERVER_{name.upper()}_"
        if env.get(f"{prefix}TOKEN"):
            return None
        if env.get(f"{prefix}USERNAME") and env.get(f"{prefix}PASSWORD"):
            return None
    if _galaxy_token_file(env) is not None:
        return None
    return (
        "no Galaxy credential found; ansible-galaxy names the variable after "
        "the server and reads it only for a server it was told about",
        (
            "export ANSIBLE_GALAXY_SERVER_LIST=galaxy",
            "export ANSIBLE_GALAXY_SERVER_GALAXY_URL=https://galaxy.ansible.com/api/",
            "export ANSIBLE_GALAXY_SERVER_GALAXY_TOKEN=...",
            f"or point {_GALAXY_TOKEN_PATH} at a file holding 'token: ...'",
        ),
    )


def _galaxy_token_file(env: Mapping[str, str]) -> Path | None:
    """The token file ansible-galaxy would read, when it holds anything.

    ansible-core creates the file empty on first use, so an empty one is the
    absence of a credential rather than one.
    """
    configured = env.get(_GALAXY_TOKEN_PATH)
    if configured:
        path = Path(configured)
    else:
        home = env.get("ANSIBLE_HOME")
        path = (Path(home) if home else Path.home() / ".ansible") / "galaxy_token"
    try:
        return path if path.is_file() and path.stat().st_size > 0 else None
    except OSError:
        return None


def _packagist_warning(env: Mapping[str, str]) -> CredentialWarning | None:
    """The token file the notification reads, when the environment names one."""
    if env.get(PACKAGIST_TOKEN_PATH):
        return None
    return (
        f"{PACKAGIST_TOKEN_PATH} is unset; Packagist takes no notification "
        "without a credential",
        (
            f"export {PACKAGIST_TOKEN_PATH}=FILE",
            "FILE holds USERNAME:API_TOKEN and only you may read it (chmod 600)",
            "the safe API token from the Packagist profile page is enough",
        ),
    )


# Where each index's credential comes from, keyed like the declaration's index.
_CREDENTIAL_CHECKS: dict[
    str, Callable[[Mapping[str, str]], CredentialWarning | None]
] = {
    "pypi": _pypi_warning,
    "galaxy": _galaxy_warning,
    "packagist": _packagist_warning,
}
