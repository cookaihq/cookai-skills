from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import unquote

from PIL import Image

from . import media, observations, state


CLASSIFICATIONS = {
    "represented_in_body",
    "represented_by_screenshot",
    "represented_by_gif",
    "deliberately_skipped",
    "unresolved",
}
IMAGE_LINK = re.compile(r"!\[[^\]\n]*\]\((?P<target><[^>\n]+>|[^\s)]+)(?:\s+[\"'][^\n]*?[\"'])?\)")
OTHER_IMAGE = re.compile(r"!\[|<img\b", re.IGNORECASE)
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)


class ReviewError(ValueError):
    pass


def _read_required_json(path: Path, blockers: list[str]) -> dict:
    try:
        value = state.read_json(path)
    except state.StateError as exc:
        blockers.append(str(exc))
        return {}
    if not isinstance(value, dict):
        blockers.append("%s must contain a JSON object" % path.name)
        return {}
    return value


def _safe_relative(task_dir: Path, value: str) -> Path | None:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        return None
    resolved = (task_dir / path).resolve()
    try:
        resolved.relative_to(task_dir.resolve())
    except ValueError:
        return None
    return resolved


def _gfm_sections(markdown: str) -> dict[str, str]:
    sections = {}
    counts: dict[str, int] = {}
    headings = list(HEADING.finditer(markdown))
    for index, heading in enumerate(headings):
        text = re.sub(r"[`*_~\[\]()]", "", heading.group(1).strip().lower())
        text = re.sub(r"[^\w\-\s\u0080-\uffff]", "", text)
        slug = re.sub(r"\s+", "-", text).strip("-")
        if not slug:
            continue
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
        sections["#%s%s" % (slug, "-%d" % count if count else "")] = markdown[heading.end():end]
    return sections


def _verify_source(manifest: dict, blockers: list[str]) -> None:
    try:
        media.verify_source(manifest.get("source") or {})
    except media.MediaError as exc:
        blockers.append(str(exc))


def _verify_batch_artifacts(task_dir: Path, manifest: dict, blockers: list[str], gaps: list[str]) -> set[str]:
    frame_ids = set()
    duration = manifest.get("source", {}).get("duration_ms")
    for summary in manifest.get("batches") or []:
        if summary.get("status") not in {"observed"}:
            gaps.append(
                "%s is not fully observed (status=%s)"
                % (summary.get("batch_id"), summary.get("status"))
            )
        try:
            batch_state = state.read_json(task_dir / summary["state_path"])
        except (KeyError, state.StateError) as exc:
            blockers.append("cannot read %s batch state: %s" % (summary.get("batch_id"), exc))
            continue
        frame_groups = [batch_state.get("first_pass", {}).get("frames", [])]
        frame_groups.extend(
            item.get("frames", []) for item in batch_state.get("resampling_rounds") or []
        )
        frame_groups.extend(r.get("frames", []) for r in batch_state.get("clarity_searches", []))
        for group in frame_groups:
            for frame in group:
                if not isinstance(frame, dict):
                    blockers.append("batch frame record is not an object")
                    continue
                frame_id = frame.get("frame_id")
                pts_ms = frame.get("pts_ms")
                if isinstance(frame_id, str):
                    frame_ids.add(frame_id)
                if type(pts_ms) is not int or type(duration) is not int or not 0 <= pts_ms <= duration:
                    blockers.append("frame %s has an out-of-range PTS" % frame_id)
                path_value = frame.get("path")
                if not isinstance(path_value, str):
                    blockers.append("frame %s has no path" % frame_id)
                    continue
                path = Path(path_value).resolve()
                try:
                    path.relative_to((task_dir / "assets" / "frames").resolve())
                except ValueError:
                    blockers.append("frame %s is outside assets/frames" % frame_id)
                    continue
                if not path.is_file():
                    blockers.append("frame file is missing: %s" % path)
                    continue
                digest, _ = state.sha256_file(path)
                if digest != frame.get("sha256"):
                    blockers.append("frame hash changed: %s" % path.name)
    return frame_ids


