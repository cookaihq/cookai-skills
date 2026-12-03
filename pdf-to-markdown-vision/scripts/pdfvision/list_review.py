"""Inspect the list nodes emitted for a portable Markdown document."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode


def block_location(node: SyntaxTreeNode) -> dict:
    location: dict = {"type": node.type}
    span = None if node.is_root else node.map
    if span is not None:
        start, end = span
        location["lines"] = [start + 1, end]
    return location


def rendered_lists(parser: MarkdownIt, markdown: str) -> list[dict]:
    root = SyntaxTreeNode(parser.parse(markdown))
    lists: list[dict] = []

    def visit(parent: SyntaxTreeNode) -> None:
        previous = None
        for node in parent.children:
            if node.type in {"bullet_list", "ordered_list"}:
                entry = {
                    **block_location(node),
                    "tag": node.tag,
                    "marker": node.markup,
                    "parent": block_location(parent),
                    "previous_block": block_location(previous) if previous is not None else None,
                    "items": [block_location(item)["lines"] for item in node.children],
                }
                if node.type == "ordered_list":
                    entry["start"] = node.attrs.get("start", 1)
                lists.append(entry)
            visit(node)
            previous = node

    visit(root)
    return lists


def review_lists(path: Path) -> dict:
    content = path.read_bytes()
    markdown = content.decode("utf-8")
    return {
        "status": "ok",
        "input": str(path.resolve()),
        "sha256": sha256(content).hexdigest(),
        "commonmark": rendered_lists(MarkdownIt("commonmark"), markdown),
        "workflow_review": rendered_lists(MarkdownIt("commonmark", {"html": False}).enable("table"), markdown),
    }
