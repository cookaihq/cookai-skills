import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import pytest
from PIL import Image

from test_offline_e2e import WORKFLOW, make_video
from test_review import fixture_task
from test_vision import result_for
from video_to_markdown import paths, sampling, state, vision


def run(project, operation, *args, task=None, code=0):
    task_args = [] if task is None else ["--task-dir", str(task)]
    process = subprocess.run(
        [sys.executable, "-B", str(WORKFLOW), operation, *task_args, *args],
        cwd=project, encoding="utf-8", capture_output=True, timeout=180,
    )
    assert process.returncode == code, (process.stdout, process.stderr)
    return json.loads(process.stdout) if process.stdout.strip() else process.stderr


def save_report(path, document, *, duration=1000, frame=None):
    report = {
        "schema_version": 1,
        "visual_mode": "illustrations",
        "document": document,
        "intervals": [{
            "start_ms": 0, "end_ms": duration, "classification": "represented_in_body",
            "document_anchor": "#pulse-spectrum", "transcript_segment_ids": ["segment-000001"],
        }],
        "illustrations": [] if frame is None else [
            {"path": frame, "document_anchor": "#pulse-spectrum", "purpose": "Shows the explained spectrum change"}
        ],
    }
    state.atomic_write_json(path, report)
    return report


@pytest.mark.parametrize("skip_all", [False, True])
def test_webinar_start_dispatch_and_text_only_delivery(tmp_path, skip_all):
    video = make_video(tmp_path)
    subtitle = tmp_path / "speaker.srt"
    subtitle.write_text("1\n00:00:00,100 --> 00:00:03,000\nThe width changes from 100 ns to 1 µs.\n", encoding="utf-8")
    capabilities = tmp_path / "capabilities.json"
    state.atomic_write_json(capabilities, {
        "schema_version": 1, "host": "codex", "source": "synthetic current session",
        "native_agent": True, "models": [{"id": "fixture-vision", "vision": True, "available": True}],
    })
    selected_route = ("--skip-visuals", "Use just the spoken explanation") if skip_all else (
        "--vision-method", "host-agent", "--vision-model", "fixture-vision", "--capabilities", str(capabilities)
    )
    started = run(tmp_path, "start", "--video", str(video), "--subtitle", str(subtitle),
                  "--no-global-config", "--visual-mode", "illustrations", "--output-parent", str(tmp_path / "tasks"),
                  "--copy-dir", str(tmp_path / "portable"), *selected_route)
    task = Path(started["task_dir"])
    manifest = state.read_json(task / state.MANIFEST_NAME)
    assert started["visual_mode"] == manifest["vision"]["mode"] == "illustrations"
    assert manifest["asr"]["state"] == "skipped_supplied_transcript"
    if not skip_all:
        batch = run(tmp_path, "batch", task=task)
        for record in batch["dispatches"]:
            target = ("--dispatch-id", record["dispatch_id"])
            prepared = run(tmp_path, "vision-run", *target, task=task)
            dispatch = prepared["input"]
            assert prepared["next_action"] == "host_execute_vision"
            assert dispatch["visual_mode"] == "illustrations"
            assert "intermediate states" in dispatch["instruction"]
            assert "omit the illustration" in dispatch["instruction"]
            assert "100 ns to 1 µs" in dispatch["transcript_segments"][0]["text"]
            assert dispatch["prior_observations"] == []
            run(tmp_path, "vision-begin", *target, task=task)
            # An imperfect viewer reports a blurred incidental intermediate
            # value. The completed receipt must not open an editorial issue.
            returned = result_for(dispatch, uncertain=True)
            returned["observations"][0]["description"] = "The intermediate meter value is blurred"
            result_path = tmp_path / "viewer.json"
            state.atomic_write_json(result_path, returned)
            assert run(tmp_path, "vision-record", *target, "--input", str(result_path),
                       "--actual-model", "fixture-vision", task=task)["status"] == "complete"
        assert state.read_json(task / "visual-observations.json")["revisions"] == []
        assert run(tmp_path, "batch", task=task)["next_action"] == "write_document"
        assert run(tmp_path, "resume", task=task)["next_action"] == "write_document"
        blocked = run(tmp_path, "resample", "--batch-id", batch["batch"]["batch_id"],
                      "--start", "0", "--end", "1", "--issue-id", "incidental-value", "--reason", "Blur",
                      task=task, code=1)
        assert "omit it" in blocked
        assert state.read_json(task / state.MANIFEST_NAME)["vision"]["issues"] == {}
        assert run(tmp_path, "adaptive-review", "--reason", "No suitable illustration", task=task)["next_action"] == "write_document"
        assert run(tmp_path, "screenshot-review", "--accept", task=task)["dispatches"] == []
    document = Path(started["document"])
    document.write_text("## Pulse spectrum\n\nThe speaker moves from 100 ns to 1 µs.\n", encoding="utf-8")
    save_report(task / "review-report.json", document.name, duration=manifest["source"]["duration_ms"])
    finalized = run(tmp_path, "finalize", "--keep-name", task=task)
    assert finalized["stage"] == "complete"
    assert finalized["validation"]["illustrations"] == []
    assert Path(finalized["copy_document"]).is_file()
    assert run(tmp_path, "resume", task=task)["stage"] == "complete"


