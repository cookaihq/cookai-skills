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
from video_to_markdown import cli, media, paths, review, sampling, state, vision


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
        assert (task / media.FRAME_INDEX_RELATIVE).is_file()
        assert not list((task / "assets" / "frames").glob("*.png"))
        batch = run(tmp_path, "batch", task=task)
        assert batch["illustration_stage"] == "screen"
        for record in batch["dispatches"]:
            target = ("--dispatch-id", record["dispatch_id"])
            prepared = run(tmp_path, "vision-run", *target, task=task)
            dispatch = prepared["input"]
            assert prepared["next_action"] == "host_execute_vision"
            assert dispatch["visual_mode"] == "illustrations"
            assert dispatch["purpose"] == "screen"
            assert dispatch["frames"] == []
            assert dispatch["contact_sheets"]
            assert "contact sheets" in dispatch["instruction"].lower()
            assert "100 ns to 1 µs" in dispatch["transcript_segments"][0]["text"]
            assert dispatch["prior_observations"] == []
            run(tmp_path, "vision-begin", *target, task=task)
            screen_path = tmp_path / "screen.json"
            state.atomic_write_json(screen_path, {
                "schema_version": 1,
                "checks": [],
                "observations": [],
                "selected_frame_ids": [dispatch["candidate_frame_ids"][0]],
                "screening_summary": "Shortlist first frame for original-resolution check.",
            })
            assert run(tmp_path, "vision-record", *target, "--input", str(screen_path),
                       "--actual-model", "fixture-vision", task=task)["status"] == "complete"
        confirm_batch = run(tmp_path, "batch", task=task)
        assert confirm_batch["illustration_stage"] == "confirm"
        for record in confirm_batch["dispatches"]:
            target = ("--dispatch-id", record["dispatch_id"])
            prepared = run(tmp_path, "vision-run", *target, task=task)
            dispatch = prepared["input"]
            assert prepared["next_action"] == "host_execute_vision"
            assert dispatch["visual_mode"] == "illustrations"
            assert dispatch["purpose"] == "confirm"
            assert dispatch["contact_sheets"] == []
            assert len(dispatch["frames"]) == 1
            assert "intermediate states" in dispatch["instruction"]
            assert "omit it" in dispatch["instruction"]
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


def _complete_legacy_illustration_dispatch(task: Path, manifest: dict, batch_id: str) -> None:
    dispatches = vision.prepare_dispatch(task, manifest, batch_id, purpose="observe")
    for record in dispatches:
        _, payload = vision.dispatch_input(task, manifest, record["dispatch_id"])
        vision.reserve_call(task, manifest, record)
        vision.record_result(
            task,
            manifest,
            record["dispatch_id"],
            {"schema_version": 1, "checks": [], "observations": []},
            actual_model=None,
            already_reserved=True,
        )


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
    # Without a completed illustrations dispatch, full-video coverage gate blocks.
    assert "lacks completed vision dispatches" in str(run(tmp_path, "validate", task=task, code=1)["blockers"])
    _complete_legacy_illustration_dispatch(task, manifest, "batch-0001")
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
    # Restore a valid frame hash/PTS for the spoken-gap checks below.
    Image.new("RGB", (36, 20), "blue").save(frame)
    digest, size = state.sha256_file(frame)
    batch["first_pass"]["frames"][0].update(sha256=digest, size_bytes=size, pts_ms=0)
    state.atomic_write_json(batch_path, batch)
    for dispatch in manifest["vision"]["dispatches"]:
        if dispatch.get("visual_mode") == "illustrations":
            payload_path = task / dispatch["input"]
            payload = state.read_json(payload_path)
            payload["frames"][0].update(sha256=digest, size_bytes=size, pts_ms=0)
            state.atomic_write_json(payload_path, payload)
            dispatch["input_sha256"] = state.sha256_file(payload_path)[0]
    state.save_manifest(task, manifest)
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


