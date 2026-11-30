import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from test_offline_e2e import WORKFLOW
from test_review import fixture_task
from test_vision import result_for
from video_to_markdown import sampling, state, vision


def call(task, operation, *args, workflow=WORKFLOW):
    runner = Path(sys.executable)
    if workflow != WORKFLOW:
        # Use the old runner's own frozen environment, also on Windows where
        # the bootstrap's exec cannot replace the existing process in place.
        runner = workflow.parents[1] / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        assert runner.is_file(), runner
    return subprocess.run(
        [str(runner), "-B", str(workflow), operation, "--task-dir", str(task), *args],
        cwd=task.parent, encoding="utf-8", capture_output=True, timeout=60,
    )


def succeeded(process):
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def host_task(tmp_path):
    task, manifest = fixture_task(tmp_path)
    manifest["skill_version"] = "4.5.0"
    manifest["settings"]["invocation_cwd"] = str(tmp_path)
    manifest["vision"].update(host="codex", route={"method": "host-agent", "model": "vision-fixture"},
                              dispatches=[], model_calls=0)
    summary, batch = sampling.load_batch(task, manifest, "batch-0001")
    frames = []
    for index in range(5):
        image = task / "assets" / "frames" / f"original-{index}.png"
        Image.new("RGB", (64, 48), color=(index * 40, 20, 240)).save(image)
        digest, size = state.sha256_file(image)
        frames.append({"frame_id": image.stem, "path": str(image), "pts_ms": index * 100,
                       "sha256": digest, "size_bytes": size})
    batch["first_pass"]["frames"] = frames
    state.atomic_write_json(task / summary["state_path"], batch)
    dispatches = [vision.prepare_dispatch(task, manifest, summary["batch_id"], frames=group)[0]
                  for group in (frames[:1], frames[1:3], frames[3:4], frames[4:])]
    return task, frames, dispatches


