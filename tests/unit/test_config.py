# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from pathlib import Path

import pytest

from releasing.config import (
    ConfigError,
    DependencyPin,
    ReadmeConfig,
    load_release_config,
)


def project(tmp_path: Path, declaration: str, *, standalone: str | None = None) -> Path:
    (tmp_path / "README.md").write_text("# Example\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    if standalone is not None:
        (tmp_path / standalone).write_text(declaration, encoding="utf-8")
    else:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "example"\nversion = "1.0.0"\n\n[tool.releasing]\n'
            + declaration,
            encoding="utf-8",
        )
    return tmp_path


def test_the_changelog_path_names_the_file_whichever_format_owns_it(
    tmp_path: Path,
) -> None:
    # antsibull-changelog owns a directory of its own, and a report that says
    # "antsibull" instead of the file leaves the reader looking for it.
    (tmp_path / "README.md").write_text("# x\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (tmp_path / "galaxy.yml").write_text('version: "1.0.0"\n', encoding="utf-8")
    (tmp_path / "changelogs").mkdir()
    (tmp_path / "changelogs" / "changelog.yaml").write_text(
        "releases:\n", encoding="utf-8"
    )
    (tmp_path / "releasing.toml").write_text(
        'repository = "foundata/example"\nversion-files = ["galaxy.yml"]\n',
        encoding="utf-8",
    )

    keep_a_changelog = load_release_config(tmp_path)
    assert keep_a_changelog.changelog_path == "CHANGELOG.md"

    (tmp_path / "releasing.toml").write_text(
        'repository = "foundata/example"\necosystem = "ansible-collection"\n',
        encoding="utf-8",
    )
    collection = load_release_config(tmp_path)
    assert collection.changelog_path == "changelogs/changelog.yaml"


def test_minimal_declaration_applies_every_default(tmp_path: Path) -> None:
    config = load_release_config(project(tmp_path, 'repository = "foundata/example"\n'))
    assert config.source == tmp_path.resolve() / "pyproject.toml"
    assert (config.owner, config.name) == ("foundata", "example")
    assert (config.forge, config.index, config.ecosystem) == (
        "github",
        "pypi",
        "python",
    )
    assert config.version_files == ("pyproject.toml",)
    assert config.changelog == "CHANGELOG.md"
    assert config.changelog_format == "keep-a-changelog"
    assert config.tag("1.2.3") == "v1.2.3"
    assert config.tag_message_for("1.2.3") == "version 1.2.3"
    assert config.readmes == (ReadmeConfig(),)
    assert (config.readmes[0].mermaid_images, config.readmes[0].kroki_url) == (
        True,
        "https://kroki.io",
    )
    assert config.dependency_pins == ()


@pytest.mark.parametrize("name", ["releasing.toml", ".releasing.toml"])
def test_standalone_file_uses_the_same_keys(tmp_path: Path, name: str) -> None:
    # Both names carry the same declaration; the dotted one is for
    # repositories that keep their configuration in dotfiles.
    (tmp_path / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    config = load_release_config(
        project(
            tmp_path,
            'repository = "foundata/example"\nversion-files = ["VERSION"]\n',
            standalone=name,
        )
    )
    assert config.source.name == name
    assert config.version_files == ("VERSION",)


def test_full_declaration_round_trips(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        """repository = "foundata/product"
forge = "github"
index = "pypi"
ecosystem = "python"
version-files = ["pyproject.toml", "packages/gui/pyproject.toml"]
changelog = "CHANGELOG.md"
tag-format = "release-{version}"
tag-message = "{tag}: version {version}"
dependency-pins = [{ file = "packages/gui/pyproject.toml", name = "product" }]

[[tool.releasing.readmes]]
source-path = "README.md"
ref = "refs/heads/main"
simplify-badges = true
collapse-header = true
mermaid-images = false
kroki-url = "https://kroki.example/"
copies = ["packages/gui/README.md"]
""",
    )
    (root / "packages" / "gui").mkdir(parents=True)
    (root / "packages" / "gui" / "pyproject.toml").write_text("", encoding="utf-8")
    (root / "packages" / "gui" / "README.md").write_text("", encoding="utf-8")
    config = load_release_config(root)
    assert config.version_files == ("pyproject.toml", "packages/gui/pyproject.toml")
    assert config.tag("2.0.0") == "release-2.0.0"
    assert config.tag_message_for("2.0.0") == "release-2.0.0: version 2.0.0"
    assert config.dependency_pins == (
        DependencyPin(file="packages/gui/pyproject.toml", name="product"),
    )
    assert config.readmes == (
        ReadmeConfig(
            source_path="README.md",
            ref="refs/heads/main",
            simplify_badges=True,
            collapse_header=True,
            mermaid_images=False,
            kroki_url="https://kroki.example",
            copies=("packages/gui/README.md",),
        ),
    )


def test_ecosystem_defaults_for_collections_and_source_repositories(
    tmp_path: Path,
) -> None:
    root = project(
        tmp_path,
        'repository = "foundata/ansible-collection-example"\n'
        'ecosystem = "ansible-collection"\n',
        standalone="releasing.toml",
    )
    (root / "galaxy.yml").write_text("version: 1.0.0\n", encoding="utf-8")
    (root / "changelogs").mkdir()
    (root / "changelogs" / "changelog.yaml").write_text(
        "releases: {}\n", encoding="utf-8"
    )
    config = load_release_config(root)
    assert (config.index, config.version_files) == ("galaxy", ("galaxy.yml",))
    assert (config.changelog, config.changelog_format) == ("antsibull", "antsibull")

    # A source repository is released as its tag: no index, no version site.
    # The development-only pyproject.toml beside the declaration is not a site.
    (tmp_path / "source").mkdir()
    source = project(
        tmp_path / "source",
        'repository = "foundata/skeletons"\necosystem = "source-repository"\n',
        standalone=".releasing.toml",
    )
    (tmp_path / "source" / "pyproject.toml").write_text(
        '[project]\nname = "skeletons-development"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    config = load_release_config(source)
    assert (config.index, config.version_files) == ("none", ())
    assert config.changelog == "CHANGELOG.md"


def test_a_composer_package_is_announced_to_packagist(tmp_path: Path) -> None:
    root = project(
        tmp_path,
        'repository = "foundata/roundcube-plugin-identity-from-directory"\n'
        'ecosystem = "composer"\n',
        standalone="releasing.toml",
    )
    (root / "composer.json").write_text(
        '{"name": "foundata/identity_from_directory", "version": "v2.2.1"}\n',
        encoding="utf-8",
    )
    config = load_release_config(root)
    assert (config.index, config.version_files) == ("packagist", ("composer.json",))
    assert (config.changelog, config.changelog_format) == (
        "CHANGELOG.md",
        "keep-a-changelog",
    )
    (root / "composer.json").unlink()
    with pytest.raises(ConfigError, match=r"missing below .*: composer\.json"):
        load_release_config(root)


def composer(tmp_path: Path, declaration: str = "") -> Path:
    root = project(
        tmp_path,
        'repository = "foundata/roundcube-plugin-identity-from-directory"\n'
        'ecosystem = "composer"\n' + declaration,
        standalone="releasing.toml",
    )
    (root / "composer.json").write_text(
        '{"name": "foundata/identity_from_directory", "version": "v2.2.1"}\n',
        encoding="utf-8",
    )
    return root


def test_the_archive_prefix_follows_composer_json_unless_declared(
    tmp_path: Path,
) -> None:
    # None leaves the directory to the build, which reads composer.json at
    # the revision it packs.
    assert load_release_config(composer(tmp_path)).archive_prefix is None
    declared = composer(tmp_path, 'archive-prefix = "identity.from-directory_2"\n')
    assert load_release_config(declared).archive_prefix == "identity.from-directory_2"


@pytest.mark.parametrize(
    "value",
    [
        " ",
        ".",
        "..",
        "a/b",
        "../a",
        "a\\b",
        ".hidden",
        "-option",
        "trailing.",
        "trailing-",
        "with space",
        "caf\u00e9",
        "C:",
    ],
)
def test_an_archive_prefix_that_is_not_one_safe_directory_is_refused(
    tmp_path: Path, value: str
) -> None:
    root = composer(tmp_path, f"archive-prefix = {value!r}\n".replace("'", '"'))
    with pytest.raises(ConfigError, match="archive-prefix must"):
        load_release_config(root)


def test_a_composer_package_prepares_no_document(tmp_path: Path) -> None:
    # Packagist renders the README from the repository, so neither a README
    # nor a readmes entry belongs to the declaration.
    root = composer(tmp_path)
    (root / "README.md").unlink()
    assert load_release_config(root).readmes == ()
    for declared in ("readmes = []\n", '[[readmes]]\nsource-path = "README.md"\n'):
        with pytest.raises(
            ConfigError, match='readmes does not apply to ecosystem = "composer"'
        ):
            load_release_config(composer(tmp_path, declared))


def test_a_contact_is_one_plain_mail_address(tmp_path: Path) -> None:
    assert (
        load_release_config(project(tmp_path, 'repository = "a/b"\n')).contact is None
    )
    for address in (
        "releases@example.com",
        "first.last+releases@mail.example.co.uk",
        "o'brien@example.org",
    ):
        root = project(tmp_path, f'repository = "a/b"\ncontact = "{address}"\n')
        assert load_release_config(root).contact == address


@pytest.mark.parametrize(
    "value",
    [
        "Releases <releases@example.com>",
        "<releases@example.com>",
        "releases@example.com, ops@example.com",
        "releases@example.com ops@example.com",
        "mailto:releases@example.com",
        "releases@example.com (Releases)",
        "releases(at)example.com",
        "releases@localhost",
        "releases@example..com",
        "releases@-example.com",
        ".releases@example.com",
        "re..leases@example.com",
        "r\u00e9leases@example.com",
        "releases@example.com\n",
        '"releases"@example.com',
        "r\\eleases@example.com",
        "@example.com",
        "releases@",
        "x" * 65 + "@example.com",
        # Each part fits on its own, the whole address does not.
        "x" * 10 + "@" + ".".join(["a" * 61] * 4) + ".org",
    ],
)
def test_a_contact_that_is_not_one_plain_address_is_refused(
    tmp_path: Path, value: str
) -> None:
    # A JSON string is a TOML basic string, escapes included.
    root = project(tmp_path, f'repository = "a/b"\ncontact = {json.dumps(value)}\n')
    with pytest.raises(ConfigError, match="contact must be one plain mail address"):
        load_release_config(root)


def test_a_contact_must_be_a_string(tmp_path: Path) -> None:
    root = project(tmp_path, 'repository = "a/b"\ncontact = ["a@example.com"]\n')
    with pytest.raises(ConfigError, match="contact must be a non-empty string"):
        load_release_config(root)


def test_an_archive_prefix_belongs_to_the_composer_ecosystem(tmp_path: Path) -> None:
    root = project(
        tmp_path, 'repository = "foundata/example"\narchive-prefix = "example"\n'
    )
    with pytest.raises(ConfigError, match='only to ecosystem = "composer"'):
        load_release_config(root)


def test_the_former_hugo_ecosystem_is_named_a_source_repository(
    tmp_path: Path,
) -> None:
    hugo = project(
        tmp_path,
        'repository = "foundata/hugo-component-example"\n'
        'ecosystem = "hugo-component"\n',
        standalone="releasing.toml",
    )
    with pytest.raises(ConfigError, match="source-repository"):
        load_release_config(hugo)


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        ("", "repository is required"),
        ('repository = "example"\n', "owner/name"),
        ('repository = "foundata/example"\nrepositroy = "x"\n', "unknown key"),
        ('repository = "foundata/example"\nforge = "svn"\n', "forge must be one of"),
        ('repository = "foundata/example"\nindex = "npm"\n', "index must be one of"),
        ('repository = "foundata/example"\necosystem = "go"\n', "ecosystem must be"),
        ('repository = "foundata/example"\nversion-files = []\n', "at least one file"),
        (
            'repository = "foundata/example"\nversion-files = ["../x"]\n',
            "inside the project",
        ),
        (
            'repository = "foundata/example"\nversion-files = ["/etc/x"]\n',
            "inside the project",
        ),
        ('repository = "foundata/example"\nversion-files = ["a", "a"]\n', "twice"),
        ('repository = "foundata/example"\ntag-format = "release"\n', "{version}"),
        ('repository = "foundata/example"\ntag-format = "v{versoin}"\n', "{version}"),
        ('repository = "foundata/example"\ntag-message = "{author}"\n', "{tag}"),
        ('repository = "foundata/example"\nreadmes = []\n', "must not be empty"),
        (
            'repository = "foundata/example"\nreadmes = [{ source-path = "README.md", simplify = true }]\n',
            "unknown key",
        ),
        (
            'repository = "foundata/example"\nreadmes = [{ ref = "{branch}" }]\n',
            "{tag}",
        ),
        (
            'repository = "foundata/example"\nreadmes = [{ kroki-url = "kroki.io" }]\n',
            "kroki-url: URL bases must be absolute",
        ),
        (
            'repository = "foundata/example"\nreadmes = [{ kroki-url = true }]\n',
            "kroki-url must be a non-empty string",
        ),
        (
            'repository = "foundata/example"\nreadmes = [{ mermaid-images = "no" }]\n',
            "mermaid-images must be true or false",
        ),
        (
            'repository = "foundata/example"\ndependency-pins = [{ file = "pyproject.toml" }]\n',
            "package name",
        ),
        (
            'repository = "foundata/example"\nversion-files = ["missing.py"]\n',
            "missing.py",
        ),
        ('repository = "foundata/example"\nchangelog = "HISTORY.md"\n', "HISTORY.md"),
    ],
)
def test_invalid_declarations_are_rejected_with_a_reason(
    tmp_path: Path, declaration: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_release_config(project(tmp_path, declaration))


def test_missing_and_ambiguous_declarations(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="no release declaration") as absent:
        load_release_config(tmp_path)
    # The reason names every file that may declare one, so the reader of the
    # message knows what to create.
    assert "releasing.toml or .releasing.toml" in str(absent.value)
    project(tmp_path, 'repository = "foundata/example"\n')
    (tmp_path / "releasing.toml").write_text(
        'repository = "foundata/example"\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="ambiguous"):
        load_release_config(tmp_path)


def test_committed_file_callers_can_load_a_declaration_without_checkout_files(
    tmp_path: Path,
) -> None:
    root = project(tmp_path, 'repository = "foundata/example"\n')
    (root / "CHANGELOG.md").unlink()
    with pytest.raises(ConfigError, match="declared files are missing"):
        load_release_config(root)
    assert load_release_config(root, check_files=False).changelog == "CHANGELOG.md"


def test_skipping_checkout_files_does_not_skip_declaration_validation(
    tmp_path: Path,
) -> None:
    root = project(tmp_path, 'repository = "not-a-repository"\n')
    with pytest.raises(ConfigError, match="repository must be owner/name"):
        load_release_config(root, check_files=False)


def test_both_standalone_spellings_are_ambiguous(tmp_path: Path) -> None:
    # A leftover copy under the other name is reported, rather than losing to
    # whichever file the search order reads first.
    root = project(
        tmp_path, 'repository = "foundata/example"\n', standalone="releasing.toml"
    )
    (root / ".releasing.toml").write_text(
        'repository = "foundata/other"\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match=r"ambiguous.*[\\/]\.releasing\.toml"):
        load_release_config(root)


def test_unreadable_toml_and_missing_root(tmp_path: Path) -> None:
    (tmp_path / "releasing.toml").write_text("repository = \n", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot read"):
        load_release_config(tmp_path)
    with pytest.raises(ConfigError, match="must be a directory"):
        load_release_config(tmp_path / "absent")
    # Not UTF-8 is unreadable too, not a crash.
    (tmp_path / "releasing.toml").write_bytes(b'repository = "\xff/x"\n')
    with pytest.raises(ConfigError, match="cannot read"):
        load_release_config(tmp_path)


@pytest.mark.parametrize(
    "name, declaration",
    [
        ("pyproject.toml", '[tool.releasing]\nrepository = "foundata/example"\n'),
        ("releasing.toml", 'repository = "foundata/example"\n'),
        (".releasing.toml", 'repository = "foundata/example"\n'),
    ],
)
def test_a_committed_declaration_takes_the_place_of_the_exported_files(
    tmp_path: Path, name: str, declaration: str
) -> None:
    # export-ignore may keep the declaration out of an export, so a caller
    # passes it as the commit holds it; the named files are still checked in
    # the export, and a leftover declaration there does not count.
    root = project(tmp_path, 'repository = "foundata/leftover"\n')
    committed = {name: declaration.encode(), "unrelated.toml": b"not = 'read'\n"}

    config = load_release_config(root, committed=committed)

    assert (config.repository, config.source) == (
        "foundata/example",
        tmp_path.resolve() / name,
    )
    (root / "CHANGELOG.md").unlink()
    with pytest.raises(ConfigError, match="declared files are missing below"):
        load_release_config(root, committed=committed)


def test_a_committed_declaration_is_missing_or_ambiguous_as_files_are(
    tmp_path: Path,
) -> None:
    root = project(tmp_path, 'repository = "foundata/example"\n')
    with pytest.raises(ConfigError, match="no release declaration: expected"):
        load_release_config(root, committed={})
    with pytest.raises(ConfigError, match="no release declaration: expected"):
        load_release_config(
            root, committed={"pyproject.toml": b'[project]\nname = "x"\n'}
        )
    with pytest.raises(ConfigError, match="ambiguous"):
        load_release_config(
            root,
            committed={
                "releasing.toml": b'repository = "foundata/example"\n',
                ".releasing.toml": b'repository = "foundata/example"\n',
            },
        )
    with pytest.raises(ConfigError, match=r"cannot read .*releasing\.toml"):
        load_release_config(root, committed={"releasing.toml": b"\xff"})


@pytest.mark.parametrize("kind", ["plugin", "template"])
@pytest.mark.parametrize("second_site", [False, True])
def test_dokuwiki_uses_the_extension_files_without_a_readme(
    tmp_path: Path, kind: str, second_site: bool
) -> None:
    root = project(
        tmp_path,
        'repository = "foundata/wiki"\necosystem = "dokuwiki"\n',
        standalone=".releasing.toml",
    )
    (root / "README.md").unlink()
    descriptor = f"{kind}.info.txt"
    (root / descriptor).write_text("base wiki\ndate 2026-12-30\n", encoding="utf-8")
    if second_site:
        (root / "VERSION").write_text("2026-12-30\n", encoding="utf-8")
    config = load_release_config(root)
    assert config.version_files == (
        (descriptor, "VERSION") if second_site else (descriptor,)
    )
    assert config.index == "none"
    assert config.readmes == ()
    assert config.tag("2026-12-30") == "2026-12-30"


@pytest.mark.parametrize(
    "extra",
    [
        'index = "pypi"',
        'version-files = ["plugin.info.txt"]',
        "readmes = []",
        "dependency-pins = []",
        'changelog = "antsibull"',
        'tag-format = "v{version}"',
        'archive-prefix = "wiki"',
    ],
)
def test_dokuwiki_rejects_settings_that_conflict_with_extension_metadata(
    tmp_path: Path, extra: str
) -> None:
    root = project(
        tmp_path, f'repository = "foundata/wiki"\necosystem = "dokuwiki"\n{extra}\n'
    )
    (root / "plugin.info.txt").touch()
    with pytest.raises(ConfigError):
        load_release_config(root)


def test_dokuwiki_requires_one_unambiguous_regular_descriptor(tmp_path: Path) -> None:
    root = project(tmp_path, 'repository = "foundata/wiki"\necosystem = "dokuwiki"\n')
    assert load_release_config(root, check_files=False).version_files == ()
    with pytest.raises(ConfigError, match="exactly one"):
        load_release_config(root)
    (root / "plugin.info.txt").touch()
    (root / "template.info.txt").touch()
    with pytest.raises(ConfigError, match="exactly one"):
        load_release_config(root)
    (root / "template.info.txt").unlink()
    (root / "VERSION").mkdir()
    with pytest.raises(ConfigError, match="regular file"):
        load_release_config(root)