def _encode_slide_video(tmp_path: Path, slides: list[tuple[int, Image.Image]], *, fps: int = 10, name: str = "slides.mp4") -> Path:
    frame_dir = tmp_path / (name + "-frames")
    frame_dir.mkdir(exist_ok=True)
    index = 0
    for count, img in slides:
        for _ in range(count):
            img.save(frame_dir / ("in-%04d.png" % index))
            index += 1
    target = tmp_path / name
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-framerate", str(fps), "-i", str(frame_dir / "in-%04d.png"),
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={index / fps:.2f}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(target),
        ],
        check=True, capture_output=True, timeout=60,
    )
    return target


def test_persisted_frame_index_reuses_cache_and_falls_back_to_decoded_frames(tmp_path, monkeypatch):
    video = make_video(tmp_path)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    cache = media.frame_index_path(task_dir)
    assert cache is not None
    sha, _ = state.sha256_file(video)
    media.clear_frame_index_cache()
    origin1, values1 = media.frame_index(video, "ffprobe", cache_path=cache, source_sha256=sha)
    assert cache.is_file()
    persisted = state.read_json(cache)
    assert persisted["index_method"] == "packets"
    assert persisted["source_sha256"] == sha
    assert persisted["pts_ms"] == list(values1)

    # Clear process cache and prove subsequent reads hit .state/frame-index.json with zero ffprobe invocations.
    media.clear_frame_index_cache()
    calls: list[list[str]] = []
    real_run = media._run

    def spy_run(command, **kwargs):
        calls.append(list(command))
        return real_run(command, **kwargs)

    monkeypatch.setattr(media, "_run", spy_run)
    origin2, values2 = media.frame_index(video, "ffprobe", cache_path=cache, source_sha256=sha)
    assert (origin2, values2) == (origin1, values1)
    assert calls == []
    assert media.nearest_frame_pts(video, 500, "ffprobe", cache_path=cache, source_sha256=sha) in values1
    assert calls == []

    # Missing packet pts_time falls back automatically to -show_frames and persists index_method="frames".
    cache.unlink()
    media.clear_frame_index_cache()
    monkeypatch.setattr(media, "_build_frame_index_packets", lambda path, bin_: None)
    origin3, values3 = media.frame_index(video, "ffprobe", cache_path=cache, source_sha256=sha)
    assert (origin3, values3) == (origin1, values1)
    assert state.read_json(cache)["index_method"] == "frames"
    assert any("-show_frames" in cmd for cmd in calls)

    # If a packet-indexed frame ever fails decoded showinfo PTS check, extract_frame rebuilds with -show_frames.
    media.clear_frame_index_cache()
    persisted["index_method"] = "packets"
    persisted["pts_ms"] = [v + 15 for v in persisted["pts_ms"]]
    state.atomic_write_json(cache, persisted)
    calls.clear()
    extracted = media.extract_frame(
        video,
        requested_ms=0,
        output_dir=task_dir / "assets" / "frames",
        ffmpeg_bin="ffmpeg",
        ffprobe_bin="ffprobe",
        task_dir=task_dir,
        source_sha256=sha,
    )
    assert extracted["pts_verified"] is True
    assert state.read_json(cache)["index_method"] == "frames"
    assert any("-show_frames" in cmd for cmd in calls)


def test_illustrations_light_sampling_deduplicates_static_and_single_corner_pip(tmp_path):
    from PIL import ImageDraw

    slide_a = Image.new("RGB", (320, 192), "white")
    draw_a = ImageDraw.Draw(slide_a)
    draw_a.rectangle((10, 10, 310, 45), fill="#1b3a57")
    draw_a.rectangle((20, 70, 220, 150), outline="black", width=3)

    slide_a_pip = slide_a.copy()
    # Tiny webcam movement restricted to one corner tile (bottom-right 40x24 equivalent in 160x96 -> 80x48 in 320x192).
    ImageDraw.Draw(slide_a_pip).rectangle((265, 155, 310, 185), fill="#446688")

    slide_b = Image.new("RGB", (320, 192), "#1e293b")
    draw_b = ImageDraw.Draw(slide_b)
    draw_b.rectangle((20, 20, 300, 170), fill="#f8fafc")
    draw_b.line((30, 150, 120, 60, 210, 120, 290, 40), fill="#dc2626", width=5)

    video = _encode_slide_video(tmp_path, [(20, slide_a), (20, slide_a_pip), (20, slide_b)], fps=10)
    media.clear_frame_index_cache()
    scanned, info = media.scan_illustrations_candidates(
        video,
        start_ms=0,
        end_ms=6000,
        ffmpeg_bin="ffmpeg",
        ffprobe_bin="ffprobe",
        scan_interval_s=0.5,
    )
    assert info["raw_sampled_count"] >= 10
    assert info["kept_count"] < info["raw_sampled_count"]
    assert 2 <= len(scanned) <= 4
    pts_list = [record["pts_ms"] for record, _ in scanned]
    assert pts_list[0] < 500
    assert any(pts >= 3800 for pts in pts_list)