def _verify_motion(task_dir: Path, manifest: dict, blockers: list[str]) -> None:
    duration = manifest.get("source", {}).get("duration_ms")
    for record in manifest.get("motion_assets") or []:
        start_ms = record.get("start_ms")
        end_ms = record.get("end_ms")
        if (
            type(start_ms) is not int
            or type(end_ms) is not int
            or type(duration) is not int
            or not (0 <= start_ms < end_ms <= duration)
        ):
            blockers.append("motion asset has an out-of-range interval")
        path = _safe_relative(task_dir, str(record.get("path") or ""))
        if path is None or not path.is_file():
            blockers.append("motion asset is missing or unsafe: %s" % record.get("path"))
            continue
        digest, _ = state.sha256_file(path)
        if digest != record.get("sha256"):
            blockers.append("motion asset hash changed: %s" % path.name)


def _verify_transcript_timing(
    transcript_doc: dict,
    duration_ms: object,
    blockers: list[str],
    *,
    require_timing: bool = False,
) -> None:
    segments = transcript_doc.get("segments")
    if not isinstance(segments, list):
        blockers.append("transcript.json segments must be an array")
        return
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            blockers.append("transcript segment %d is not an object" % index)
            continue
        segment_id = segment.get("segment_id") or "at index %d" % index
        start_ms = segment.get("start_ms")
        end_ms = segment.get("end_ms")
        if start_ms is None and end_ms is None and not require_timing:
            continue
        if (
            type(start_ms) is not int
            or type(end_ms) is not int
            or type(duration_ms) is not int
            or not (0 <= start_ms <= end_ms <= duration_ms)
        ):
            blockers.append(
                "transcript segment %s has invalid normalized times" % segment_id
            )


def illustration_sources(task_dir: Path, manifest: dict) -> dict[str, dict]:
    """Index retained original frames and clips by their task-relative path."""
    from .vision import all_frames

    records = {}
    frames_root = task_dir / "assets" / "frames"
    for summary in manifest.get("batches", []):
        try:
            batch = state.read_json(task_dir / summary["state_path"])
        except state.StateError:
            continue  # Absence matters only if a selected file needs this batch.
        for frame in all_frames(batch):
            path = Path(frame["path"]).resolve()
            if path.suffix.lower() == ".png" and path.is_relative_to(frames_root) and frame.get("pts_verified") and frame.get("crop") is None:
                timestamp = frame["pts_ms"]
                records[path.relative_to(task_dir).as_posix()] = {
                    "start_ms": timestamp, "end_ms": timestamp, "sha256": frame["sha256"], "size_bytes": frame["size_bytes"],
                    "frame_id": frame["frame_id"],
                }
    for clip in manifest.get("motion_assets", []):
        clip_path = _safe_relative(task_dir, clip["path"])
        if clip_path and clip_path.suffix.lower() == ".gif" and clip_path.is_relative_to(task_dir / "assets" / "motion"):
            records[clip_path.relative_to(task_dir).as_posix()] = {
                key: clip[key] for key in ("start_ms", "end_ms", "sha256", "size_bytes")
            }
    return records


