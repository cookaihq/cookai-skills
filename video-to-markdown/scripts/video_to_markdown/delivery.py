"""Finalize names and publish a portable Markdown copy without overwriting files."""
from __future__ import annotations

import hashlib
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import quote, unquote

from . import media, paths, review, state


class DeliveryError(ValueError):
    pass


def initialize(video: str, task_name: str, copy_directory: Path | None) -> dict:
    return {
        "timestamp": task_name.split("-", 1)[0],
        "original_filename": paths.source_filename(video),
        "copy_directory": str(copy_directory) if copy_directory else None,
        "name_decision": None,
        "title": None,
        "status": "pending",
    }


def reopen_illustrations(task_dir: Path, manifest: dict, *, document: Path, report_path: Path, reason: str) -> dict:
    """Import a reviewed edition while retaining the original draft and receipts."""
    reason = reason.strip()
    if not reason:
        raise DeliveryError("provide the reason for reopening this draft as illustrations")
    input_bytes = document.read_bytes()
    input_report = state.read_json(report_path)
    if not isinstance(input_report, dict) or input_report.get("document") != document.name:
        raise DeliveryError("the review report must identify the supplied Markdown filename")
    input_identity = {
        "input_document_sha256": hashlib.sha256(input_bytes).hexdigest(),
        "input_review_sha256": hashlib.sha256(state.canonical_json(input_report)).hexdigest(),
        "reason": reason,
    }
    reopening = manifest.get("illustrations_reopened")
    if reopening:
        if any(reopening[key] != value for key, value in input_identity.items()):
            raise DeliveryError("this task already has an illustrations edition; edit its working document and report")
        return _reopened_edition(task_dir, manifest)
    if (state.visual_mode(manifest) != "evidence" or not manifest.get("draft_delivered_once")
            or manifest.get("delivery", {}).get("status") != "complete"):
        raise DeliveryError("illustrations-reopen requires an existing delivered evidence-mode draft")

    retained = dict(manifest["artifacts"])
    old_document = task_dir / retained["document"]
    old_report = task_dir / retained.get("review_report", "review-report.json")
    suffix = "-illustrations.md"
    edition_stem = old_document.stem.encode("utf-8")[:240 - len(suffix)].decode("utf-8", "ignore")
    updated_document = paths.safe_leaf(edition_stem + suffix, require_markdown=True)
    updated_report = "review-report-illustrations.json"
    imported, report = _import_illustration_links(task_dir, manifest, document, input_bytes, input_report)
    report["document"] = updated_document

    manifest["illustrations_reopened"] = {
        **input_identity, "reopened_at": state.utc_now(), "previous_stage": manifest["stage"],
        "previous_artifacts": retained,
        "previous_document_sha256": state.sha256_file(old_document)[0],
        "previous_review_sha256": state.sha256_file(old_report)[0],
        "previous_delivery": dict(manifest["delivery"]), "previous_validation": manifest.get("validation"),
    }
    manifest["artifacts"].update(document=updated_document, review_report=updated_report,
                                 visual_observations="visual-illustrations.json")
    manifest["vision"]["mode"] = state.ILLUSTRATIONS_MODE
    validated = review.check_task(task_dir, manifest, allow_draft=True, manuscript=imported, report=report)
    if not (validated["complete"] or validated["draft_ready"]):
        raise DeliveryError("illustrations edition failed validation: %s" % "; ".join(validated["blockers"]))

    # Write only new files before publishing their pointers. A replay after a
    # partial write accepts identical bytes and completes the remaining files.
    new_files = {
        task_dir / updated_document: imported,
        task_dir / updated_report: state.canonical_json(report),
        task_dir / manifest["artifacts"]["visual_observations"]: state.canonical_json({"schema_version": 1, "revisions": []}),
    }
    for file, data in new_files.items():
        _check_existing(file, data)
    for file, data in new_files.items():
        if not _check_existing(file, data):
            state.atomic_write_bytes(file, data, mode=0o644 if file.suffix == ".md" else 0o600)
    manifest["delivery"].update(status="pending", files={})
    manifest.pop("draft_delivered_once", None)
    manifest.pop("completed_once", None)
    manifest["validation"] = validated
    manifest["stage"] = "validated" if validated["complete"] else "draft_validated"
    state.save_manifest(task_dir, manifest)
    return _reopened_edition(task_dir, manifest)


