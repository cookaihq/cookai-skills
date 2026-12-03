"""Durable coordination of the transcription dependencies and user choice."""
from pathlib import Path

from . import aihub_audio, config, feishu, project_agents, state, transcript


def public_status(private: dict) -> dict:
    route = private["transcription"]
    result = {"provider": route["provider"], "paused": bool(route.get("paused"))}
    if "default_save" in route:
        result["default_save"] = route["default_save"]
    if "agents_md_update" in route:
        result["agents_md_update"] = route["agents_md_update"]
    if "project_asr_method" in route:
        result["project_asr_method"] = route["project_asr_method"]
    for provider in route["providers"].values():
        for key in ("identity_save", "result_check_status", "delivery_check_status", "user_notice", "retry_history"):
            if key in provider:
                result[key] = provider[key]
    return result


def pending(task_dir: Path, manifest: dict, private: dict, action: str, **details) -> dict:
    route = private["transcription"]
    route["status"] = action
    state.save_private(task_dir, private)
    manifest["asr"] = {"provider": route["provider"], "state": action,
                       "reason": route.get("reason"), "failures": route.get("failures", {})}
    manifest["stage"] = "asr_pending"
    state.save_manifest(task_dir, manifest)
    return {"task_dir": str(task_dir), "stage": manifest["stage"], "provider": route["provider"],
            "next_action": action, "reason": route.get("reason"),
            **public_status(private), **details}


def _has_cloud_writes(private: dict) -> bool:
    return any(key.startswith(("aihub-", "feishu-")) for key in private.get("operations", {}))


def _project_root(manifest: dict) -> Path:
    return Path(manifest["settings"].get("project_root") or manifest["settings"]["invocation_cwd"]).resolve()


def _adopt_other_subtitle(task_dir: Path, manifest: dict, private: dict, subtitle: str, language: str | None) -> None:
    route = private["transcription"]
    subtitle_path = Path(subtitle).expanduser().resolve()
    value = transcript.parse_subtitle(
        subtitle_path,
        language=language,
        duration_ms=manifest.get("source", {}).get("duration_ms"),
    )
    method = (route.get("project_asr_method") or {}).get("method")
    value["source"]["asr_method"] = method or "other"
    transcript.write_transcript(task_dir, value)
    manifest["transcript_source"] = {
        "kind": value["source"]["kind"],
        "path": str(subtitle_path),
        **({"asr_method": method} if method else {}),
    }
    route["status"] = "transcript_ready"
    state.save_private(task_dir, private)
    manifest["asr"] = {"provider": "other", "state": "supplied_other_asr", **({"method": method} if method else {})}
    state.save_manifest(task_dir, manifest)