def _verify_illustrations_coverage(task_dir: Path, manifest: dict, blockers: list[str]) -> set[str]:
    from .sampling import ILLUSTRATIONS_PROFILE
    from .vision import dispatch_input

    confirmed_frame_ids: set[str] = set()
    visual_state = manifest.get("vision", {})
    if not visual_state.get("route"):
        blockers.append("vision method has not been selected")
    duration = manifest.get("source", {}).get("duration_ms")
    batches = manifest.get("batches") or []
    if not batches:
        blockers.append("illustrations mode with enabled visuals requires prepared batches covering the full video")
        return confirmed_frame_ids
    expected_start = 0
    for summary in batches:
        batch_id = summary.get("batch_id")
        start_ms = summary.get("start_ms")
        end_ms = summary.get("end_ms")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms >= end_ms or start_ms != expected_start:
            blockers.append("illustrations batch timeline is incomplete or misaligned: %s" % batch_id)
        else:
            expected_start = end_ms
        if summary.get("status") != "observed":
            blockers.append(
                "illustrations batch has not completed visual screening: %s (status=%s)"
                % (batch_id, summary.get("status"))
            )
            continue
        try:
            batch_state = state.read_json(task_dir / summary["state_path"])
        except (KeyError, state.StateError) as exc:
            blockers.append("cannot read %s batch state: %s" % (batch_id, exc))
            continue
        mode_dispatches = [
            d for d in visual_state.get("dispatches", [])
            if d.get("batch_id") == batch_id and d.get("visual_mode") == state.ILLUSTRATIONS_MODE
        ]
        incomplete_dispatches = [d["dispatch_id"] for d in mode_dispatches if d.get("status") != "complete"]
        if incomplete_dispatches:
            blockers.append(
                "illustrations batch has incomplete vision dispatches: %s (%s)"
                % (batch_id, ", ".join(incomplete_dispatches))
            )
            continue
        if batch_state.get("sampling_profile") == ILLUSTRATIONS_PROFILE:
            expected_candidates = {
                c["frame_id"]
                for c in batch_state.get("first_pass", {}).get("candidates", [])
                if isinstance(c, dict) and isinstance(c.get("frame_id"), str)
            }
            screen_dispatches = [d for d in mode_dispatches if d.get("purpose") == "screen"]
            if not screen_dispatches:
                blockers.append("illustrations batch lacks a completed screening dispatch: %s" % batch_id)
                continue
            screened_candidates: set[str] = set()
            selected_candidates: set[str] = set()
            for dispatch in screen_dispatches:
                try:
                    _, payload = dispatch_input(task_dir, manifest, dispatch["dispatch_id"])
                    result_path = task_dir / dispatch["result"]
                    if state.sha256_file(result_path)[0] != dispatch.get("result_sha256"):
                        raise ReviewError("screening result hash changed")
                    result_doc = state.read_json(result_path)
                    if not isinstance(result_doc.get("screening_summary"), str) or not result_doc["screening_summary"].strip():
                        raise ReviewError("screening result lacks screening_summary")
                    screened_candidates.update(payload.get("candidate_frame_ids", []))
                    selected_candidates.update(result_doc.get("selected_frame_ids", []))
                except (ValueError, OSError, KeyError) as exc:
                    blockers.append("illustrations screening integrity failed for %s: %s" % (batch_id, exc))
            if expected_candidates - screened_candidates:
                blockers.append("illustrations batch has unscreened candidates: %s" % batch_id)
            if selected_candidates:
                confirm_dispatches = [d for d in mode_dispatches if d.get("purpose") == "confirm"]
                confirmed_in_batch: set[str] = set()
                for dispatch in confirm_dispatches:
                    try:
                        _, payload = dispatch_input(task_dir, manifest, dispatch["dispatch_id"])
                        result_path = task_dir / dispatch["result"]
                        if state.sha256_file(result_path)[0] != dispatch.get("result_sha256"):
                            raise ReviewError("confirmation result hash changed")
                        for frame in payload.get("frames", []):
                            confirmed_in_batch.add(frame["frame_id"])
                            confirmed_frame_ids.add(frame["frame_id"])
                            if frame.get("screened_frame_id"):
                                confirmed_in_batch.add(frame["screened_frame_id"])
                    except (ValueError, OSError, KeyError) as exc:
                        blockers.append("illustrations confirmation integrity failed for %s: %s" % (batch_id, exc))
                if selected_candidates - confirmed_in_batch:
                    blockers.append(
                        "illustrations batch has shortlisted frames without completed original confirmation: %s"
                        % batch_id
                    )
        else:
            expected_frames = {
                f["frame_id"]
                for f in batch_state.get("first_pass", {}).get("frames", [])
                if isinstance(f, dict) and isinstance(f.get("frame_id"), str)
            }
            observe_dispatches = [d for d in mode_dispatches if d.get("purpose") == "observe"]
            if not observe_dispatches:
                blockers.append("illustrations batch lacks completed vision dispatches: %s" % batch_id)
                continue
            seen_frames: set[str] = set()
            for dispatch in observe_dispatches:
                try:
                    _, payload = dispatch_input(task_dir, manifest, dispatch["dispatch_id"])
                    result_path = task_dir / dispatch["result"]
                    if state.sha256_file(result_path)[0] != dispatch.get("result_sha256"):
                        raise ReviewError("illustration result hash changed")
                    for frame in payload.get("frames", []):
                        seen_frames.add(frame["frame_id"])
                        confirmed_frame_ids.add(frame["frame_id"])
                except (ValueError, OSError, KeyError) as exc:
                    blockers.append("illustrations dispatch integrity failed for %s: %s" % (batch_id, exc))
            if expected_frames - seen_frames:
                blockers.append("illustrations batch has frames without completed vision dispatches: %s" % batch_id)
    if type(duration) is int and expected_start != duration:
        blockers.append(
            "illustrations batches end at %s ms but source duration is %s ms"
            % (expected_start, duration)
        )
    return confirmed_frame_ids