def _reopened_edition(task_dir: Path, manifest: dict) -> dict:
    artifacts = manifest["artifacts"]
    return {"task_id": manifest["task_id"], "task_dir": str(task_dir), "stage": manifest["stage"],
            "document": str(task_dir / artifacts["document"]), "review_report": str(task_dir / artifacts["review_report"]),
            "next_action": "resume", "validation": manifest["validation"]}


def _import_illustration_links(task_dir: Path, manifest: dict, document: Path,
                               manuscript: bytes, report: dict) -> tuple[bytes, dict]:
    try:
        markdown = manuscript.decode("utf-8")
    except UnicodeError as exc:
        raise DeliveryError("the illustrations manuscript must be UTF-8 Markdown") from exc
    if not review.IMAGE_LINK.search(markdown):
        return manuscript, dict(report)
    sources = review.illustration_sources(task_dir, manifest)
    links: dict[str, str] = {}

    def replace(match):
        target = unquote(match.group("target").strip("<>"))
        if target not in links:
            # An already-canonical link can refer directly to the retained data.
            # A portable copy must match a saved source by hash, size and, where
            # the same pixels occur at multiple times, the original basename.
            local = review._safe_relative(document.parent, target)
            if local is not None and local.is_file():
                identity = state.sha256_file(local)
                candidates = [path for path, source in sources.items()
                              if (source["sha256"], source["size_bytes"]) == identity]
                named = [path for path in candidates if Path(path).name == local.name]
                if target in candidates:
                    candidates = [target]
                elif named:
                    candidates = named
            else:
                candidates = [target] if target in sources else []
            if len(candidates) != 1:
                raise DeliveryError("illustration link does not identify one retained original: " + target)
            links[target] = candidates[0]
        return _replace_link_target(match, links[target])

    imported = review.IMAGE_LINK.sub(replace, markdown)
    selected = report.get("illustrations")
    if isinstance(selected, list):
        report = {**report, "illustrations": [
            {**item, "path": links.get(item["path"], item["path"])}
            if isinstance(item, dict) and isinstance(item.get("path"), str) else item for item in selected
        ]}
    else:
        report = dict(report)
    return imported.encode("utf-8"), report


def _rebase(value, old: Path, new: Path):
    """Relocate whole absolute path values, never replace text inside prose or URLs."""
    if isinstance(value, dict):
        return {
            key: item if key in {"rename_pending", "origin", "request", "invocation_cwd", "project_root"}
            else _rebase(item, old, new)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_rebase(item, old, new) for item in value]
    if isinstance(value, str) and Path(value).is_absolute():
        try:
            relative = Path(value).relative_to(old)
        except ValueError:
            return value
        return str(new / relative)
    return value


def recover_rename(task_dir: Path) -> Path:
    """An intent saved before the first rename makes each subsequent write replayable."""
    task_dir, manifest, _ = state.load_task(task_dir)
    pending = manifest.get("delivery", {}).get("rename_pending")
    if not pending:
        return task_dir
    old, new = Path(pending["old_directory"]), Path(pending["new_directory"])
    if old.parent != new.parent or task_dir not in {old, new}:
        raise DeliveryError("rename recovery directory does not match the saved task")
    old_name = paths.safe_leaf(pending["old_document"], require_markdown=True)
    new_name = paths.safe_leaf(pending["new_document"], require_markdown=True)
    source, destination = task_dir / old_name, task_dir / new_name
    if old_name != new_name and source.exists():
        if destination.exists():
            raise DeliveryError("document rename target already exists: %s" % destination)
        source.rename(destination)
    if not destination.is_file():
        raise DeliveryError("document missing during rename recovery: %s" % destination)
    report_path = task_dir / manifest["artifacts"].get("review_report", "review-report.json")
    report = state.read_json(report_path)
    report["document"] = new_name
    state.atomic_write_json(report_path, report)
    manifest["artifacts"]["document"] = new_name
    state.save_manifest(task_dir, manifest)
    if old != new and task_dir == old:
        if new.exists():
            raise DeliveryError("task rename target already exists: %s" % new)
        print("Final task directory (also use this after an interrupted rename): %s" % new, file=sys.stderr)
        old.rename(new)
        task_dir = new
    if old != new:
        # Includes frame/contact-sheet paths, managed video and dependency receipts.
        # A replay also repairs JSON files written before an interrupted relocation.
        for entry in task_dir.rglob("*.json"):
            if entry in {task_dir / state.MANIFEST_NAME, task_dir / media.FRAME_INDEX_RELATIVE}:
                continue
            document = state.read_json(entry)
            relocated = _rebase(document, old, new)
            if relocated != document:
                state.atomic_write_json(entry, relocated)
        manifest = _rebase(manifest, old, new)
        # Dispatch inputs contain absolute evidence paths. Relocation changes their
        # serialized bytes, so repair the hashes as part of the same recovery.
        for dispatch in manifest.get("vision", {}).get("dispatches", []):
            dispatch["input_sha256"] = state.sha256_file(task_dir / dispatch["input"])[0]
            recovery = dispatch.get("recovery")
            if recovery and recovery.get("execution_context"):
                recovery["execution_context_sha256"] = state.sha256_file(task_dir / recovery["execution_context"])[0]
    manifest["task_dir_name"] = task_dir.name
    manifest["delivery"].pop("rename_pending")
    manifest["delivery"]["status"] = "named"
    state.save_manifest(task_dir, manifest)
    return task_dir


