from hashlib import sha256
from pathlib import Path
import json


def test_review_lists_tracks_rendered_siblings_and_direct_items(command, tmp_path):
    markdown = tmp_path / "review with spaces.md"
    content = (
        "- Contents first\n\n"
        "- Contents continued\n\n"
        "* Specification\n"
        "  * Nested specification\n\n"
        "## Original title\n\n"
        "0. Step zero\n"
        "1. Step one\n\n"
        "1) Independent step\n\n"
        "Original paragraph.\n\n"
        "1) Another step\n\n"
        "```text\n- Example code\n```\n"
    ).replace("\n", "\r\n").encode("utf-8")
    markdown.write_bytes(content)

    report = command("review-lists", "--input", markdown)

    assert report["status"] == "ok"
    assert report["sha256"] == sha256(content).hexdigest()
    for renderer in ("commonmark", "workflow_review"):
        first, second, nested, numbered, independent, after_paragraph = report[renderer]
        assert [entry["tag"] for entry in report[renderer]] == ["ul", "ul", "ul", "ol", "ol", "ol"]
        assert [start for start, _ in first["items"]] == [1, 3]
        assert second["previous_block"] == {"type": "bullet_list", "lines": first["lines"]}
        assert second["parent"] == {"type": "root"}
        assert len(second["items"]) == 1
        assert nested["parent"]["type"] == "list_item"
        assert nested["items"][0][0] == 6
        assert numbered["start"] == 0
        assert numbered["previous_block"] == {"type": "heading", "lines": [8, 8]}
        assert independent["previous_block"]["type"] == "ordered_list"
        assert after_paragraph["previous_block"] == {"type": "paragraph", "lines": [15, 15]}


def test_review_lists_uses_the_review_pages_table_and_html_options(command, tmp_path):
    markdown = tmp_path / "review.md"
    markdown.write_text("| Heading |\n| --- |\n| Value |\n\n- Item\n", encoding="utf-8")

    report = command("review-lists", "--input", markdown)

    assert report["commonmark"][0]["previous_block"]["type"] == "paragraph"
    assert report["workflow_review"][0]["previous_block"]["type"] == "table"

    markdown.write_text("<div>\n- Item\n</div>\n", encoding="utf-8")
    report = command("review-lists", "--input", markdown)

    assert report["commonmark"] == []
    assert report["workflow_review"][0]["items"][0][0] == 2


def test_parseable_list_with_unresolved_source_membership_stays_partial(command, pdf, tmp_path):
    started = command("start", pdf, "--project", tmp_path, "--owner", "test-host",
                      "--vision", "available", "--pages", "1", "--no-cleaning")
    task = Path(started["task_dir"])
    scope = ("--task", task, "--writer", started["writer"])
    command("render", *scope, "--page", 1)
    payload = tmp_path / "uncertain-page.json"
    payload.write_text(json.dumps({
        "printed_page": "1",
        "review": "Compared the list boundary with the source and retained the unresolved membership.",
        "blocks": [{"id": "items", "bbox": [0.1, 0.1, 0.9, 0.9], "markdown": "- One\n- Two",
                    "image": False, "rules": ["reading-order"], "reason": "The source boundary is unclear."}],
        "issues": [{"block": "items", "message": "The second item may belong to a separate group.", "blocking": True}],
    }), encoding="utf-8")
    entry = command("submit-page", *scope, "--page", 1, "--input", payload)

    result = command("finish", *scope)
    report = command("review-lists", "--input", task / result["versions"][-1] / "document.md")

    assert report["status"] == "ok" and len(report["workflow_review"][0]["items"]) == 2
    assert entry["status"] == "review" and result["status"] == "partial"
    assert result["current_result"] is None and result["writer"] is None