def test_illustrations_multibatch_coverage_gate_two_stage_and_lazy_prep(tmp_path, monkeypatch, capsys):
    from PIL import ImageDraw

    slide_1 = Image.new("RGB", (320, 192), "white")
    ImageDraw.Draw(slide_1).rectangle((20, 30, 300, 160), fill="#0f172a")
    slide_2 = Image.new("RGB", (320, 192), "#f1f5f9")
    ImageDraw.Draw(slide_2).ellipse((60, 20, 260, 170), fill="#2563eb")
    video = _encode_slide_video(tmp_path, [(30, slide_1), (30, slide_2)], fps=10, name="webinar.mp4")

    subtitle = tmp_path / "webinar.srt"
    subtitle.write_text(
        "1\n00:00:00,000 --> 00:00:03,000\nFirst we introduce the architecture diagram.\n\n"
        "2\n00:00:03,000 --> 00:00:06,000\nNow the speaker wraps up verbally.\n",
        encoding="utf-8",
    )
    capabilities = tmp_path / "caps.json"
    state.atomic_write_json(capabilities, {
        "schema_version": 1, "host": "codex", "source": "synthetic session",
        "native_agent": True, "models": [{"id": "fixture-vision", "vision": True, "available": True}],
    })
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sampling, "ILLUSTRATIONS_BATCH_MS", 3_000)

    def invoke(*argv, code=0):
        capsys.readouterr()
        rc = cli.main(list(argv))
        captured = capsys.readouterr()
        assert rc == code, (captured.out, captured.err)
        return json.loads(captured.out) if captured.out.strip() else captured.err

    started = invoke(
        "start", "--video", str(video), "--subtitle", str(subtitle),
        "--no-global-config", "--visual-mode", "illustrations",
        "--output-parent", str(tmp_path / "tasks"), "--copy-dir", str(tmp_path / "portable"),
        "--vision-method", "host-agent", "--vision-model", "fixture-vision", "--capabilities", str(capabilities),
    )
    task = Path(started["task_dir"])
    manifest = state.read_json(task / state.MANIFEST_NAME)
    assert len(manifest["batches"]) == 2
    assert manifest["batches"][0]["status"] == "ready_for_screening"
    assert manifest["batches"][1]["status"] == "pending"
    assert (task / media.FRAME_INDEX_RELATIVE).is_file()
    assert not list((task / "assets" / "frames").glob("*.png"))

    doc_path = Path(started["document"])
    doc_path.write_text(
        "## Architecture\n\nFirst we introduce the architecture diagram.\n\n"
        "## Wrap up\n\nNow the speaker wraps up verbally.\n",
        encoding="utf-8",
    )
    report_path = task / "review-report.json"
    duration = manifest["source"]["duration_ms"]
    base_report = {
        "schema_version": 1,
        "visual_mode": "illustrations",
        "document": doc_path.name,
        "intervals": [
            {"start_ms": 0, "end_ms": 3000, "classification": "represented_in_body",
             "document_anchor": "#architecture", "transcript_segment_ids": ["segment-000001"]},
            {"start_ms": 3000, "end_ms": duration, "classification": "represented_in_body",
             "document_anchor": "#wrap-up", "transcript_segment_ids": ["segment-000002"]},
        ],
        "illustrations": [],
    }
    state.atomic_write_json(report_path, base_report)

    # Gate 1: both batches incomplete -> validate, validate --draft and finalize all blocked.
    blocked = invoke("validate", "--task-dir", str(task), code=1)
    assert not blocked["complete"]
    assert "batch-0001" in str(blocked["blockers"]) and "batch-0002" in str(blocked["blockers"])
    blocked_draft = invoke("validate", "--task-dir", str(task), "--draft", code=1)
    assert not blocked_draft["draft_ready"]
    assert "document validation failed" in invoke("finalize", "--task-dir", str(task), "--keep-name", code=1)

    # Stage 1 for batch-0001: contact sheet screening only.
    b1_screen = invoke("batch", "--task-dir", str(task))
    assert b1_screen["illustration_stage"] == "screen"
    assert b1_screen["batch"]["batch_id"] == "batch-0001"
    d1 = b1_screen["dispatches"][0]["dispatch_id"]
    p1 = invoke("vision-run", "--task-dir", str(task), "--dispatch-id", d1)["input"]
    assert p1["frames"] == [] and p1["contact_sheets"]
    chosen_id = p1["candidate_frame_ids"][0]
    invoke("vision-begin", "--task-dir", str(task), "--dispatch-id", d1)
    screen1 = tmp_path / "screen1.json"
    state.atomic_write_json(screen1, {
        "schema_version": 1, "checks": [], "observations": [],
        "selected_frame_ids": [chosen_id],
        "screening_summary": "Architecture slide clearly illustrates section 1.",
    })
    invoke("vision-record", "--task-dir", str(task), "--dispatch-id", d1, "--input", str(screen1), "--actual-model", "fixture-vision")

    # Gate 2: batch-0001 awaiting_confirmation -> still blocked.
    blocked_confirm = invoke("validate", "--task-dir", str(task), code=1)
    assert "awaiting_confirmation" in str(blocked_confirm["blockers"])

    # Stage 2 for batch-0001: extracts only the shortlisted original PNG and prepares confirm dispatch.
    b1_confirm = invoke("batch", "--task-dir", str(task))
    assert b1_confirm["illustration_stage"] == "confirm"
    assert len(list((task / "assets" / "frames").glob("*.png"))) == 1
    d2 = b1_confirm["dispatches"][0]["dispatch_id"]
    p2 = invoke("vision-run", "--task-dir", str(task), "--dispatch-id", d2)["input"]
    assert p2["purpose"] == "confirm" and p2["contact_sheets"] == [] and len(p2["frames"]) == 1
    confirmed_frame = p2["frames"][0]
    assert confirmed_frame["pts_verified"] is True
    invoke("vision-begin", "--task-dir", str(task), "--dispatch-id", d2)
    confirm1 = tmp_path / "confirm1.json"
    state.atomic_write_json(confirm1, {
        "schema_version": 1, "checks": [],
        "observations": [{
            "observation_id": d2 + "-arch",
            "start_ms": confirmed_frame["pts_ms"],
            "end_ms": confirmed_frame["pts_ms"],
            "description": "Architecture block diagram clearly readable.",
            "evidence_frame_ids": [confirmed_frame["frame_id"]],
            "motion_dependent": False,
            "confidence": "certain",
            "needs_resample": False,
            "resample_reason": None,
        }],
    })
    invoke("vision-record", "--task-dir", str(task), "--dispatch-id", d2, "--input", str(confirm1), "--actual-model", "fixture-vision")

    # Gate 3 (726 scenario): batch-0001 is observed, but batch-0002 is still pending -> MUST BLOCK!
    rel_png = Path(confirmed_frame["path"]).relative_to(task).as_posix()
    doc_path.write_text(
        f"## Architecture\n\nFirst we introduce the architecture diagram.\n\n![Architecture]({rel_png})\n\n"
        "## Wrap up\n\nNow the speaker wraps up verbally.\n",
        encoding="utf-8",
    )
    base_report["illustrations"] = [{
        "path": rel_png, "document_anchor": "#architecture",
        "purpose": "Shows the architecture diagram introduced in this section",
    }]
    state.atomic_write_json(report_path, base_report)
    blocked_726 = invoke("validate", "--task-dir", str(task), code=1)
    assert "batch-0002" in str(blocked_726["blockers"])
    assert "batch-0001" not in str(blocked_726["blockers"])

    # Lazy preparation of batch-0002 reuses .state/frame-index.json with zero ffprobe index rebuilds.
    media.clear_frame_index_cache()
    probe_calls: list[list[str]] = []
    real_run = media._run

    def spy_run(command, **kwargs):
        if "ffprobe" in Path(command[0]).name.lower():
            probe_calls.append(list(command))
        return real_run(command, **kwargs)

    monkeypatch.setattr(media, "_run", spy_run)
    b2_screen = invoke("batch", "--task-dir", str(task))
    assert probe_calls == []
    assert b2_screen["illustration_stage"] == "screen"
    assert b2_screen["batch"]["batch_id"] == "batch-0002"
    d3 = b2_screen["dispatches"][0]["dispatch_id"]
    invoke("vision-run", "--task-dir", str(task), "--dispatch-id", d3)
    invoke("vision-begin", "--task-dir", str(task), "--dispatch-id", d3)
    screen2 = tmp_path / "screen2.json"
    state.atomic_write_json(screen2, {
        "schema_version": 1, "checks": [], "observations": [],
        "selected_frame_ids": [],
        "screening_summary": "Closing remarks need no additional illustration.",
    })
    invoke("vision-record", "--task-dir", str(task), "--dispatch-id", d3, "--input", str(screen2), "--actual-model", "fixture-vision")

    # Batch-0002 skipped original extraction and transitioned directly to observed.
    assert len(list((task / "assets" / "frames").glob("*.png"))) == 1
    assert invoke("batch", "--task-dir", str(task))["next_action"] == "write_document"

    # Unconfirmed original PNG injected into batch state must be rejected by validate.
    extra = media.extract_frame(
        video, requested_ms=3500, output_dir=task / "assets" / "frames",
        ffmpeg_bin="ffmpeg", ffprobe_bin="ffprobe", task_dir=task, source_sha256=manifest["source"]["sha256"],
    )
    b2_state_path = task / ".state" / "batches" / "batch-0002.json"
    b2_state = state.read_json(b2_state_path)
    b2_state["first_pass"]["frames"].append(extra)
    state.atomic_write_json(b2_state_path, b2_state)
    extra_rel = Path(extra["path"]).relative_to(task).as_posix()
    doc_path.write_text(
        f"## Architecture\n\nFirst we introduce the architecture diagram.\n\n![Architecture]({rel_png})\n\n"
        f"## Wrap up\n\nNow the speaker wraps up verbally.\n\n![Unconfirmed]({extra_rel})\n",
        encoding="utf-8",
    )
    bad_report = {**base_report, "illustrations": [
        *base_report["illustrations"],
        {"path": extra_rel, "document_anchor": "#wrap-up", "purpose": "Unconfirmed frame"},
    ]}
    state.atomic_write_json(report_path, bad_report)
    unconfirmed_err = invoke("validate", "--task-dir", str(task), code=1)
    assert "has not been confirmed" in str(unconfirmed_err["blockers"])

    # Restore confirmed-only document/report -> validate and finalize pass!
    doc_path.write_text(
        f"## Architecture\n\nFirst we introduce the architecture diagram.\n\n![Architecture]({rel_png})\n\n"
        "## Wrap up\n\nNow the speaker wraps up verbally.\n",
        encoding="utf-8",
    )
    state.atomic_write_json(report_path, base_report)
    validated = invoke("validate", "--task-dir", str(task))
    assert validated["complete"] is True
    assert len(validated["illustrations"]) == 1
    finalized = invoke("finalize", "--task-dir", str(task), "--keep-name")
    assert finalized["stage"] == "complete"
    assert (Path(finalized["task_dir"]) / media.FRAME_INDEX_RELATIVE).is_file()
    assert invoke("resume", "--task-dir", finalized["task_dir"])["stage"] == "complete"


