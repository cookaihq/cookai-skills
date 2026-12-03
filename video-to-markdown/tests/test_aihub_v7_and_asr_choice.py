"""Tests for AIhub Studio 7.x support, ASR readiness preflight, user choice, and project AGENTS.md recording."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from video_to_markdown import cli, external, project_agents, state
from test_providers import invoke, isolated_configuration, mock_dependency
from test_workflow import video


@pytest.fixture
def aihub_v7_plugin(tmp_path):
    root = tmp_path / "aihub-v7-plugin"
    (root / "scripts").mkdir(parents=True)
    (root / "skills/aihub-audio").mkdir(parents=True)
    (root / "package.json").write_text('{"name":"aihub-studio","version":"7.0.0"}', encoding="utf-8")
    (root / "skills/aihub-audio/SKILL.md").write_text("---\nname: aihub-audio\n---\n", encoding="utf-8")
    for name in ("aihub.ps1", "aihub.mjs"):
        (root / "scripts" / name).touch()
    return root


def _saved_v7_run(argv):
    output = Path(argv[argv.index("--output-dir") + 1])
    record = output / "20261204010000-audio-run-v7000001/run.json"
    record.parent.mkdir(parents=True)
    record.write_text('{"schema_version":1,"kind":"aihub-run","skill":"aihub-audio"}', encoding="utf-8")
    return record


def test_aihub_v7_omits_review_requirements_and_adopts_delivered_transcript_directly(
    tmp_path, video, capsys, monkeypatch, aihub_v7_plugin
):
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
            record = _saved_v7_run(argv)
            output = record.parent / "files"
            output.mkdir(exist_ok=True)
            raw = {
                "schema_version": 1,
                "time_unit": "seconds",
                "speaker_alignment": "fragment-local",
                "text": "第一句。\n第二句。",
                "segments": [
                    {"text": "第一句。", "start": 0.1, "end": 0.5, "speaker": "s1"},
                    {"text": "第二句。", "start": 0.6, "end": 1.0, "speaker": "s1"},
                ],
                "duplicates": [],
                "warnings": [],
            }
            structured = output / "transcript.json"
            structured.write_text(json.dumps(raw), encoding="utf-8")
            text = output / "transcript.txt"
            text.write_text(raw["text"], encoding="utf-8")
            return external.Result(0, json.dumps({
                "status": "delivered",
                "run_record": str(record),
                "model": "paraformer-v2",
                "files": [{"path": str(p), "bytes": p.stat().st_size} for p in (structured, text)],
                "delivery_check": {"schema_version": 1, "status": "matched", "artifacts": [], "checks": []},
            }))
        raise AssertionError(f"unexpected command: {command}")

    mock_dependency(monkeypatch, execute)
    started = invoke(
        capsys,
        "start",
        "--video",
        video,
        "--skip-visuals",
        "v7 test",
        "--aihub-plugin-dir",
        aihub_v7_plugin,
        "--request",
        "完整转写",
    )
    assert started["stage"] == "writing_document"
    assert started["next_action"] == "write_document"
    assert started["delivery_check_status"] == "matched"
    assert "result_check_status" not in started
    assert "user_notice" not in started
    assert calls == ["doctor", "plan", "run"]
    transcript_doc = state.read_json(Path(started["task_dir"]) / "transcript.json")
    assert [s["text"] for s in transcript_doc["segments"]] == ["第一句。", "第二句。"]


def test_aihub_v7_delivery_check_mismatch_stops_adoption_and_patch_upgrade_continues(
    tmp_path, video, capsys, monkeypatch, aihub_v7_plugin
):
    replacement = tmp_path / "aihub-v7-patch"
    shutil.copytree(aihub_v7_plugin, replacement)
    (replacement / "package.json").write_text('{"name":"aihub-studio","version":"7.0.1"}', encoding="utf-8")
    record = None

    def execute(argv, **kwargs):
        nonlocal record
        command = argv[argv.index("--skill") - 1]
        if command in {"doctor", "plan"}:
            return external.Result(0, '{"status":"ok"}')
        if command == "run":
            record = _saved_v7_run(argv)
            return external.Result(0, json.dumps({"status": "waiting", "run_record": str(record)}))
        if command == "continue":
            return external.Result(0, json.dumps({
                "status": "delivered",
                "run_record": str(record),
                "files": [],
                "delivery_check": {"schema_version": 1, "status": "mismatched", "artifacts": [], "checks": []},
            }))
        raise AssertionError(command)

    mock_dependency(monkeypatch, execute)
    started = invoke(capsys, "start", "--video", video, "--aihub-plugin-dir", aihub_v7_plugin, "--request", "转写")
    assert started["next_action"] == "continue_aihub_audio"
    resumed = invoke(capsys, "resume", "--task-dir", started["task_dir"], "--aihub-plugin-dir", replacement)
    assert resumed["next_action"] == "repair_aihub_result"
    assert resumed["delivery_check_status"] == "mismatched"


def test_preflight_asks_user_when_neither_aihub_nor_lark_ready_and_defaults_to_aihub_api_key(
    tmp_path, video, capsys, monkeypatch
):
    def execute(argv, **kwargs):
        if argv[0] == "lark-cli":
            return external.Result(127, "", "not found", missing=True)
        raise AssertionError(argv)

    monkeypatch.setattr(external, "execute", execute)
    started = invoke(capsys, "start", "--video", video, "--aihub-unavailable")
    assert started["next_action"] == "choose_asr_method"
    assert started["provider"] == "unselected"
    assert started["default_choice"] == "aihub-api-key"
    assert started["choices"] == ["aihub-api-key", "feishu-minutes", "other", "pause"]
    assert started["preflight"]["aihub_studio"]["installed"] is False
    assert started["preflight"]["lark_cli"]["installed"] is False

    # Resuming without a choice preserves choose_asr_method.
    again = invoke(capsys, "resume", "--task-dir", started["task_dir"])
    assert again["next_action"] == "choose_asr_method"
    assert again["default_choice"] == "aihub-api-key"

    # Choosing default aihub-api-key switches back to aihub-audio and requests plugin discovery.
    chosen = invoke(capsys, "resume", "--task-dir", started["task_dir"], "--choice", "aihub-api-key")
    assert chosen["provider"] == "aihub-audio"
    assert chosen["next_action"] == "load_aihub_audio"


def test_installed_but_unconfigured_aihub_without_ready_lark_asks_user_and_reports_plugin_dir(
    tmp_path, video, capsys, monkeypatch, aihub_v7_plugin
):
    def execute(argv, **kwargs):
        if argv[0] == "lark-cli":
            if argv[1:] == ["--version"]:
                return external.Result(0, "lark-cli version 1.0.98")
            if argv[1:] == ["profile", "list"]:
                return external.Result(0, "[]")
            raise AssertionError(argv)
        command = argv[argv.index("--skill") - 1]
        if command == "doctor":
            return external.Result(1, json.dumps({"status": "not_submitted", "error": "Missing AIHUB_API_KEY"}))
        raise AssertionError(argv)

    monkeypatch.setattr(external, "execute", execute)
    started = invoke(capsys, "start", "--video", video, "--aihub-plugin-dir", aihub_v7_plugin)
    assert started["next_action"] == "choose_asr_method"
    assert started["default_choice"] == "aihub-api-key"
    assert started["preflight"]["aihub_studio"]["installed"] is True
    assert started["preflight"]["aihub_studio"]["configured"] is False
    assert started["preflight"]["aihub_studio"]["plugin_dir"] == str(aihub_v7_plugin.resolve())
    assert started["preflight"]["lark_cli"]["installed"] is True
    assert started["preflight"]["lark_cli"]["configured"] is False
    assert started["preflight"]["lark_cli"]["reason"] == "lark_cli_no_feishu_profile"


def test_missing_aihub_switches_to_feishu_only_when_lark_cli_is_installed_and_authenticated(
    tmp_path, video, capsys, monkeypatch
):
    def execute(argv, **kwargs):
        if argv == ["lark-cli", "--version"]:
            return external.Result(0, "lark-cli version 1.0.98")
        if argv == ["lark-cli", "profile", "list"]:
            return external.Result(0, json.dumps([{"name": "work", "appId": "cli_app", "brand": "feishu"}]))
        if argv == ["lark-cli", "--profile", "work", "auth", "status", "--json"]:
            return external.Result(0, json.dumps({
                "appId": "cli_app",
                "brand": "feishu",
                "identities": {"user": {"available": True, "openId": "ou_123", "tokenStatus": "valid"}},
            }))
        raise AssertionError(argv)

    monkeypatch.setattr(external, "execute", execute)
    started = invoke(capsys, "start", "--video", video, "--aihub-unavailable")
    assert started["provider"] == "feishu-minutes"
    assert started["next_action"] == "select_feishu_profile"
    assert started["reason"] == "aihub_dependency_unavailable"


def test_choosing_other_creates_and_updates_project_agents_md_and_reuses_on_next_task(
    tmp_path, video, capsys, monkeypatch
):
    def execute(argv, **kwargs):
        if argv[0] == "lark-cli":
            return external.Result(127, "", "not found", missing=True)
        raise AssertionError(argv)

    monkeypatch.setattr(external, "execute", execute)
    started = invoke(capsys, "start", "--video", video, "--skip-visuals", "other asr", "--aihub-unavailable")
    assert started["next_action"] == "choose_asr_method"

    # Secrets in method/notes must be rejected without creating AGENTS.md.
    secret_code = cli.main([
        "resume",
        "--task-dir",
        str(started["task_dir"]),
        "--choice",
        "other",
        "--other-asr-method",
        "自定义接口 sk-secretvalue1234567890",
    ])
    secret_out = capsys.readouterr()
    assert secret_code == 1
    assert "credential or secret" in secret_out.err
    agents_md = tmp_path / "AGENTS.md"
    assert not agents_md.exists()

    # Choosing other creates AGENTS.md directly and asks for timestamped transcript.
    selected = invoke(
        capsys,
        "resume",
        "--task-dir",
        started["task_dir"],
        "--choice",
        "other",
        "--other-asr-method",
        "剪映导出 SRT 字幕",
        "--other-asr-notes",
        "将 source/audio-for-asr.mp3 导入剪映生成 SRT 后传回 --subtitle",
    )
    assert selected["next_action"] == "supply_other_asr_transcript"
    assert selected["provider"] == "other"
    assert selected["agents_md_update"]["status"] == "created"
    assert agents_md.is_file()
    content = agents_md.read_text(encoding="utf-8")
    assert project_agents.START_MARKER in content
    assert "剪映导出 SRT 字幕" in content
    assert "source/audio-for-asr.mp3" in content

    # Supplying the produced subtitle resumes the paused task cleanly.
    srt = tmp_path / "out.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,800\n你好世界\n", encoding="utf-8")
    finished = invoke(capsys, "resume", "--task-dir", started["task_dir"], "--subtitle", srt)
    assert finished["stage"] == "writing_document"
    assert finished["next_action"] == "write_document"
    saved = state.read_json(Path(started["task_dir"]) / "transcript.json")
    assert saved["segments"][0]["text"] == "你好世界"
    assert saved["source"]["asr_method"] == "剪映导出 SRT 字幕"

    # Existing unrelated AGENTS.md content is preserved when updating the block.
    agents_md.write_text("# My Project\n\nKeep this section.\n\n" + content, encoding="utf-8")

    # Next task in the same project detects AGENTS.md and returns use_project_asr_method directly.
    second = invoke(capsys, "start", "--video", video, "--skip-visuals", "second task", "--aihub-unavailable", "--output-parent", tmp_path / "out-2")
    assert second["next_action"] == "use_project_asr_method"
    assert second["project_asr_method"]["method"] == "剪映导出 SRT 字幕"

    # Updating to another method replaces only the managed block and preserves unrelated lines.
    updated = invoke(
        capsys,
        "resume",
        "--task-dir",
        second["task_dir"],
        "--choice",
        "other",
        "--other-asr-method",
        "通义听悟导出带时间戳文稿",
        "--subtitle",
        srt,
    )
    assert updated["stage"] == "writing_document"
    assert updated["agents_md_update"]["status"] == "updated"
    new_content = agents_md.read_text(encoding="utf-8")
    assert "# My Project" in new_content and "Keep this section." in new_content
    assert "通义听悟导出带时间戳文稿" in new_content
    assert "剪映导出 SRT 字幕" not in new_content


@pytest.mark.skipif(not os.environ.get("VTM_TEST_AIHUB_V7_PLUGIN"), reason="opt-in real AIhub Studio 7.x CLI integration")
def test_real_aihub_v7_offline_cli_contract(tmp_path, video):
    plugin = Path(os.environ["VTM_TEST_AIHUB_V7_PLUGIN"]).resolve()
    skill = Path(__file__).resolve().parents[1]
    log = tmp_path / "requests.jsonl"
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIHUB_", "VIDEO_TO_MARKDOWN_"))}
    env.update(
        AIHUB_API_KEY="synthetic-v7-key",
        AIHUB_AUDIO_MODELS="paraformer-v2",
        AIHUB_MODEL_FALLBACK_POLICY="off",
        VTM_FIXTURE_LOG=str(log),
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
    )
    env["NODE_OPTIONS"] = (env.get("NODE_OPTIONS", "") + " --import=" + (skill / "tests/fixtures/aihub-offline-fetch.mjs").as_uri()).strip()

    def public(*args):
        res = subprocess.run(
            [sys.executable, str(skill / "scripts/workflow.py"), *map(str, args)],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        assert "synthetic-v7-key" not in res.stdout + res.stderr
        return json.loads(res.stdout)

    started = public(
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
        "v7 real CLI offline test",
        "--aihub-plugin-dir",
        plugin,
        "--request",
        "完整转写",
    )
    assert started["stage"] == "writing_document", started
    assert started["next_action"] == "write_document", started
    assert started["delivery_check_status"] == "matched", started
    assert "result_check_status" not in started
    assert "user_notice" not in started
    task = Path(started["task_dir"])
    normalized = state.read_json(task / "transcript.json")
    assert [row["text"] for row in normalized["segments"]] == ["First sentence.", "Second sentence."]
    requests = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert not any("/llm/" in row["path"] for row in requests), requests
    assert sum(row["path"] == "/v3/task/submit" for row in requests) == 1
    assert sum(row["method"] == "POST" and row["path"].endswith("/generations") for row in requests) == 1