def retained_draft(tmp_path):
    task, manifest = fixture_task(tmp_path)
    timestamp, name = paths.output_names("20261128030004", "talk.mp4")
    task = task.rename(task.with_name(timestamp))
    transcript = state.read_json(task / "transcript.json")
    transcript["segments"][0].update(start_ms=10, end_ms=990, text="The width increases and the spectrum narrows.")
    state.atomic_write_json(task / "transcript.json", transcript)
    visual = state.read_json(task / "visual-observations.json")
    visual["revisions"][0]["observations"][0].update(confidence="uncertain", needs_resample=True)
    state.atomic_write_json(task / "visual-observations.json", visual)
    summary = manifest["batches"][0]
    batch = state.read_json(task / summary["state_path"])
    chosen = task / "assets" / "frames" / "frame-000000000000.png"
    Image.new("RGB", (36, 20), "blue").save(chosen)
    digest, size = state.sha256_file(chosen)
    batch["first_pass"]["frames"][0].update(path=str(chosen), sha256=digest, size_bytes=size)
    state.atomic_write_json(task / summary["state_path"], batch)
    clip = task / "assets" / "motion" / "motion-000000000100-000000000300.gif"
    Image.new("RGB", (36, 20), "red").save(
        clip, save_all=True, append_images=[Image.new("RGB", (36, 20), "white")], duration=100, loop=0,
    )
    digest, size = state.sha256_file(clip)
    manifest["motion_assets"] = [{"path": str(clip.relative_to(task)), "sha256": digest, "size_bytes": size,
                                  "start_ms": 100, "end_ms": 300, "purpose": "motion in the lecture"}]
    (task / "document.md").rename(task / name)
    manifest["artifacts"]["document"] = name
    manifest["source"]["physical_path"] = str(task / "source" / "video.mp4")
    manifest["settings"]["invocation_cwd"] = str(tmp_path)
    manifest["task_dir_name"] = task.name
    manifest["skill_version"] = "4.5.0"
    manifest["asr"].update(state="transcribed", task_id="original-asr")
    manifest["vision"].update(enabled=True, route={"method": "main-agent"})
    old_copy = tmp_path / "old-copy"
    old_copy.mkdir()
    (old_copy / name).write_text("Retained portable draft", encoding="utf-8")
    manifest["delivery"] = {"status": "complete", "copy_directory": str(old_copy), "files": {"old": "receipt"},
                            "timestamp": "20261128030004", "original_filename": "talk.mp4",
                            "name_decision": "keep-name", "title": None}
    manifest.update(stage="draft_delivered", draft_delivered_once=True)
    for dispatch in vision.prepare_dispatch(task, manifest, summary["batch_id"]):
        dispatch["status"] = "running"
    state.save_manifest(task, manifest)
    return task, manifest, chosen, clip, old_copy / name