def _verify_illustrations(task_dir: Path, manifest: dict, report: dict, sections: dict[str, str],
                          spoken_anchors: set[str], markdown_media: set[str], blockers: list[str],
                          *, confirmed_frame_ids: set[str] | None = None) -> list[dict]:
    selected = report.get("illustrations")
    if not isinstance(selected, list):
        blockers.append("illustrations must be an array (use [] for a text-only document)")
        return []
    if not manifest["vision"]["enabled"] and (selected or markdown_media):
        blockers.append("explicitly skipped visuals cannot include illustrations")
        return []
    section_links = {
        anchor: [unquote(match.group("target").strip("<>")) for match in IMAGE_LINK.finditer(sections[anchor])]
        for anchor in spoken_anchors
    }
    sources = illustration_sources(task_dir, manifest) if selected else {}
    confirmed = []
    declared: set[tuple[str, str]] = set()
    duration = manifest.get("source", {}).get("duration_ms")
    for item in selected:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key].strip()
                                                for key in ("path", "document_anchor", "purpose")):
            blockers.append("each illustration needs path, document_anchor and purpose")
            continue
        path, anchor = item["path"], item["document_anchor"]
        placement = (anchor, path)
        if placement in declared or section_links.get(anchor, []).count(path) != 1:
            blockers.append("illustration must appear once in its narrated section: %s at %s" % (path, anchor))
            continue
        declared.add(placement)
        original = sources.get(path)
        file = _safe_relative(task_dir, path)
        if original is None or file is None or not file.is_file():
            blockers.append("illustration has no retained original frame or clip: " + path)
            continue
        start, end = original["start_ms"], original["end_ms"]
        gif = file.suffix.lower() == ".gif"
        unconfirmed = not gif and confirmed_frame_ids is not None and original.get("frame_id") not in confirmed_frame_ids
        if unconfirmed:
            blockers.append("illustration original has not been confirmed through the selected vision route: " + path)
        if (type(start) is not int or type(end) is not int or type(duration) is not int
                or not 0 <= start <= end <= duration or (gif and start == end)):
            blockers.append("illustration has invalid source timing: " + path)
            continue
        try:
            if state.sha256_file(file) != (original["sha256"], original["size_bytes"]):
                raise ReviewError("original file hash or size changed")
            with Image.open(file) as image:
                if image.format != ("GIF" if gif else "PNG"):
                    raise ReviewError("file format differs from its extension")
                for frame_index in range(getattr(image, "n_frames", 1)):
                    image.seek(frame_index)
                    image.load()
        except (OSError, ValueError, EOFError, Image.DecompressionBombError) as exc:
            blockers.append("illustration integrity failed for %s: %s" % (path, exc))
            continue
        if unconfirmed:
            continue
        confirmed.append({
            "path": path,
            "document_anchor": anchor,
            "purpose": item["purpose"],
            **{key: original[key] for key in ("start_ms", "end_ms", "sha256", "size_bytes")},
        })
    embedded = {(anchor, path) for anchor, links in section_links.items() for path in links}
    if embedded != declared or markdown_media != {path for _, path in declared}:
        blockers.append("every embedded illustration must be declared in its narrated section")
    return confirmed