def advance(task_dir: Path, manifest: dict, private: dict, **options) -> dict | None:
    route = private["transcription"]
    choice = options.get("choice")
    if choice == "pause":
        route["paused"] = True
    elif choice in {"continue", "aihub-once", "aihub-default", "aihub-api-key", "feishu-minutes", "other"}:
        route["paused"] = False
    if route["provider"] == "feishu-minutes":
        uncertain = feishu.reconcile(task_dir, private)
        if uncertain:
            route["feishu_choice_allowed"] = False
            return pending(task_dir, manifest, private, uncertain.pop("action"), **uncertain)
        if route["providers"].get("feishu-minutes", {}).get("minute_token"):
            route["feishu_choice_allowed"] = False
    if route.get("paused"):
        return pending(task_dir, manifest, private, "paused")
    if choice in {"aihub-once", "aihub-default"}:
        if route["provider"] != "feishu-minutes" or not route.get("feishu_choice_allowed"):
            raise state.StateError("provider switch is not available while a submission or result is unresolved")
        if "aihub-audio" in route.get("failures", {}) or manifest["settings"].get("only_provider"):
            return pending(task_dir, manifest, private, "both_providers_failed")
        if choice == "aihub-default":
            route["default_save"] = config.save_default(options["resolved"], cwd=Path(manifest["settings"]["invocation_cwd"]), provider="aihub-audio")
        route["provider"] = "aihub-audio"
        route["manual_switch_from"] = "feishu-minutes"
        route["feishu_choice_allowed"] = False
        state.save_private(task_dir, private)
    elif choice == "aihub-api-key":
        if _has_cloud_writes(private) or route["provider"] not in {"unselected", "other", "aihub-audio"}:
            raise state.StateError("cannot switch to aihub-api-key while another cloud ASR submission is active")
        route.get("failures", {}).pop("aihub-audio", None)
        route["provider"] = "aihub-audio"
        route["automatic_switches"] = 0
        route["explicit_selection"] = "aihub-api-key"
        route.pop("reason", None)
        state.save_private(task_dir, private)
    elif choice == "feishu-minutes":
        if _has_cloud_writes(private) or route["provider"] not in {"unselected", "other", "feishu-minutes"}:
            raise state.StateError("cannot switch to feishu-minutes while another cloud ASR submission is active")
        route.get("failures", {}).pop("feishu-minutes", None)
        route["provider"] = "feishu-minutes"
        route["explicit_selection"] = "feishu-minutes"
        route.pop("reason", None)
        state.save_private(task_dir, private)
    elif choice == "other":
        if _has_cloud_writes(private):
            raise state.StateError("cannot switch to another ASR method after a cloud ASR submission has started")
        method = options.get("other_asr_method") or ""
        notes = options.get("other_asr_notes") or ""
        recorded = project_agents.record_project_asr_method(_project_root(manifest), method=method, notes=notes)
        route["provider"] = "other"
        route["explicit_selection"] = "other"
        route["agents_md_update"] = recorded
        route["project_asr_method"] = {
            "agents_md": recorded["path"],
            "method": recorded["method"],
            "notes": recorded["notes"],
            "section": recorded["section"],
        }
        route.pop("reason", None)
        state.save_private(task_dir, private)
        if options.get("subtitle"):
            _adopt_other_subtitle(task_dir, manifest, private, options["subtitle"], options.get("language"))
            return None
        return pending(
            task_dir,
            manifest,
            private,
            "supply_other_asr_transcript",
            audio_for_asr=str(options["audio_path"]),
            agents_md_update=recorded,
            project_asr_method=route["project_asr_method"],
        )

    if route["provider"] == "unselected":
        if options.get("subtitle"):
            if _has_cloud_writes(private):
                raise state.StateError("cannot adopt --subtitle after a cloud ASR submission has started")
            route["provider"] = "other"
            state.save_private(task_dir, private)
            _adopt_other_subtitle(task_dir, manifest, private, options["subtitle"], options.get("language"))
            return None
        project_root = _project_root(manifest)
        return pending(
            task_dir,
            manifest,
            private,
            "choose_asr_method",
            default_choice="aihub-api-key",
            choices=["aihub-api-key", "feishu-minutes", "other", "pause"],
            preflight=route.get("preflight", {}),
            audio_for_asr=str(options["audio_path"]),
            project_agents_md=str(project_root / "AGENTS.md"),
        )

    if route["provider"] == "other":
        if options.get("subtitle"):
            if _has_cloud_writes(private):
                raise state.StateError("cannot adopt --subtitle after a cloud ASR submission has started")
            _adopt_other_subtitle(task_dir, manifest, private, options["subtitle"], options.get("language"))
            return None
        if route.get("explicit_selection") == "other":
            return pending(
                task_dir,
                manifest,
                private,
                "supply_other_asr_transcript",
                audio_for_asr=str(options["audio_path"]),
                project_asr_method=route.get("project_asr_method"),
            )
        return pending(
            task_dir,
            manifest,
            private,
            "use_project_asr_method",
            audio_for_asr=str(options["audio_path"]),
            project_asr_method=route.get("project_asr_method"),
            preflight=route.get("preflight", {}),
            default_choice="aihub-api-key",
            choices=["aihub-api-key", "feishu-minutes", "other", "pause"],
        )

    result = None
    if route["provider"] == "aihub-audio":
        result = aihub_audio.advance(task_dir, manifest, private, **options)
        if result and result.get("failed"):
            reason = result.pop("failed")
            aihub_preflight = result.pop("aihub_preflight", None) or {
                "installed": False,
                "configured": False,
                "reason": reason,
            }
            route.setdefault("failures", {})["aihub-audio"] = reason
            route["reason"] = reason
            if route.get("explicit_selection") == "aihub-api-key":
                result["aihub_preflight"] = aihub_preflight
                result["choices"] = ["aihub-api-key", "feishu-minutes", "other", "pause"]
                return pending(task_dir, manifest, private, result.pop("action"), **result)
            if "feishu-minutes" in route["failures"]:
                return pending(task_dir, manifest, private, "both_providers_failed")
            if (not manifest["settings"].get("only_provider") and not route["automatic_switches"]
                    and route.get("manual_switch_from") != "feishu-minutes"):
                cwd = Path(manifest["settings"]["invocation_cwd"])
                lark_probe = feishu.probe_ready(cwd=cwd, resolved=options["resolved"])
                if lark_probe.get("installed") and lark_probe.get("configured"):
                    route["provider"] = "feishu-minutes"
                    route["automatic_switches"] += 1
                else:
                    route["preflight"] = {"aihub_studio": aihub_preflight, "lark_cli": lark_probe}
                    project_root = _project_root(manifest)
                    documented = project_agents.read_project_asr_method(project_root)
                    if documented:
                        route["provider"] = "other"
                        route["reason"] = "neither_aihub_nor_lark_ready"
                        route["project_asr_method"] = documented
                        return pending(
                            task_dir,
                            manifest,
                            private,
                            "use_project_asr_method",
                            audio_for_asr=str(options["audio_path"]),
                            project_asr_method=documented,
                            preflight=route["preflight"],
                            default_choice="aihub-api-key",
                            choices=["aihub-api-key", "feishu-minutes", "other", "pause"],
                        )
                    route["provider"] = "unselected"
                    route["reason"] = "neither_aihub_nor_lark_ready"
                    return pending(
                        task_dir,
                        manifest,
                        private,
                        "choose_asr_method",
                        default_choice="aihub-api-key",
                        choices=["aihub-api-key", "feishu-minutes", "other", "pause"],
                        preflight=route["preflight"],
                        audio_for_asr=str(options["audio_path"]),
                        project_agents_md=str(project_root / "AGENTS.md"),
                    )
            else:
                return pending(task_dir, manifest, private, result.pop("action"), **result)
        elif result:
            result.pop("aihub_preflight", None)
            return pending(task_dir, manifest, private, result.pop("action"), **result)
    if route["provider"] == "feishu-minutes":
        result = feishu.advance(task_dir, manifest, private, **options)
        feishu_state = route["providers"].get("feishu-minutes", {})
        route["feishu_choice_allowed"] = bool(result and result.get("action") not in {"submission_unknown", "wait_feishu", "retry_feishu_query", "retry_feishu_export", "repair_transcript_timing"}
            and not feishu_state.get("minute_token") and not feishu_state.get("uncertain_write"))
        if result and route["feishu_choice_allowed"] and not manifest["settings"].get("only_provider") and "aihub-audio" not in route.get("failures", {}):
            result["choices"] = ["aihub-once", "pause"]
        if result and result.get("action") == "feishu_quota_choice":
            route.setdefault("failures", {})["feishu-minutes"] = "feishu_quota_exhausted"
            if "aihub-audio" in route["failures"] or manifest["settings"].get("only_provider"):
                result["action"] = "both_providers_failed"
            else:
                result["choices"] = ["aihub-once", "aihub-default", "pause"]
    if result is None:
        route["status"] = "transcript_ready"
        state.save_private(task_dir, private)
        manifest["asr"] = {"provider": route["provider"], "state": "transcript_ready"}
        state.save_manifest(task_dir, manifest)
        return None
    action = result.pop("action")
    return pending(task_dir, manifest, private, action, **result)