def _copy_plan(task_dir: Path, manifest: dict) -> dict[Path, bytes]:
    settings = manifest["delivery"]
    if settings["copy_directory"] is None:
        return {}
    directory = Path(settings["copy_directory"])
    name = manifest["artifacts"]["document"]
    primary = task_dir / name
    destination = directory / name
    if destination.resolve() == primary.resolve():
        return {}  # The requested destination already holds the primary document.
    if directory.is_relative_to(task_dir / ".state"):
        raise DeliveryError("copy directory cannot be inside private task state")
    asset_name = paths.safe_leaf(name[:-3] + ".assets")
    plan: dict[Path, bytes] = {}
    markdown = primary.read_text(encoding="utf-8")

    def replace(match):
        target = unquote(match.group("target").strip("<>"))
        source = review._safe_relative(task_dir, target)
        if source is None or not source.is_file():
            raise DeliveryError("copy media is missing or unsafe: %s" % target)
        try:
            relative = source.relative_to(task_dir / "assets")
        except ValueError as exc:
            raise DeliveryError("copy media must be inside assets: %s" % target) from exc
        if source.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif"}:
            raise DeliveryError("unsupported copy media: %s" % target)
        output = directory / asset_name / relative
        plan[output] = source.read_bytes()
        return _replace_link_target(match, (Path(asset_name) / relative).as_posix())

    markdown = review.IMAGE_LINK.sub(replace, markdown)
    plan[destination] = markdown.encode("utf-8")  # Publish Markdown after its media.
    if any(not path.resolve().is_relative_to(directory.resolve()) for path in plan):
        raise DeliveryError("a copy target resolves outside the selected copy directory")
    return plan


def _replace_link_target(match, relative: str) -> str:
    link = quote(relative, safe="/-._~")
    start, end = match.span("target")
    return match.group(0)[:start - match.start()] + link + match.group(0)[end - match.start():]


def _check_existing(path: Path, data: bytes) -> bool:
    if path.is_symlink():
        raise DeliveryError("copy target is a symbolic link: %s" % path)
    if path.exists():
        if not path.is_file() or path.read_bytes() != data:
            raise DeliveryError("copy target already exists with different content: %s; choose another --copy-dir" % path)
        return True
    return False


def _publish_file(path: Path, data: bytes) -> None:
    if _check_existing(path, data):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".video-to-markdown-%s.tmp" % uuid.uuid4().hex)
    try:
        with temporary.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            if os.name == "nt":
                os.rename(temporary, path)  # Windows rename refuses an existing target.
            else:
                os.link(temporary, path)  # Atomic no-replace publication on POSIX.
        except FileExistsError:
            _check_existing(path, data)
    finally:
        temporary.unlink(missing_ok=True)


