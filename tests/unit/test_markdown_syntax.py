# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from releasing.markdown import Destination, Diagram, Document, HtmlTag, analyze


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_analysis_records_original_offsets_and_html_attributes(newline: str) -> None:
    markup = '<img src="./logo.svg" height="128">'
    source = newline.join(
        ["Title", "", "- `[guide](./guide.md)` [guide](./guide.md)", markup, ""]
    )
    guide = source.rindex("./guide.md")
    logo = source.index("./logo.svg")
    document = analyze(source)
    assert type(document) is Document
    assert document.destinations == [
        Destination(guide, guide + len("./guide.md"), "./guide.md"),
        Destination(logo, logo + len("./logo.svg"), "./logo.svg", True, True),
    ]
    assert document.tags == [
        HtmlTag(
            source.index(markup),
            source.index(markup) + len(markup),
            "img",
            {"src": "./logo.svg", "height": "128"},
        )
    ]
    assert document.image_links == []
    assert document.unsupported == []
    assert document.code_blocks == []


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_analysis_preserves_reference_order_and_simplification_coordinates(
    newline: str,
) -> None:
    badge = "![badge](./badge.svg)"
    source = newline.join(
        [
            "![logo][logo]",
            "",
            "[logo]: ./logo.svg",
            "",
            f"[{badge}](./page.md)",
            "",
            '<img srcset="small.png 1x">',
            "",
            "```text",
            "[code](./code.md)",
            "```",
            "",
        ]
    )
    document = analyze(source)
    assert [
        (item.start, item.end, item.value, item.image) for item in document.destinations
    ] == [
        (source.index(value), source.index(value) + len(value), value, is_image)
        for value, is_image in [
            ("./logo.svg", True),
            ("./page.md", False),
            ("./badge.svg", True),
        ]
    ]
    assert document.image_links == [
        (source.index(badge), source.index(badge) + len(badge), "badge")
    ]
    assert document.unsupported == [
        (
            source.index("<img"),
            "srcset requires explicit handling; it is outside the supported attribute scope",
        )
    ]
    assert document.code_blocks == [(source.index("```text"), len(source))]


def test_analysis_state_belongs_to_each_document() -> None:
    source = '<img src="./logo.svg">'
    first, second = analyze(source), analyze(source)
    assert first == second
    first.destinations.clear()
    first.tags[0].attributes["src"] = "changed"
    first.tags.clear()
    first.image_links.append((0, 1, "x"))
    first.unsupported.append((0, "unsupported"))
    first.code_blocks.append((0, 1))
    assert second == analyze(source)
    assert analyze("") == Document()


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_analysis_records_comments_declarations_and_raw_html_spans(
    newline: str,
) -> None:
    block = "<!--" + newline + "header" + newline + "-->"
    inline = "<!-- inline -->"
    source = newline.join(
        [
            "# Title",
            "",
            block,
            "",
            f"Text {inline} <br> `<!-- code -->`",
            "",
            "<!DOCTYPE html>",
            "",
            "<?php echo 1; ?>",
            "",
        ]
    )
    document = analyze(source)
    block_start = source.index(block)
    inline_start = source.index(inline)
    br = source.index("<br>")
    assert document.comments == [
        (block_start, block_start + len(block)),
        (inline_start, inline_start + len(inline)),
    ]
    assert document.declarations == [
        source.index("<!DOCTYPE"),
        source.index("<?php"),
    ]
    assert document.inline_html == [
        (inline_start, inline_start + len(inline)),
        (br, br + len("<br>")),
    ]
    assert [start for start, _ in document.html_blocks] == [
        block_start,
        source.index("<!DOCTYPE"),
        source.index("<?php"),
    ]
    assert document.html_blocks[0][1] == source.index(newline + newline + "Text") + len(
        newline
    )


def test_analysis_records_inline_html_before_a_soft_line_break() -> None:
    source = "A<br>\nB <br>  \nC<br>D <b>x</b>\nE<br>\n\nF<br>\n"
    assert analyze(source).soft_break_html == [
        source.index("<br>"),
        source.index("</b>"),
    ]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_analysis_records_mermaid_blocks_with_their_lines_and_source(
    newline: str,
) -> None:
    first = newline.join(["```mermaid", "flowchart TD", "    a --> b", "```", ""])
    second = newline.join(["~~~~ mermaid title", "pie", "~~~~", ""])
    nested = newline.join(["- item", "", "  ```mermaid", "  graph LR", "  ```", ""])
    source = newline.join(["Text", "", first, second, "```sh", "ls", "```", "", nested])
    document = analyze(source)
    at_first, at_second = source.index(first), source.index(second)
    at_nested = source.index("  ```mermaid")
    assert document.diagrams == [
        Diagram(at_first, at_first + len(first), "flowchart TD\n    a --> b\n"),
        Diagram(at_second, at_second + len(second), "pie\n"),
        Diagram(at_nested, len(source), "graph LR\n", True),
    ]
    assert len(document.code_blocks) == 4


@pytest.mark.parametrize(
    "block",
    [
        "```Mermaid\na\n```\n",
        "```mermaidx\na\n```\n",
        "```text mermaid\na\n```\n",
        "```\nmermaid\n```\n",
        "    mermaid\n",
        "`mermaid`\n",
    ],
)
def test_analysis_takes_only_a_fence_declared_as_mermaid_for_a_diagram(
    block: str,
) -> None:
    assert analyze(block).diagrams == []


def test_analysis_records_an_unclosed_mermaid_block_up_to_the_end() -> None:
    source = "```mermaid\ngraph LR"
    assert analyze(source).diagrams == [Diagram(0, len(source), "graph LR")]