def check_task(task_dir: Path, manifest: dict, *, allow_draft: bool = False,
               manuscript: bytes | None = None, report: dict | None = None) -> dict:
    blockers: list[str] = []
    gaps: list[str] = []
    undispatched_batches: set[str] = set()
    _verify_source(manifest, blockers)
    enabled = manifest.get("vision", {}).get("enabled", True)
    illustrating = state.visual_mode(manifest) == state.ILLUSTRATIONS_MODE
    if not illustrating:
        _verify_batch_artifacts(task_dir, manifest, blockers, gaps)
        _verify_motion(task_dir, manifest, blockers)
        if enabled and not manifest.get("adaptive_review_performed"):
            blockers.append("adaptive second-pass review has not been recorded")
    visual_state = manifest.get("vision", {})
    if enabled and not illustrating and not visual_state.get("route"):
        blockers.append("vision method has not been selected")
    if not illustrating and not enabled and (not visual_state.get("reason") or manifest.get("batches") or manifest.get("motion_assets")):
        blockers.append("skipped visuals must have an explicit reason and no visual work or media")

    document_name = manifest.get("artifacts", {}).get("document")
    document_path = _safe_relative(task_dir, str(document_name or ""))
    markdown = ""
    document_bytes = manuscript
    if document_path is None or (manuscript is None and not document_path.is_file()):
        blockers.append("document Markdown is missing or unsafe")
    else:
        try:
            if document_bytes is None:
                document_bytes = document_path.read_bytes()
            markdown = document_bytes.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            blockers.append("cannot read document Markdown: %s" % exc)
    sections = _gfm_sections(markdown)
    anchor_order = {anchor: index for index, anchor in enumerate(sections)}
    markdown_media = set()
    for match in IMAGE_LINK.finditer(markdown):
        value = unquote(match.group("target").strip("<>"))
        path = _safe_relative(task_dir, value)
        if path is None or not path.is_file():
            blockers.append("Markdown media is missing or unsafe: %s" % value)
        else:
            markdown_media.add(value)

    transcript_doc = _read_required_json(task_dir / "transcript.json", blockers)
    visual_doc = {} if illustrating else _read_required_json(task_dir / "visual-observations.json", blockers)
    report_name = manifest.get("artifacts", {}).get("review_report", "review-report.json")
    review_doc = _read_required_json(task_dir / report_name, blockers) if report is None else report
    _verify_transcript_timing(
        transcript_doc,
        manifest.get("source", {}).get("duration_ms"),
        blockers,
        require_timing=illustrating,
    )
    spoken = {
        item["segment_id"]: item
        for item in transcript_doc.get("segments") or []
        if isinstance(item, dict) and isinstance(item.get("segment_id"), str)
    }
    transcript_ids = set(spoken)
    latest_visual = observations.latest_observations(visual_doc)
    if illustrating:
        if OTHER_IMAGE.search(IMAGE_LINK.sub("", markdown)):
            blockers.append("illustrations require inline Markdown image links with local files")
        if not spoken or any(not isinstance(segment.get("text"), str) or not segment["text"].strip() for segment in spoken.values()):
            blockers.append("illustrations mode requires a saved spoken transcript")
        if review_doc.get("visual_mode") != state.ILLUSTRATIONS_MODE:
            blockers.append("illustrations review report requires visual_mode=illustrations")
    elif not enabled:
        if latest_visual or markdown_media or visual_doc.get("status") != "skipped":
            blockers.append("visuals were explicitly skipped; visual evidence or media must not be fabricated")
        if not transcript_ids:
            blockers.append("skipped visuals require actual subtitle/audio evidence")
    elif not transcript_ids and (transcript_doc.get("source", {}).get("kind") != "no_audio" or manifest.get("asr", {}).get("state") != "skipped_no_audio"):
        blockers.append("empty transcript must have a verified no-audio source state")
    confirmed_illustration_frames: set[str] | None = None
    if illustrating and enabled and not manifest.get("illustrations_reopened"):
        confirmed_illustration_frames = _verify_illustrations_coverage(task_dir, manifest, blockers)
    if enabled and not illustrating:
        from .vision import all_frames, dispatch_input
        for summary in manifest.get("batches", []):
            batch = state.read_json(task_dir / summary["state_path"])
            expected_frames = {f["frame_id"] for f in batch.get("first_pass", {}).get("frames", [])}
            expected_frames.update(f["frame_id"] for r in batch.get("resampling_rounds", []) for f in r.get("frames", []))
            seen_frames: set[str] = set()
            for dispatch in visual_state.get("dispatches", []):
                if dispatch["batch_id"] != summary["batch_id"] or dispatch["purpose"] != "observe" or dispatch["status"] != "complete":
                    continue
                try:
                    _, payload = dispatch_input(task_dir, manifest, dispatch["dispatch_id"])
                    seen_frames.update(f["frame_id"] for f in payload["frames"])
                except (ValueError, OSError) as exc:
                    blockers.append("vision dispatch integrity check failed: " + str(exc))
            if expected_frames - seen_frames:
                undispatched_batches.add(summary["batch_id"])
                gaps.append("batch has original/supplement frames without completed vision dispatches: " + summary["batch_id"])
        for relative in markdown_media:
            if relative.lower().endswith(".gif"):
                continue
            path = _safe_relative(task_dir, relative)
            frames = [f for b in manifest.get("batches", []) for f in all_frames(state.read_json(task_dir / b["state_path"]))]
            frame = next((f for f in frames if Path(f["path"]).resolve() == path), None)
            if path and path.suffix.lower() != ".png":
                blockers.append("final screenshot must be an original-resolution PNG: " + relative)
            if frame is None or frame.get("crop") or not frame.get("pts_verified"):
                blockers.append("final screenshot lacks verified original-frame PTS: " + relative)
            check = next((r for r in visual_state.get("screenshot_reviews", []) if r["path"] == relative and path and r["sha256"] == state.sha256_file(path)[0]), None)
            if check is None:
                blockers.append("final screenshot has not been reviewed with the selected vision route: " + relative)
            else:
                dispatch = next((d for d in visual_state.get("dispatches", []) if d["dispatch_id"] == check["dispatch_id"]), None)
                if dispatch is None or dispatch["purpose"] != "screenshots" or dispatch["status"] != "complete":
                    blockers.append("screenshot review lacks a completed screenshot dispatch: " + relative)
                else:
                    try:
                        _, payload = dispatch_input(task_dir, manifest, dispatch["dispatch_id"])
                        result_path = task_dir / dispatch["result"]
                        if state.sha256_file(result_path)[0] != dispatch["result_sha256"]:
                            raise ReviewError("screenshot result changed")
                        checked = state.read_json(result_path)["checks"]
                        if not any(c["frame_id"] == check["frame_id"] and all(c[k] == check[k] for k in ("readable", "same_content", "reason")) for c in checked):
                            raise ReviewError("screenshot receipt disagrees with the model result")
                    except (ValueError, OSError, KeyError) as exc:
                        blockers.append("screenshot review integrity failed: " + type(exc).__name__)
                if not check["readable"] or not check["same_content"]:
                    gaps.append("final screenshot is not readable or does not preserve content: " + relative)
    observation_ids = {
        item["observation_id"]
        for item in latest_visual
        if isinstance(item.get("observation_id"), str)
    }
    for item in latest_visual:
        if item.get("confidence") == "uncertain" or item.get("needs_resample") is True:
            gaps.append("visual observation remains unresolved: %s" % item.get("observation_id"))

    if review_doc.get("schema_version") != 1:
        blockers.append("review-report.json must use schema_version 1")
    if review_doc.get("document") != document_name:
        blockers.append("review report document does not match manifest")
    intervals = review_doc.get("intervals")
    if not isinstance(intervals, list) or not intervals:
        blockers.append("review report must contain coverage intervals")
        intervals = []
    expected_start = 0
    consumed_transcript = set()
    consumed_observations = set()
    spoken_anchors: set[str] = set()
    last_anchor = -1
    duration = manifest.get("source", {}).get("duration_ms")
    for index, interval in enumerate(intervals):
        if not isinstance(interval, dict):
            blockers.append("review interval %d is not an object" % index)
            continue
        start_ms = interval.get("start_ms")
        end_ms = interval.get("end_ms")
        classification = interval.get("classification")
        if type(start_ms) is not int or type(end_ms) is not int or start_ms >= end_ms:
            blockers.append("review interval %d has invalid times" % index)
            continue
        if start_ms != expected_start:
            blockers.append(
                "review timeline gap or overlap before interval %d: expected %s, got %s"
                % (index, expected_start, start_ms)
            )
        expected_start = end_ms
        if type(duration) is int and end_ms > duration:
            blockers.append("review interval %d exceeds video duration" % index)
        if not isinstance(classification, str) or classification not in CLASSIFICATIONS:
            blockers.append("review interval %d has an unknown classification" % index)
            continue
        cited_observations = interval.get("observation_ids") or []
        cited_transcript = interval.get("transcript_segment_ids") or []
        if (not isinstance(cited_observations, list) or not isinstance(cited_transcript, list)
                or any(not isinstance(value, str) for value in [*cited_observations, *cited_transcript])):
            blockers.append("review interval %d evidence IDs must be arrays of strings" % index)
            continue
        unknown_observations = set(cited_observations) - observation_ids
        unknown_transcript = set(cited_transcript) - transcript_ids
        if unknown_observations:
            blockers.append("review interval %d cites unknown observations" % index)
        if unknown_transcript:
            blockers.append("review interval %d cites unknown transcript segments" % index)
        consumed_observations.update(cited_observations)
        consumed_transcript.update(cited_transcript)
        reason = interval.get("reason")
        anchor = interval.get("document_anchor")
        interval_media = interval.get("media") or []
        if illustrating:
            if (classification not in {"represented_in_body", "deliberately_skipped", "unresolved"}
                    or cited_observations or interval_media or interval.get("issue_ids")):
                blockers.append("illustrations review interval %d must describe spoken coverage only" % index)
                continue
            if classification == "deliberately_skipped" and cited_transcript:
                blockers.append("spoken segments cannot be marked as a skipped interval")
            for segment_id in cited_transcript:
                segment = spoken.get(segment_id, {})
                first_ms, last_ms = segment.get("start_ms"), segment.get("end_ms")
                if type(first_ms) is int and type(last_ms) is int and (first_ms >= end_ms or last_ms < start_ms):
                    blockers.append("transcript segment %s is outside its review interval" % segment_id)
            if classification == "represented_in_body" and isinstance(anchor, str) and anchor in sections:
                body = IMAGE_LINK.sub("", sections[anchor])
                if not re.search(r"[^\W\d_]", re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)):
                    blockers.append("narrated section has no prose: " + anchor)
                if anchor_order[anchor] < last_anchor:
                    blockers.append("narrated sections must follow the source timeline")
                last_anchor = anchor_order[anchor]
                spoken_anchors.add(anchor)
        if classification == "unresolved":
            gaps.append("timed unresolved interval: %s..%s" % (start_ms, end_ms))
            if not isinstance(reason, str) or not reason.strip() or reason not in markdown or media.format_timecode(start_ms) not in markdown:
                blockers.append("unresolved interval requires its exact timestamp and reason in the draft Markdown")
        if classification in {"deliberately_skipped", "unresolved"}:
            if not isinstance(reason, str) or not reason.strip():
                blockers.append("skipped interval %d requires a concrete reason" % index)
        else:
            if not isinstance(anchor, str) or anchor not in sections:
                blockers.append("represented interval %d cites a missing document anchor" % index)
            if not cited_observations and not cited_transcript:
                blockers.append("represented interval %d cites no source evidence" % index)
        if classification in {"represented_by_screenshot", "represented_by_gif"}:
            if not isinstance(interval_media, list) or not interval_media:
                blockers.append("media interval %d cites no media" % index)
            for value in interval_media:
                if not isinstance(value, str):
                    blockers.append("media interval %d contains a non-string path" % index)
                    continue
                path = _safe_relative(task_dir, value)
                if path is None or not path.is_file():
                    blockers.append("review media is missing or unsafe: %s" % value)
                    continue
                if value not in markdown_media:
                    blockers.append("review media is not embedded in Markdown: %s" % value)
                suffix = path.suffix.lower()
                if classification == "represented_by_gif" and suffix != ".gif":
                    blockers.append("GIF interval cites non-GIF media: %s" % value)
                if classification == "represented_by_screenshot" and suffix not in {
                    ".png",
                    ".jpg",
                    ".jpeg",
                }:
                    blockers.append("screenshot interval cites non-image media: %s" % value)
    if type(duration) is int and expected_start != duration:
        blockers.append(
            "review timeline ends at %s ms but source duration is %s ms"
            % (expected_start, duration)
        )
    missing_transcript = transcript_ids - consumed_transcript
    missing_observations = observation_ids - consumed_observations
    if missing_transcript:
        blockers.append(
            "unexplained transcript segments: %s" % ", ".join(sorted(missing_transcript))
        )
    if missing_observations:
        blockers.append(
            "unexplained visual observations: %s" % ", ".join(sorted(missing_observations))
        )

    selected_media = (
        _verify_illustrations(
            task_dir,
            manifest,
            review_doc,
            sections,
            spoken_anchors,
            markdown_media,
            blockers,
            confirmed_frame_ids=confirmed_illustration_frames,
        )
        if illustrating
        else []
    )
    draft_ready = False
    if allow_draft and gaps:
        if "待复核草稿" not in markdown and "DRAFT" not in markdown:
            blockers.append("draft Markdown needs a visible 待复核草稿 or DRAFT label")
        unresolved_intervals = [i for i in intervals if isinstance(i, dict) and i.get("classification") == "unresolved"]
        if not unresolved_intervals:
            blockers.append("draft requires timed unresolved coverage intervals")
        for obs in latest_visual:
            if obs.get("confidence") == "uncertain" or obs.get("needs_resample"):
                if not any(obs["observation_id"] in i.get("observation_ids", []) and i["start_ms"] <= obs["start_ms"] and i["end_ms"] >= obs["end_ms"] for i in unresolved_intervals):
                    blockers.append("unresolved observation must be represented as a timed gap: " + obs["observation_id"])
        limit = visual_state.get("call_limit")
        call_budget_exhausted = limit is not None and visual_state.get("model_calls", 0) >= limit
        for interval in unresolved_intervals if not illustrating else []:
            if type(interval.get("start_ms")) is not int or type(interval.get("end_ms")) is not int:
                continue
            issues = [visual_state.get("issues", {}).get(key, {}) for key in interval.get("issue_ids", [])]
            covered_to = interval["start_ms"]
            for issue in sorted((i for i in issues if i.get("rounds", 0) >= i.get("max_rounds", 2)), key=lambda i: i.get("start_ms", -1)):
                if issue.get("start_ms", -1) <= covered_to:
                    covered_to = max(covered_to, issue.get("end_ms", -1))
            bounded = call_budget_exhausted or covered_to >= interval["end_ms"]
            if not bounded:
                blockers.append("each draft gap needs its own saved exhausted issue or model-call budget")
        for batch in manifest.get("batches", []) if not illustrating else []:
            unobserved = batch["batch_id"] in undispatched_batches or not any(o.get("batch_id") == batch["batch_id"] for o in latest_visual)
            if unobserved and not any(i["start_ms"] <= batch["start_ms"] and i["end_ms"] >= batch["end_ms"] for i in unresolved_intervals):
                blockers.append("unobserved batch must be covered by a timed unresolved interval: " + batch["batch_id"])
        draft_ready = not blockers

    result = {
        "complete": not blockers and not gaps,
        "draft_ready": draft_ready,
        "gaps": gaps,
        "checked_at": state.utc_now(),
        "blockers": blockers + ([] if draft_ready else gaps),
        "document_sha256": hashlib.sha256(document_bytes if illustrating and document_bytes is not None else
                                         markdown.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()
        if markdown else None,
    }
    if illustrating:
        result.update(visual_mode=state.ILLUSTRATIONS_MODE, illustrations=selected_media)
        if transcript_doc:
            result["transcript_sha256"] = state.sha256_file(task_dir / "transcript.json")[0]
    return result


def validate_task(task_dir: Path, manifest: dict, *, allow_draft: bool = False) -> dict:
    result = check_task(task_dir, manifest, allow_draft=allow_draft)
    manifest["validation"] = result
    if result["complete"] or manifest.get("stage") == "complete":
        manifest["completed_once"] = True
    manifest["stage"] = "validated" if result["complete"] else "draft_validated" if result["draft_ready"] else "blocked_validation"
    state.save_manifest(task_dir, manifest)
    return result