def test_reopen_existing_draft_with_reviewed_portable_media(tmp_path):
    task, before, frame, clip, old_copy = retained_draft(tmp_path)
    retained = [task / before["artifacts"][key] for key in ("document", "review_report", "transcript", "visual_observations")]
    retained.extend([old_copy, task / ".state" / "private.json"])
    hashes = {path: state.sha256_file(path) for path in retained}
    samples = tmp_path / "Reviewed edition"
    samples.mkdir()
    images = samples / "Webinar.assets"
    images.mkdir()
    for media in (frame, clip):
        (images / media.name).write_bytes(media.read_bytes())
    frame_link = (images / frame.name).relative_to(samples).as_posix()
    clip_link = (images / clip.name).relative_to(samples).as_posix()
    document = samples / "lecture.md"
    document.write_text(
        "## Pulse spectrum\n\nThe speaker increases the width to 1 µs.\n\n"
        f"![Spectrum]({quote(frame_link)})\n\n![Change]({quote(clip_link)})\n",
        encoding="utf-8",
    )
    report_path = samples / "report.json"
    report = save_report(report_path, document.name, frame=frame_link)
    report["illustrations"].append({"path": clip_link, "document_anchor": "#pulse-spectrum", "purpose": "Shows motion"})
    state.atomic_write_json(report_path, report)
    args = ("--document", str(document), "--review-report", str(report_path), "--reason", "Use the approved narrated edition")
    (images / frame.name).write_bytes(b"wrong bytes")
    assert "one retained original" in run(tmp_path, "illustrations-reopen", *args, task=task, code=1)
    assert state.read_json(task / state.MANIFEST_NAME) == before
    (images / frame.name).write_bytes(frame.read_bytes())
    reopened = run(tmp_path, "illustrations-reopen", *args, task=task)
    assert reopened == run(tmp_path, "illustrations-reopen", *args, task=task)
    assert reopened["task_id"] == before["task_id"]
    assert reopened["stage"] == "validated"
    accepted = reopened["validation"]["illustrations"]
    assert accepted[0]["path"] == frame.relative_to(task).as_posix()
    assert accepted[1]["path"] == clip.relative_to(task).as_posix()
    assert (accepted[1]["start_ms"], accepted[1]["end_ms"]) == (100, 300)
    assert run(tmp_path, "resume", task=task)["next_action"] == "finalize"
    finalized = run(tmp_path, "finalize", task=task)
    assert finalized["stage"] == "complete"
    assert Path(finalized["copy_document"]).is_file()
    assert Path(finalized["copy_document"]) != old_copy
    assert run(tmp_path, "resume", task=task)["stage"] == "complete"
    after = state.read_json(task / state.MANIFEST_NAME)
    assert after["skill_version"] == before["skill_version"] == "4.5.0"
    assert after["vision"]["dispatches"] == before["vision"]["dispatches"]
    assert after["illustrations_reopened"]["previous_delivery"] == before["delivery"]
    assert after["asr"] == before["asr"]
    assert {path: state.sha256_file(path) for path in retained} == hashes


def test_actual_spoken_gaps_and_selected_media_defects_block_complete(tmp_path):
    task, manifest, frame, unselected, _ = retained_draft(tmp_path)
    manifest["vision"]["mode"] = "illustrations"
    state.save_manifest(task, manifest)
    document = task / manifest["artifacts"]["document"]
    link = frame.relative_to(task).as_posix()
    document.write_text(f"## Pulse spectrum\n\nThe narrated explanation.\n\n![Spectrum]({link})\n", encoding="utf-8")
    report_path = task / "review-report.json"
    report = save_report(report_path, document.name, frame=link)
    unselected.unlink()
    assert run(tmp_path, "validate", task=task)["complete"]
    report["illustrations"][0]["document_anchor"] = "#missing-section"
    state.atomic_write_json(report_path, report)
    assert "narrated section" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    report["illustrations"][0]["document_anchor"] = "#pulse-spectrum"
    state.atomic_write_json(report_path, report)
    frame.write_bytes(b"broken")
    assert "hash or size changed" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    _, batch = sampling.load_batch(task, manifest, "batch-0001")
    digest, size = state.sha256_file(frame)
    batch["first_pass"]["frames"][0].update(sha256=digest, size_bytes=size)
    batch_path = task / manifest["batches"][0]["state_path"]
    state.atomic_write_json(batch_path, batch)
    assert "illustration integrity failed" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    batch["first_pass"]["frames"][0]["pts_ms"] = 1001
    state.atomic_write_json(batch_path, batch)
    assert "invalid source timing" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    document.write_text("## Pulse spectrum\n\nThe narrated explanation.\n", encoding="utf-8")
    report["illustrations"] = []
    report["intervals"][0]["transcript_segment_ids"] = []
    state.atomic_write_json(report_path, report)
    assert "unexplained transcript segments" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    reason = "The quoted speech is inaudible"
    document.write_text(f"## DRAFT\n\n00:00:00.000 {reason}.\n", encoding="utf-8")
    report["intervals"][0].update(classification="unresolved", reason=reason, transcript_segment_ids=["segment-000001"])
    state.atomic_write_json(report_path, report)
    assert run(tmp_path, "validate", task=task, code=1)["gaps"]
    draft = run(tmp_path, "validate", "--draft", task=task)
    assert draft["draft_ready"] and not draft["complete"]
    assert run(tmp_path, "finalize", task=task, code=1).startswith("Error: document validation failed")