def test_recover_one_started_dispatch_on_existing_task_with_larger_context(tmp_path):
    task, frames, (prior, selected, queued, original_available) = host_task(tmp_path)
    baseline = Path(os.environ.get("VIDEO_TO_MARKDOWN_TEST_BASELINE", WORKFLOW))
    selected_args = ("--dispatch-id", selected["dispatch_id"])
    succeeded(call(task, "vision-run", *selected_args, workflow=baseline))
    succeeded(call(task, "vision-begin", *selected_args, workflow=baseline))

    def record_original(dispatch, path, description=None):
        spec = ("--dispatch-id", dispatch["dispatch_id"])
        succeeded(call(task, "vision-begin", *spec, workflow=baseline))
        result = result_for(state.read_json(task / dispatch["input"]))
        if description is not None:
            result["observations"][0]["description"] = description
        if dispatch is original_available:
            blocked = call(task, "vision-recover", *spec, "--reason", "Original result is locally available")
            assert blocked.returncode == 1
            assert "original result is already saved" in blocked.stderr
        state.atomic_write_json(path, result)
        return succeeded(call(task, "vision-record", *spec, "--input", str(path),
                              "--actual-model", "vision-fixture", workflow=baseline))

    original_saved = task / ".state" / "vision" / (original_available["dispatch_id"] + "-result.json")
    state.atomic_write_json(original_saved, result_for(state.read_json(task / original_available["input"])))
    original_receipt = record_original(original_available, tmp_path / "original.json")
    succeeded(call(task, "vision-recover", "--dispatch-id", original_available["dispatch_id"], "--reason", "Recheck"))
    prior_receipt = record_original(prior, tmp_path / "prior.json", "Large earlier observation " + "文" * 65_000)
    start_manifest = state.read_json(task / state.MANIFEST_NAME)
    start_vision = start_manifest["vision"]
    before_transcript = (task / "transcript.json").read_bytes()
    before_doc = (task / "document.md").read_bytes()
    before_context = (task / ".state" / "vision" / (selected["dispatch_id"] + "-execution-context.json"))
    before_context_hash = state.sha256_file(before_context)
    queued_args = ("--dispatch-id", queued["dispatch_id"])

    blocked = call(task, "vision-run", *queued_args, workflow=baseline)
    assert blocked.returncode == 1 and "context exceeds capacity" in blocked.stderr
    capacity = succeeded(call(task, "vision-context-limit", "--max-context-chars", "524288",
                              "--reason", "Keep the full accepted observation in the reconstructed context"))
    assert capacity["previous_max_context_chars"] == 60_000
    ready = succeeded(call(task, "vision-run", *queued_args))
    assert ready["next_action"] == "host_execute_vision"
    assert ready["input"]["frames"] == frames[3:4]
    assert len(ready["input"]["continuation_results"][0]["observations"][0]["description"]) > 60_000
    queued_after_preflight = ready["dispatch"]

    recover_args = (*selected_args, "--reason", "Original viewer stopped after partial delivery",
                    "--original-agent-id", "old-viewer", "--delivered-frame-id", frames[1]["frame_id"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: call(task, "vision-recover", *recover_args), range(2)))
    recover = succeeded(call(task, "vision-recover", *recover_args))
    for reply in replies:
        if reply.returncode == 0:
            assert succeeded(reply) == recover
        else:
            assert "task is already running" in reply.stderr
    attempt = recover["recovery"]["attempt_id"]
    recovery_args = (*selected_args, "--attempt-id", attempt)
    execution = succeeded(call(task, "vision-run", *recovery_args))
    assert execution["input"]["attempt_id"] == attempt
    assert execution["input"]["frames"] == frames[1:3]
    assert execution["input"]["route"] == start_vision["route"]
    assert execution["input"]["continuation"].startswith("open a fresh Agent")
    assert state.sha256_file(before_context) == before_context_hash

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda agent: call(task, "vision-begin", *recovery_args, "--agent-id", agent),
                               ("fresh-viewer-1", "fresh-viewer-2")))
    accepted = [succeeded(reply) for reply in claims if reply.returncode == 0]
    assert len(accepted) == 1
    fresh_agent = accepted[0]["agent_id"]
    assert succeeded(call(task, "vision-run", *recovery_args))["status"] == "recovery_running"

    picked_path = tmp_path / "new-result.json"
    late_path = tmp_path / "late-old-result.json"
    state.atomic_write_json(late_path, result_for(execution["input"]))
    late_snapshot = late_path.read_bytes()
    result_args = (*recovery_args, "--actual-model", "vision-fixture", "--agent-id", fresh_agent)
    old_result = call(task, "vision-record", *selected_args, "--input", str(late_path), "--actual-model", "vision-fixture")
    assert old_result.returncode == 1 and "keep original and recovery results separate" in old_result.stderr
    result = result_for(execution["input"])
    result.update(attempt_id=attempt, viewed_frame_ids=[frames[1]["frame_id"]])
    state.atomic_write_json(picked_path, result)
    incomplete = call(task, "vision-record", *result_args, "--input", str(picked_path))
    assert incomplete.returncode == 1 and "every original frame" in incomplete.stderr

    session_code = """import json, sys
from PIL import Image
with open(sys.argv[1], encoding="utf-8") as saved:
    context = json.load(saved)
viewed = []
for item in context["frames"]:
    with Image.open(item["path"]) as image:
        image.load()
        assert image.size == (64, 48)
    viewed.append(item["frame_id"])
print(json.dumps(viewed))
"""
    completed_view = subprocess.run(
        [sys.executable, "-B", "-c", session_code, str(task / execution["dispatch"]["recovery"]["execution_context"])],
        encoding="utf-8", capture_output=True, check=True, timeout=15,
    )
    result["viewed_frame_ids"] = json.loads(completed_view.stdout)
    state.atomic_write_json(picked_path, result)
    receipt = succeeded(call(task, "vision-record", *result_args, "--input", str(picked_path)))
    assert receipt == succeeded(call(task, "vision-record", *result_args, "--input", str(picked_path)))
    assert receipt == succeeded(call(task, "vision-run", *recovery_args))
    assert receipt["status"] == "complete"
    assert receipt["attempts"][0] == recover["attempts"][0]
    assert receipt["recovery"]["original_delivered_frame_ids"] == [frames[1]["frame_id"]]
    assert len(receipt["attempts"]) == 2
    assert state.sha256_file(task / receipt["result"])[0] == receipt["result_sha256"]
    assert not (task / ".state" / "vision" / (selected["dispatch_id"] + "-result.json")).exists()
    assert late_path.read_bytes() == late_snapshot
    end = state.read_json(task / state.MANIFEST_NAME)
    assert (end["task_id"], end["skill_version"], end["asr"]) == (start_manifest["task_id"], "4.5.0", start_manifest["asr"])
    assert end["vision"]["route"] == start_vision["route"]
    assert end["vision"]["issues"] == start_vision["issues"]
    assert end["vision"]["dispatches"] == [prior_receipt, receipt, queued_after_preflight, original_receipt]
    assert end["vision"]["model_calls"] == start_vision["model_calls"] + 1
    assert (task / "transcript.json").read_bytes() == before_transcript
    assert (task / "document.md").read_bytes() == before_doc
    revisions = state.read_json(task / "visual-observations.json")["revisions"]
    assert sum(r.get("receipt_id") == selected["dispatch_id"] for r in revisions) == 1