def copy_is_current(task_dir: Path, manifest: dict) -> bool:
    if manifest.get("delivery", {}).get("status") != "complete":
        return False
    try:
        return all(path.is_file() and not path.is_symlink() and path.read_bytes() == data
                   for path, data in _copy_plan(task_dir, manifest).items())
    except (OSError, DeliveryError):
        return False


def finalize(task_dir: Path, *, title: str | None, keep_name: bool, copy_directory: str | None, draft: bool = False) -> dict:
    task_dir = recover_rename(task_dir)
    task_dir, manifest, _ = state.load_task(task_dir)
    result = review.validate_task(task_dir, manifest, allow_draft=draft)
    if not result["complete"] and not (draft and result.get("draft_ready")):
        raise DeliveryError("document validation failed: %s" % "; ".join(result["blockers"]))
    settings = manifest["delivery"]
    decision = "content-title" if title is not None else "keep-name" if keep_name else settings["name_decision"]
    chosen_title = paths.safe_leaf(title) if title is not None else None if keep_name else settings["title"]
    if decision is None:
        raise DeliveryError("inspect the video, then use --title for an opaque filename or --keep-name for a meaningful filename")
    if settings["name_decision"] and (decision, chosen_title) != (settings["name_decision"], settings["title"]):
        raise DeliveryError("this task already has a final naming decision; resume it without a new title")
    if copy_directory is not None:
        settings["copy_directory"] = str(Path(copy_directory).expanduser().resolve())
    validation = result
    document_name = manifest["artifacts"]["document"]
    if not manifest.get("illustrations_reopened"):
        task_name, document_name = paths.output_names(settings["timestamp"], settings["original_filename"], chosen_title)
        new_dir = task_dir.parent / task_name
        new_doc = task_dir / document_name
        if new_dir != task_dir and new_dir.exists():
            raise DeliveryError("task rename target already exists: %s" % new_dir)
        if document_name != manifest["artifacts"]["document"] and new_doc.exists():
            raise DeliveryError("document rename target already exists: %s" % new_doc)
        settings.update(name_decision=decision, title=chosen_title, status="naming")
        settings["rename_pending"] = {
            "old_directory": str(task_dir), "new_directory": str(new_dir),
            "old_document": manifest["artifacts"]["document"], "new_document": document_name,
        }
        state.save_manifest(task_dir, manifest)
        task_dir = recover_rename(task_dir)
        task_dir, manifest, _ = state.load_task(task_dir)
        validation = review.validate_task(task_dir, manifest, allow_draft=draft)
        if not validation["complete"] and not (draft and validation.get("draft_ready")):
            raise DeliveryError("renamed task failed validation: %s" % "; ".join(validation["blockers"]))
    manifest["delivery"]["status"] = "copying"
    state.save_manifest(task_dir, manifest)
    try:
        plan = _copy_plan(task_dir, manifest)
        for path, data in plan.items():
            _check_existing(path, data)  # Preflight every destination before writing any.
        for path, data in plan.items():
            _publish_file(path, data)
        receipt = {str(path): hashlib.sha256(data).hexdigest() for path, data in plan.items()}
        if not all(path.read_bytes() == data for path, data in plan.items()):
            raise DeliveryError("copy changed during verification")
    except (OSError, DeliveryError) as exc:
        manifest["delivery"]["status"] = "copy_failed"
        manifest["stage"] = "blocked_delivery"
        state.save_manifest(task_dir, manifest)
        raise DeliveryError("%s; resume finalize with --task-dir %s" % (exc, task_dir)) from exc
    settings = manifest["delivery"]
    settings.update(status="complete", files=receipt)
    manifest["stage"] = "draft_delivered" if draft and not validation["complete"] else "complete"
    if manifest["stage"] == "draft_delivered":
        manifest["draft_delivered_once"] = True
    state.save_manifest(task_dir, manifest)
    copied = str(Path(settings["copy_directory"]) / document_name) if settings["copy_directory"] else None
    result = {"task_dir": str(task_dir), "document": str(task_dir / document_name),
              "copy_document": copied, "stage": manifest["stage"], "validation": validation}
    if state.visual_mode(manifest) == state.ILLUSTRATIONS_MODE:
        result["review_report"] = str(task_dir / manifest["artifacts"]["review_report"])
        result["visual_mode"] = state.ILLUSTRATIONS_MODE
    return result