def test_legacy_470_illustrations_pending_batch_is_blocked_while_complete_passes(tmp_path):
    task, manifest, frame, _, _ = retained_draft(tmp_path)
    manifest["vision"]["mode"] = "illustrations"
    manifest["batches"][0]["end_ms"] = 500
    manifest["batches"].append({
        "batch_id": "batch-0002", "start_ms": 500, "end_ms": 1000,
        "status": "pending", "state_path": ".state/batches/batch-0002.json",
    })
    state.save_manifest(task, manifest)
    _complete_legacy_illustration_dispatch(task, manifest, "batch-0001")
    document = task / manifest["artifacts"]["document"]
    link = frame.relative_to(task).as_posix()
    document.write_text(f"## Pulse spectrum\n\nThe narrated explanation.\n\n![Spectrum]({link})\n", encoding="utf-8")
    save_report(task / "review-report.json", document.name, frame=link)

    # Exact 726 regression: batch-0001 observed, batch-0002 pending -> blocked!
    blocked = run(tmp_path, "validate", task=task, code=1)
    assert not blocked["complete"]
    assert "batch-0002" in str(blocked["blockers"])

    # Completing batch-0002 legacy observe dispatch satisfies the coverage gate.
    frame2 = task / "assets" / "frames" / "frame-000000000500.png"
    Image.new("RGB", (36, 20), "green").save(frame2)
    digest2, size2 = state.sha256_file(frame2)
    state.atomic_write_json(task / ".state/batches/batch-0002.json", {
        "schema_version": 1, "batch_id": "batch-0002", "start_ms": 500, "end_ms": 1000,
        "first_pass": {"frames": [{"frame_id": "frame-000000000500", "pts_ms": 500, "pts_verified": True,
                                   "timestamp": "00:00:00.500", "path": str(frame2),
                                   "sha256": digest2, "size_bytes": size2, "crop": None}],
                       "contact_sheets": []},
        "resampling_rounds": [], "observation_revisions": 0,
    })
    manifest["batches"][1]["status"] = "ready_for_observation"
    state.save_manifest(task, manifest)
    _complete_legacy_illustration_dispatch(task, manifest, "batch-0002")
    assert run(tmp_path, "validate", task=task)["complete"] is True


