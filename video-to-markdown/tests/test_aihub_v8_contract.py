"""Tests for AIhub Studio 8.x V3 contract support, cross-major isolation, and real installed 8.x CLI checks."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from video_to_markdown import aihub_audio, external, state
from test_providers import invoke, isolated_configuration, mock_dependency
from test_workflow import video

SKILL = Path(__file__).resolve().parents[1]


def _make_plugin(root: Path, version: str) -> Path:
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "skills/aihub-audio").mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"name": "aihub-studio", "version": version}), encoding="utf-8")
    (root / "skills/aihub-audio/SKILL.md").write_text("---\nname: aihub-audio\n---\n", encoding="utf-8")
    for name in ("aihub.ps1", "aihub.mjs"):
        (root / "scripts" / name).touch()
    return root


def _saved_v8_run(argv) -> Path:
    output = Path(argv[argv.index("--output-dir") + 1])
    record = output / "20261207205000-audio-run-v8130001/run.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{"schema_version":1,"kind":"aihub-run","skill":"aihub-audio"}', encoding="utf-8")
    return record


@pytest.mark.parametrize(
    "version,expected_profile,expected_modern,expected_delivery_check",
    [
        ("1.2.9", None, False, False),
        ("1.3.0", "legacy-upload", False, False),
        ("6.5.0", None, False, False),
        ("6.5.1", "local-transcription", True, False),
        ("6.6.0", "local-transcription", True, False),
        ("6.7.0", None, False, False),
        ("7.0.0", "local-transcription-v7", True, True),
        ("7.4.2", "local-transcription-v7", True, True),
        ("8.0.0", "local-transcription-v8", True, True),
        ("8.1.3", "local-transcription-v8", True, True),
        ("8.9.0", "local-transcription-v8", True, True),
        ("9.0.0", None, False, False),
    ],
)
def test_contract_profile_table_for_v8_and_neighbors(
    version, expected_profile, expected_modern, expected_delivery_check
):
    profile = aihub_audio._contract_profile(version)
    assert profile == expected_profile
    assert aihub_audio._is_modern(profile) is expected_modern
    assert aihub_audio._uses_delivery_check(profile) is expected_delivery_check


def test_aihub_v8_omits_review_requirements_and_adopts_delivered_transcript_directly(
    tmp_path, video, capsys, monkeypatch
):
    plugin = _make_plugin(tmp_path / "aihub-v8-plugin", "8.1.3")
    calls = []
    record = None

    def execute(argv, **kwargs):
        nonlocal record
        command = argv[argv.index("--skill") - 1]
        calls.append(command)
        if command == "doctor":
            return external.Result(0, json.dumps({"status": "ok"}))
        if command == "plan":
            request = state.read_json(Path(argv[argv.index("--request-file") + 1]))
            assert request["operation"] == "audio-transcribe"
            assert "review_requirements" not in request
            assert "requirement_revisions" not in request
            return external.Result(0, json.dumps({"status": "ok"}))
        if command == "run":
            record = _saved_v8_run(argv)
            output = record.parent / "files"
            output.mkdir(exist_ok=True)
            raw = {
                "schema_version": 1,
                "time_unit": "seconds",
                "speaker_alignment": "fragment-local",
                "text": "第一句。\n第二句。",
                "segments": [
                    {"text": "第一句。", "start": 0.2, "end": 0.5, "speaker": "source-1/part-1/channel-0/speaker-0"},
                    {"text": "第二句。", "start": 0.6, "end": 1.0, "speaker": "source-1/part-1/channel-0/speaker-0"},
                ],
                "duplicates": [],
                "warnings": [],
            }
            structured = output / "transcript.json"
            structured.write_text(json.dumps(raw), encoding="utf-8")
            text = output / "transcript.txt"
            text.write_text(raw["text"], encoding="utf-8")
            return external.Result(
                0,
                json.dumps(
                    {
                        "status": "delivered",
                        "run_record": str(record),
                        "model": "paraformer-v2",
                        "files": [{"path": str(p), "bytes": p.stat().st_size} for p in (structured, text)],
                        "delivery_check": {"schema_version": 1, "status": "matched", "artifacts": [], "checks": []},
                    }
                ),
            )
        raise AssertionError(f"unexpected command: {command}")

    mock_dependency(monkeypatch, execute)
    started = invoke(
        capsys,
        "start",
        "--video",
        video,
        "--skip-visuals",
        "v8 unit test",
        "--aihub-plugin-dir",
        plugin,
        "--request",
        "完整转写",
    )
    assert started["stage"] == "writing_document"
    assert started["next_action"] == "write_document"
    assert started["delivery_check_status"] == "matched"
    assert "result_check_status" not in started
    assert "user_notice" not in started
    assert calls == ["doctor", "plan", "run"]
    task = Path(started["task_dir"])
    manifest = state.read_json(task / "manifest.json")
    assert manifest["dependencies"]["aihub-audio"] == {"version": "8.1.3", "source": str(plugin.resolve())}
    transcript_doc = state.read_json(task / "transcript.json")
    assert [s["text"] for s in transcript_doc["segments"]] == ["第一句。", "第二句。"]


@pytest.mark.parametrize("bad_status", ["mismatched", "unavailable"])
def test_aihub_v8_delivery_check_failure_stops_adoption(tmp_path, video, capsys, monkeypatch, bad_status):
    plugin = _make_plugin(tmp_path / "aihub-v8-plugin", "8.1.3")
    record = None

    def execute(argv, **kwargs):
        nonlocal record
        command = argv[argv.index("--skill") - 1]
        if command in {"doctor", "plan"}:
            return external.Result(0, '{"status":"ok"}')
        if command == "run":
            record = _saved_v8_run(argv)
            return external.Result(
                0,
                json.dumps(
                    {
                        "status": "delivered",
                        "run_record": str(record),
                        "files": [],
                        "delivery_check": {"schema_version": 1, "status": bad_status, "artifacts": [], "checks": []},
                    }
                ),
            )
        raise AssertionError(command)

    mock_dependency(monkeypatch, execute)
    started = invoke(
        capsys,
        "start",
        "--video",
        video,
        "--skip-visuals",
        "v8 bad delivery_check",
        "--aihub-plugin-dir",
        plugin,
        "--request",
        "完整转写",
    )
    assert started["next_action"] == "repair_aihub_result"
    assert started["delivery_check_status"] == bad_status
    assert not (Path(started["task_dir"]) / "transcript.json").exists()


@pytest.mark.parametrize(
    "previous,replacement_version,mode,expected_action",
    [
        ("8.0.0", "8.1.3", "new-dir-explicit", "continue_aihub_audio"),
        ("8.0.0", "8.1.3", "in-place", "continue_aihub_audio"),
        ("8.1.3", "8.1.3", "new-dir-explicit", "continue_aihub_audio"),
        ("7.0.0", "8.1.3", "new-dir-explicit", "restore_aihub_dependency"),
        ("7.0.0", "8.1.3", "in-place", "restore_aihub_dependency"),
        ("6.6.0", "8.1.3", "new-dir-explicit", "restore_aihub_dependency"),
        ("6.6.0", "8.1.3", "in-place", "restore_aihub_dependency"),
        ("8.1.3", "7.0.0", "new-dir-explicit", "restore_aihub_dependency"),
        ("8.1.3", "7.0.0", "in-place", "restore_aihub_dependency"),
        ("8.1.3", "8.1.0", "new-dir-explicit", "restore_aihub_dependency"),
        ("8.1.3", "8.1.0", "in-place", "restore_aihub_dependency"),
        ("8.1.3", "9.0.0", "new-dir-explicit", "restore_aihub_dependency"),
        ("8.1.3", "9.0.0", "in-place", "restore_aihub_dependency"),
    ],
)
def test_aihub_v8_active_run_replacement_isolation(
    tmp_path, video, capsys, monkeypatch, previous, replacement_version, mode, expected_action
):
    plugin = _make_plugin(tmp_path / "initial-plugin", previous)
    replacement = _make_plugin(tmp_path / "replacement-plugin", replacement_version)
    calls = []
    record = None

    def execute(argv, **kwargs):
        nonlocal record
        command = argv[argv.index("--skill") - 1]
        calls.append(command)
        if command in {"doctor", "plan"}:
            return external.Result(0, '{"status":"ok"}')
        if command == "run":
            record = _saved_v8_run(argv)
            return external.Result(0, json.dumps({"status": "waiting", "run_record": str(record)}))
        if command == "continue":
            return external.Result(0, json.dumps({"status": "waiting", "run_record": str(record)}))
        raise AssertionError(command)

    mock_dependency(monkeypatch, execute)
    started = invoke(capsys, "start", "--video", video, "--aihub-plugin-dir", plugin, "--request", "完整转写")
    assert started["next_action"] == "continue_aihub_audio"
    task = Path(started["task_dir"])
    before = state.read_json(task / "manifest.json")

    if mode == "in-place":
        (plugin / "package.json").write_text(
            json.dumps({"name": "aihub-studio", "version": replacement_version}), encoding="utf-8"
        )
        resumed = invoke(capsys, "resume", "--task-dir", task)
        expected_source = str(plugin.resolve())
    else:
        resumed = invoke(capsys, "resume", "--task-dir", task, "--aihub-plugin-dir", replacement)
        expected_source = str(replacement.resolve() if expected_action != "restore_aihub_dependency" else plugin.resolve())

    assert resumed["next_action"] == expected_action
    allowed = expected_action != "restore_aihub_dependency"
    assert calls == ["doctor", "plan", "run"] + (["continue"] if allowed else [])
    after = state.read_json(task / "manifest.json")
    assert after["task_id"] == before["task_id"]
    assert after["skill_version"] == before["skill_version"]
    assert after["dependencies"]["aihub-audio"] == {
        "source": expected_source,
        "version": replacement_version if allowed else previous,
    }


def test_aihub_v9_unsupported_before_writes_fails_preflight(tmp_path, video, capsys, monkeypatch):
    plugin = _make_plugin(tmp_path / "aihub-v9-plugin", "9.0.0")
    mock_dependency(monkeypatch, lambda argv, **kwargs: (_ for _ in ()).throw(AssertionError(argv)))
    started = invoke(
        capsys,
        "start",
        "--video",
        video,
        "--only-provider",
        "--aihub-plugin-dir",
        plugin,
        "--request",
        "完整转写",
    )
    assert started["provider"] == "aihub-audio"
    assert started["next_action"] == "repair_aihub_dependency"
    assert started["reason"] == "aihub_dependency_contract_unsupported"


@pytest.mark.skipif(not os.environ.get("VTM_TEST_AIHUB_V8_PLUGIN"), reason="opt-in real AIhub Studio 8.x CLI integration")
@pytest.mark.parametrize("scenario", ["delivered", "query-recovery", "upload-unknown", "confirmation"])
def test_real_installed_aihub_v8_offline_cli_contract(tmp_path, video, scenario):
    plugin = Path(os.environ["VTM_TEST_AIHUB_V8_PLUGIN"]).resolve()
    package_hash = hashlib.sha256((plugin / "package.json").read_bytes()).hexdigest()
    pkg = state.read_json(plugin / "package.json")
    assert pkg["name"] == "aihub-studio" and str(pkg["version"]).startswith("8."), pkg
    entry = (
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(plugin / "scripts/aihub.ps1")]
        if os.name == "nt"
        else ["node", str(plugin / "scripts/aihub.mjs")]
    )
    log = tmp_path / "requests.jsonl"
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIHUB_", "VIDEO_TO_MARKDOWN_", "VTM_FIXTURE_"))}
    env.update(
        AIHUB_API_KEY="synthetic-v8-offline-key",
        AIHUB_AUDIO_MODELS="paraformer-v2",
        AIHUB_MODEL_FALLBACK_POLICY="off",
        VTM_FIXTURE_LOG=str(log),
        VTM_FIXTURE_SCENARIO=scenario,
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
    )
    env["NODE_OPTIONS"] = (
        env.get("NODE_OPTIONS", "") + " --import=" + (SKILL / "tests/fixtures/aihub-offline-fetch.mjs").as_uri()
    ).strip()
    if scenario == "confirmation":
        env.update(AIHUB_AUDIO_MODELS="paraformer-8k-v2,paraformer-v2", AIHUB_MODEL_FALLBACK_POLICY="confirm")
    if scenario == "query-recovery":
        env["VTM_FIXTURE_QUERY_FAILED"] = "1"

    def execute(argv, label):
        res = subprocess.run(
            list(map(str, argv)),
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert "synthetic-v8-offline-key" not in res.stdout + res.stderr
        (tmp_path / f"{label}.json").write_text(
            json.dumps({"exit": res.returncode, "stdout": res.stdout, "stderr": res.stderr}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        assert res.returncode == 0, res.stdout + res.stderr
        return json.loads(res.stdout)

    def public(label, *args):
        return execute([sys.executable, str(SKILL / "scripts/workflow.py"), *args], label)

    first = public(
        "start",
        "start",
        "--video",
        video,
        "--project-root",
        tmp_path,
        "--host",
        "codex",
        "--only-provider",
        "--no-global-config",
        "--skip-visuals",
        f"v8 real CLI offline test ({scenario})",
        "--aihub-plugin-dir",
        plugin,
        "--request",
        "完整转写测试音频",
    )
    task = Path(first["task_dir"])
    manifest = state.read_json(task / "manifest.json")
    assert manifest["dependencies"]["aihub-audio"] == {"version": pkg["version"], "source": str(plugin)}
    task_id = manifest["task_id"]
    run_records = list((task / ".state/aihub-audio").glob("*/run.json"))
    assert len(run_records) == 1

    if scenario == "delivered":
        assert first["stage"] == "writing_document", first
        assert first["next_action"] == "write_document", first
        assert first["delivery_check_status"] == "matched", first
        assert "result_check_status" not in first
        assert "user_notice" not in first
    elif scenario == "query-recovery":
        assert first["next_action"] == "continue_aihub_audio", first
        env["VTM_FIXTURE_QUERY_FAILED"] = "0"
        done = public("resume-recover", "resume", "--task-dir", task)
        assert done["stage"] == "writing_document", done
        assert done["next_action"] == "write_document", done
        assert done["delivery_check_status"] == "matched", done
    elif scenario == "upload-unknown":
        assert first["next_action"] == "submission_unknown", first
        before_log = log.read_text(encoding="utf-8")
        again = public("resume-unknown", "resume", "--task-dir", task)
        assert again["next_action"] == "submission_unknown", again
        assert log.read_text(encoding="utf-8") == before_log
    elif scenario == "confirmation":
        assert first["next_action"] == "confirm_aihub_audio", first
        before_log = log.read_text(encoding="utf-8")
        again = public("resume-confirm", "resume", "--task-dir", task)
        assert again["next_action"] == "confirm_aihub_audio", again
        assert log.read_text(encoding="utf-8") == before_log

    if scenario in {"delivered", "query-recovery"}:
        normalized = state.read_json(task / "transcript.json")
        assert [row["text"] for row in normalized["segments"]] == ["First sentence.", "Second sentence."]
        assert [row["start_ms"] for row in normalized["segments"]] == [200, 600]
        assert all(row["speaker"].startswith("source-1/part-1/") for row in normalized["segments"])
        known = execute(
            entry
            + [
                "task",
                "--skill",
                "aihub-audio",
                "--task-id",
                "synthetic-task",
                "--media",
                "audio",
                "--output-dir",
                str(tmp_path / "known-task"),
                "--wait-seconds",
                "0",
                "--no-global-config",
            ],
            "known-task",
        )
        assert known["status"] == "delivered" and known["task_id"] == "synthetic-task", known
        queried = execute(
            entry
            + [
                "resume",
                "--skill",
                "aihub-audio",
                "--record",
                known["record"],
                "--wait-seconds",
                "0",
                "--no-global-config",
            ],
            "known-resume",
        )
        assert queried["status"] == "delivered" and queried["task_id"] == "synthetic-task", queried

    requests = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert not any(row["path"].startswith("/e/v1/") for row in requests), requests
    assert not any("/llm/" in row["path"] for row in requests), requests
    uploads = sum(row["path"] == "/v3/task/submit" and row.get("kind") == "upload" for row in requests)
    submits = sum(row["path"] == "/v3/task/submit" and row.get("kind") == "submit" for row in requests)
    assert uploads == (0 if scenario == "confirmation" else 1), requests
    assert submits == (0 if scenario in {"confirmation", "upload-unknown"} else 1), requests
    after = state.read_json(task / "manifest.json")
    assert after["task_id"] == task_id and after["skill_version"] == manifest["skill_version"]
    assert hashlib.sha256((plugin / "package.json").read_bytes()).hexdigest() == package_hash