def test_long_clarity_search_excludes_record_and_begin_processes(tmp_path):
    task, frames, (complete, viewing, to_begin, _) = host_task(tmp_path)
    model_args = ("--actual-model", "vision-fixture")
    result_path = tmp_path / "viewed.json"
    state.atomic_write_json(result_path, result_for(state.read_json(task / complete["input"])))
    complete_args = ("--dispatch-id", complete["dispatch_id"])
    succeeded(call(task, "vision-begin", *complete_args))
    prior = succeeded(call(task, "vision-record", *complete_args, *model_args, "--input", str(result_path)))
    succeeded(call(task, "vision-begin", "--dispatch-id", viewing["dispatch_id"]))
    state.atomic_write_json(result_path, result_for(state.read_json(task / viewing["input"])))
    record_args = ("--dispatch-id", viewing["dispatch_id"], *model_args, "--input", str(result_path))
    begin_args = ("--dispatch-id", to_begin["dispatch_id"])
    ready = tmp_path / "long-search-ready"
    release = tmp_path / "long-search-release"
    frame_path = tmp_path / "selected-frame.json"
    state.atomic_write_json(frame_path, frames[1])
    gate_code = """import json, runpy, sys, time
from pathlib import Path
workflow, ready, release, frame, *arguments = sys.argv[1:]
sys.path.insert(0, str(Path(workflow).parent))
from video_to_markdown import media

def gated_frame(*args, **kwargs):
    Path(ready).touch()
    deadline = time.monotonic() + 30
    while not Path(release).exists():
        if time.monotonic() > deadline:
            raise RuntimeError("test did not release the long call")
        time.sleep(0.05)
    return json.loads(Path(frame).read_text(encoding="utf-8"))

media.extract_frame = gated_frame
media.blur_score = lambda *args: 1.0
sys.argv = [workflow, *arguments]
runpy.run_path(workflow, run_name="__main__")
"""
    long_command = [sys.executable, "-B", "-c", gate_code, str(WORKFLOW), str(ready), str(release), str(frame_path),
                    "clarity-search", "--task-dir", str(task), "--batch-id", "batch-0001",
                    "--frame-id", frames[1]["frame_id"], "--issue-id", "blurry-test",
                    "--original-checked", "--reason", "Synthetic neighbor search", "--radius-ms", "100"]
    with subprocess.Popen(long_command, cwd=tmp_path, encoding="utf-8", stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as long_call:
        try:
            deadline = time.monotonic() + 12
            while long_call.poll() is None and not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            occupied = ready.exists() and (
                call(task, "vision-record", *record_args),
                call(task, "vision-begin", *begin_args),
            )
        finally:
            release.touch()
            stdout, stderr = long_call.communicate(timeout=40)
    assert long_call.returncode == 0, stderr
    assert occupied, (stdout, stderr)
    assert all(result.returncode == 1 and "task is already running" in result.stderr for result in occupied), occupied
    clarity_dispatch_id, = json.loads(stdout)["dispatch_ids"]
    after_search = state.read_json(task / state.MANIFEST_NAME)
    assert after_search["vision"]["dispatches"][0] == prior
    assert after_search["vision"]["dispatches"][1]["status"] == "running"
    assert after_search["vision"]["dispatches"][1]["attempts"][0]["number"] == 1
    assert succeeded(call(task, "vision-record", *record_args))["status"] == "complete"
    assert succeeded(call(task, "vision-begin", *begin_args))["number"] == 1
    end = state.read_json(task / state.MANIFEST_NAME)
    assert end["vision"]["dispatches"][0] == prior
    assert end["vision"]["dispatches"][1]["status"] == "complete"
    assert end["vision"]["dispatches"][2]["status"] == "running"
    assert end["vision"]["dispatches"][-1]["dispatch_id"] == clarity_dispatch_id