def test_illustrations_vision_switch_resets_two_stage_batches(tmp_path, monkeypatch, capsys):
    video = make_video(tmp_path)
    subtitle = tmp_path / "speaker.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:02,000\nExplanation.\n", encoding="utf-8")
    caps = tmp_path / "caps.json"
    state.atomic_write_json(caps, {
        "schema_version": 1, "host": "codex", "source": "synthetic session",
        "main_vision": True, "native_agent": True,
        "models": [{"id": "fixture-vision", "vision": True, "available": True}],
    })
    monkeypatch.chdir(tmp_path)
    assert cli.main([
        "start", "--video", str(video), "--subtitle", str(subtitle),
        "--no-global-config", "--visual-mode", "illustrations",
        "--output-parent", str(tmp_path / "tasks"),
        "--vision-method", "main-agent", "--capabilities", str(caps),
    ]) == 0
    task = Path(json.loads(capsys.readouterr().out)["task_dir"])
    assert cli.main(["batch", "--task-dir", str(task)]) == 0
    dispatch_id = json.loads(capsys.readouterr().out)["dispatches"][0]["dispatch_id"]
    assert cli.main(["vision-begin", "--task-dir", str(task), "--dispatch-id", dispatch_id]) == 0
    capsys.readouterr()
    screen_file = tmp_path / "screen.json"
    state.atomic_write_json(screen_file, {
        "schema_version": 1, "checks": [], "observations": [],
        "selected_frame_ids": [], "screening_summary": "No image needed.",
    })
    assert cli.main(["vision-record", "--task-dir", str(task), "--dispatch-id", dispatch_id, "--input", str(screen_file)]) == 0
    capsys.readouterr()
    assert state.read_json(task / state.MANIFEST_NAME)["batches"][0]["status"] == "observed"

    assert cli.main([
        "vision-switch", "--task-dir", str(task), "--from-batch", "batch-0001",
        "--reason", "Switch to dedicated vision model",
        "--vision-method", "host-agent", "--vision-model", "fixture-vision", "--capabilities", str(caps),
    ]) == 0
    capsys.readouterr()
    updated = state.read_json(task / state.MANIFEST_NAME)
    assert updated["batches"][0]["status"] == "ready_for_screening"
    assert state.read_json(task / ".state/batches/batch-0001.json")["screening"] is None
