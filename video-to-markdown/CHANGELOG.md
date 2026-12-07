## Changelog

### 4.10.0

- Support AIhub Studio **8.x** (including installed `8.1.3`) under a dedicated `local-transcription-v8` contract profile sharing `_uses_delivery_check()` with `7.x` (omits removed `review_requirements` and validates local deterministic `delivery_check`), while preserving backward compatibility with AIhub Studio `7.x` (`local-transcription-v7`), `6.5.1+`/`6.6.x` (`local-transcription`), and `1.3+` (`legacy-upload`).
- Enforce cross-contract isolation between `7.x` and `8.x` (and in-place version upgrades/downgrades) for active saved `run_record`s: same-contract `8.x` upgrades (`8.0.0 -> 8.1.3`) continue the saved run, whereas `7.x <-> 8.x` replacements, `6.x -> 8.x`, `8.x` downgrades, and unsupported `9.x+` return `restore_aihub_dependency` without overwriting dependency metadata or hitting `8.x` `/e/v1` run-record retirement errors.
- Sync `agents/openai.yaml` `interface.short_description` prefix to `v4.10.0｜` and enforce `openai.yaml` version-prefix consistency in `tests/test_version.py`; update `README.md` (correcting stale `7.x` contract wording) and `references/transcription.md`; extend `tests/fixtures/aihub-offline-fetch.mjs` to support V3 `/v3/task/submit` (multipart upload vs JSON submission), `GET /v3/task/<id>`, `POST /v3/task/fetch`, and `GET /api/pricing`.
- Windows native validation: full Python suite (`248 passed, 15 skipped`), targeted `8.x`/`7.x`/`6.x` suite including 4 opt-in real installed `aihub-studio 8.1.3` offline CLI scenarios (`delivered`, `query-recovery`, `upload-unknown`, `confirmation`; `68 passed, 1 skipped`, 0 `/e/v1/` and 0 `/llm/` requests), 13 frontend state tests, `mypy` (0 errors on modified modules; 2 pre-existing warnings in untouched `ui_adapter.py`), `uv lock --check --offline`, and `skill-schema` (`--policy standard` and `--policy workspace`) all passed with 0 failures. Real Windows native Codex CLI `0.174.0` (`workspace-write` sandbox with verified sandbox-local `uv`/`ffmpeg`/`ffprobe` copies, session `01a250aa-7c45-7e41-82fb-8e08dcab036f`, `codex_exit=0`, `turn.completed`) discovered `4.10.0` (`SKILL.md` + `agents/openai.yaml`), completed real offline `aihub-studio 8.1.3` V3 transcription (`delivery_check_status: "matched"`, 1 V3 upload, 1 V3 submit, 0 `/e/v1/` or `/llm/`), finished `validate` + `finalize --keep-name` + `resume` (`stage: "complete"`), and verified V3 `query-recovery` (`continue_aihub_audio` -> `writing_document`, 1 upload / 1 submit). **macOS acceptance remains pending**; WorkBuddy testing is excluded per workspace policy; no live paid cloud ASR was called.

### 4.9.0

- Support AIhub Studio **7.x** (`local-transcription-v7` contract without external AI `result_check`; checks local deterministic `delivery_check` and omits removed `review_requirements`), while retaining backward compatibility with AIhub Studio `6.5.x`/`6.6.x` (`local-transcription`) and `1.3+` (`legacy-upload`).
- Pre-check local readiness of `aihub-studio` (installed + `doctor` ok) and `lark-cli` (`>=1.0.98,<2` with an authenticated Feishu profile) before switching providers. When neither is installed and properly configured, pause with `choose_asr_method` (default recommendation: `aihub-api-key` via `aihub-studio`, plus `feishu-minutes` and `other`) instead of blindly falling back to an unconfigured Feishu flow.
- When the user chooses `other` (`resume --choice other --other-asr-method ... [--other-asr-notes ...]`), create or update a managed `<!-- video-to-markdown:asr-method v1 -->` section in `<project-root>/AGENTS.md` (blocking accidental secrets), reuse that documented method (`use_project_asr_method`) in subsequent runs of the same project, and accept the produced timestamped transcript via `resume --subtitle <path>`.
- Windows native validation: affected Python regression suites (69 passed), real cross-repo offline CLI integration against `aihub-studio 7.0.0` (7/7 passed), 13 frontend state tests, and `skill-schema` standard validation passed with 0 failures. Real Windows native Codex CLI 0.172.0 (`workspace-write` sandbox with verified sandbox-local `uv`/`ffmpeg`/`ffprobe` copies, session `01a23d19-bedb-7780-aaf1-4d6a489f2b79`) discovered `4.9.0`, verified dual preflight fallback to `choose_asr_method` (default `aihub-api-key`), secret rejection on `--choice other`, managed `AGENTS.md` creation and `use_project_asr_method` reuse, `--subtitle` resume to `writing_document`, and real offline `aihub-studio 7.0.0` transcription (`delivery_check_status: "matched"`, 0 `/llm/` calls). **macOS acceptance remains pending**; WorkBuddy testing is excluded per workspace policy; no real cloud ASR or remote API was called.

### 4.8.0

- Persist the video PTS frame index in `.state/frame-index.json` across CLI invocations for all visual modes, using fast `ffprobe -show_packets` indexing with automatic `-show_frames` fallback when packet timestamps are missing or disagree with decoded `showinfo` verification (`pts_verified` unchanged).
- Decouple `illustrations` mode from dense `evidence` sampling: split webinars/lectures into 10-minute batches, prepare remaining batches lazily on demand via `batch`, run single-pass lightweight 0.5 Hz thumbnail scanning with perceptual deduplication (64-bit dHash, multi-tile grayscale diff and 60-second anchor, capped at 36 candidates / 3 contact sheets), and avoid upfront full-resolution PNG extraction.
- Introduce two-stage layered selection on the existing `batch` -> `vision-run` -> `vision-begin` -> `vision-record` loop: Stage 1 (`purpose: screen`) inspects contact sheets only and shortlists `selected_frame_ids` (completing zero-illustration batches directly), and Stage 2 (`purpose: confirm`) extracts `pts_verified` original PNGs only for shortlisted frames and confirms them at full resolution.
- Enforce a hard full-video batch coverage gate in `validate` and `finalize` for `illustrations` mode with enabled visuals (excluding `--skip-visuals` and `illustrations-reopen` imports): every batch across `[0, duration_ms)` must complete screening and any required original confirmation, and selected PNGs must be confirmed originals. Preserve `evidence` mode, schema 4, `--skip-visuals`, and `illustrations-reopen` compatibility.
- Windows native validation: 213 Python tests and 13 frontend state tests passed; `skill-schema` (standard and workspace) passed with 0 failures. Real Windows native Codex CLI 0.172.0 (`workspace-write` sandbox with verified sandbox-local runtime copies) discovered `4.8.0`, verified `.state/frame-index.json` (`index_method: "packets"`), confirmed hard `validate` blocking on unscreened/pending batches, completed two-stage `screen` -> `confirm` on `batch-0001` (1 original `pts_verified` PNG) and zero-illustration `screen` on `batch-0002` (0 confirm dispatches, 0 new PNGs), and finished `validate` (`complete: true`), `finalize`, and `resume` (`stage: "complete"`). macOS acceptance remains pending; WorkBuddy testing is excluded per workspace policy; no cloud ASR or remote vision API was called.

### 4.7.0

- Add a saved illustrations mode for webinars and lectures. Keep spoken coverage complete and choose PNG or GIF illustrations for the relevant passage.
- Validate the narrated outline and selected media, including timestamps, placement, decoding and fingerprints. Record substantive speech gaps for draft review.
- Reopen delivered evidence-mode drafts as a new edition of the same task, using reviewed Markdown, the existing transcript and retained original media.

## 4.6.0

- Recover a selected interrupted host-agent dispatch using its original images and route, with a fresh viewer and its own attempt ID. Keep the original receipt and accept a verified result covering every original frame.
- Set the text context limit directly on an existing schema 4 task. Keep the saved route, dispatch inputs and completed results.
- Use a Windows filesystem lock across processes opening the same task, including native and isolated writers.

## 4.5.0 — 2026-11-19

- 输出位置等独立设置可以先保存；视觉模型及其凭证、飞书身份绑定分别保持整组一致。业务未就绪与非法输入分开提示。
- 统一底部保存，保留失败草稿并核对不确定结果；保存保留无关字段和并发修改。
- Windows 配置保存回归；macOS 待验，本批 WorkBuddy 免实测。

## 4.4.0

- Start configuration with explicit inherit, per-task question and fixed-method strategies. Present optional saved connections as suggestions when each task still needs a choice.
- Preserve independent drafts across inheritance and file navigation, consume only submitted drafts, show other pending files, and remove edits that return to the saved baseline.
- Keep saved Keys when replacement input is cleared. Provide separate delete/cancel actions, retain atomic same-file connections, and distinguish unavailable capability from unverified capability and future-use settings.
- Preserve input on conflicts, response loss, service stop and expiry. Require reload/review before applying an outdated draft; recover a lost save response from a session-local request receipt without replaying the save.
- Reuse unchanged UI CLI capability evidence for at most 30 seconds, invalidating it when runtime configuration changes. This avoids repeated process discovery during preview/validation/readback; task execution still performs live checks.
- Windows Codex: 201 Python tests and 12 frontend state tests passed; real HTTP/browser checks covered configuration saves, recovery, desktop/390px layout and keyboard controls. macOS and other hosts remain untested in this batch. No external model or transcription request was made.

## 4.3.0

- Resolve the independent Codex Agent from the configured executable, the verified current Codex session, or PATH.
- Configure separate request retry and response stream recovery budgets. Both default to five attempts after the first request or disconnect. The independent route resumes existing Responses streams by ID and cursor.
- Windows Codex CLI 0.169.0 discovered the installed Skill and completed its `vision-run` workflow against a local Responses fixture. One request retry and two stream recoveries used the configured budgets. Reopening the completed dispatch returned the saved result. macOS and a live vision service remain pending.

## 4.2.4

- Accept the reviewed AIhub Studio 6.6.x / Audio 6.5.0 local-transcription contract alongside 6.5.x from 6.5.1 and the existing legacy contract. Explicit new Plugin paths can resume the original run at the same or a newer supported version; downgrades, 6.7+, 7.x and unknown versions remain rejected.
- Document explicit review-credential recovery for delivered local ASR. Preserve original ASR identity, files, receipts and review history; only an explicit new-review decision permits dependency `review --recheck`. Mismatched, inconclusive and unavailable checks keep the Video review gate.
- Windows validation: 184 script tests passed. Six offline complete-Plugin 6.5.3→6.6.0 scenarios passed against both development source and the formal Codex-installed 6.6.0 package in native Codex workspace-write/unelevated with network disabled, including interrupted/query recovery, uncertain upload, model confirmation and new review credentials without another ASR. Formal-package follow-ups preserved old 4.2.3 tasks after the old cache disappeared and queried a checking review without repeating it; a second pending recheck was rejected. macOS, other hosts, real cloud ASR and full business conversion are untested.

## 4.2.3

- Repair the AIhub Studio 6.5.1 / Audio 6.4.1 public CLI adapter while preserving the legacy 1.x contract. Pass the complete local audio to modern plan/run and let the dependency own measured preprocessing, uploads, model confirmation and fragment recovery.
- Adopt complete merged JSON with global seconds, actual word times and fragment-local speaker IDs; retain accompanying TXT as raw evidence without duplicating text. Reject incomplete text alignment and invalid timing.
- Recover timestamped run records after a lost response, preserve known tasks and unknown uploads, and retain stopped modern plans without starting another provider. Keep the original schema-4 task UUID and creation-version field on resume; no manifest-version upgrade command is introduced.
- Continue a saved 6.5 run through an explicitly selected same-or-newer supported patch at its new installation path. Preserve operation receipts, unknown uploads and model confirmation; reject downgrade and cross-contract path replacements.
- Windows: 177 script tests passed. Formal AIhub Studio 6.5.3 / Audio 6.4.3 passed four public CLI scenarios through native Codex 0.169.0 workspace-write/unelevated with network disabled: pending result review, query recovery, unknown upload and model confirmation. Upload/generation counts remained 1/1, 1/1, 1/0 and 0/0. The prior saved synthetic download failure also resumed through an isolated 6.5.3 candidate without another upload or generation. All transport was offline and synthetic; macOS, other hosts, real cloud ASR and full business conversion remain untested.

## 4.2.2

- Fix the first manifest replacement under Windows native Codex workspace-write/unelevated. Private file DACLs include the owner's current logon SID to satisfy restricted-token access checks; directory defaults and schema 4 remain unchanged.
- Renew legacy manifest/private session access only with existing file-level WRITE_DAC, verifying owner/privacy and rejecting aliases or unrelated grants. Restricted callers cannot automatically repair inaccessible legacy files; no escalation or directory/global ACL change is attempted.
- Preserve the original atomic-write error if temporary-file deletion also fails.
- Windows: 156 tests, native Codex 0.169.0 discovery and public start/resume under unelevated and mxc, repeated private/manifest/batch replacement and 276-character manifest paths passed. Synthetic supplied subtitles reached writing_document with no ASR or vision requests; full conversion and macOS remain outside this acceptance.

## 4.2.1

- Preserve OS/parent permission defaults for task roots, all subdirectories including `.state`, later state writes/recovery and the bundled configuration runtime. Remove directory-mode/DACL tightening and the requirement for private directories to disable inheritance.
- Retain private-file ACLs and atomic writes. Create Windows private temporary files with the existing owner/SYSTEM/Administrators DACL and verify it before writing, avoiding post-creation owner/DACL edits that native sandbox backends can reject or ignore. Other users' grants remain invalid.
- Document public recovery when initialization stopped before an official task UUID existed; preserve old partial directories and require separate, narrowly scoped authorization for any old-directory permission repair. The frozen UI 1.2.0 storage backport is marked in its vendor manifest; the shared UI product is not upgraded.
- Windows native tests: 152 passed. Codex 0.169.0 workspace-write loaded 4.2.1 and passed directory initialization/recovery acceptance under mxc and the configured default backend (the latter with the same portable ffmpeg prepared inside the test workspace). This is separate from full media conversion; macOS acceptance remains pending. No cloud ASR, vision request or original business task is run for this repair.

## 4.1.1

- Fix the configuration form showing a default main Agent and enabled per-task questions when the selected file actually inherits a fixed method/model and `ask_each_task: false`. Show inherited values read-only, identify their source, and distinguish saved settings from unsaved independent drafts.
- Move save scope and the inheritance control above the vision form. Keep file drafts separate; preview removal with the real loader, preserve drafts after validation failures, and show when a lower-priority save remains overridden. Independent connections never copy another layer's model, Base URL or Key.
- Windows Codex: 150 script tests passed; real-browser synthetic configuration checks passed for inheritance, scopes/drafts/reset, save/readback/removal, remote connection isolation and desktop/390px layouts. Reuse the unaffected 4.1.0 vision-notice and conversion evidence. Mac acceptance remains pending; no external model or transcription service was invoked.

## 4.1.0

- Require a user-visible vision notice before recognition for new selections, fixed configurations, resumed tasks and route switches. Start/resume/switch results include a safe `vision_notice`, including transcription-pending and completed/draft recovery paths.
- Identify the saved method, planned model, host/service, independent runtime and configuration source. Separate configured model IDs from verified execution identity; main conversations without an exposed model ID say so. Omit keys, private service paths and connection/request records. Explicit visual skips return no vision notice.
- Windows: 150 script tests, mypy and pinned official/workspace Skill validation passed. The current Codex conversation loaded the candidate source and completed fixed-choice notice, saved-route resume, actual image inspection, screenshot review, delivery and completed-task recovery; explicit skips returned no vision notice. No new conversation or external model/ASR service was used. Mac acceptance is pending; unaffected 4.0.0 behavior retains its recorded verification scope.

## 4.0.0

- Select vision once per task from four choices presented together: main Agent, native host/model, independent Codex Agent with a custom connection, or a Chat Completions image API. Writing and ASR remain independent. Native model catalogs/capabilities come from actual session evidence; unavailable and unverified paths are shown honestly, and model mismatches never trigger silent fallback.
- Add a local configuration page with real dotenv preview, project/global source display, private credentials, atomic save/readback, CSRF protection and 60-minute idle expiry. Fixed host-specific routes or per-new-task questions share the CLI's loader.
- Sample 5-second periodic candidates plus scene/local-region changes, retaining every original through capacity splits. Preserve parent batch context, immutable input hashes, model receipts, request accounting and route-change invalidation.
- Verify original-resolution PNG against decoded PTS, including long GOP, fractional FPS and nonzero starts. Rank dense neighbors with FFmpeg blurdetect; the selected viewer must confirm readable matching content before replacing evidence or final screenshots.
- Support explicit visual skipping, verified no-audio visual-only tasks, persistent two-round per-issue budgets and timed unresolved drafts distinct from complete delivery. Preserve raw API responses and ambiguous outcomes without blind replay.
- **Breaking:** task schema 4 rejects schema 3 and older without migration, recreation or ASR resubmission; `vision-record`/route adapters replace the former `record-observations` CLI. Previously completed documents remain intact. Output naming/copy rules and ASR provider policy continue unchanged.
- Permit supplemental observations to combine new frames with previously inspected same-batch evidence, rechecking saved input and image hashes; prepared or foreign-batch work does not count as inspected evidence.
- Windows: 137 tests, mypy, official/workspace Skill validation, real configuration-page save/readback and desktop/mobile layout checks passed. Actual Codex CLI 0.167.2 completed main-Agent vision with supplied subtitles, dense supplementation, final screenshot checks, portable delivery and completed-task resume. The existing sandbox image-path restriction required presenting the same image bytes through the host's image output tool; permissions were unchanged and the temporary Skill mount was restored. Mac 待验; other native hosts/models and real external model/transcription services remain untested.

## 3.0.0

- **Breaking output contract:** default to `data/video-to-markdown/YYYYMMDDHHMMSS-<complete-video-filename>/`, with the complete video extension retained in the Markdown filename. Task timestamps now use seconds.
- After content review, append a content-derived title only for opaque filenames. Replace manual rename questions and the old `rename` command with resumable `finalize`.
- Add `--copy-dir` for a portable Markdown copy and its referenced images/GIFs. Default to the original local video's directory; URL inputs require an explicit copy directory. Refuse conflicting files without overwriting them.
- Repair managed-source, frame, contact-sheet and dependency paths when the task directory changes. Preserve rename intent for crash recovery, keep the task lock across renames, and verify copies on resume.
- Task schema 3 rejects older tasks without migration or resubmission. Transcription provider behavior is unchanged.
- Windows: 96 script tests passed, plus actual Codex CLI 0.166.0 supplied-subtitle conversion through visual review, finalization, portable delivery and completed-task resume. Verified temporary runtime copies were used without changing sandbox settings. macOS acceptance is pending; real transcription services were not retested.

## 2.0.0

- Transcription uses installed AIhub Audio or user-authorized Feishu Minutes. AIhub Audio is the default; per-task overrides and configured defaults are supported.
- Definite AIhub failure can switch this task to Feishu once. Feishu quota exhaustion offers an explicit per-task/default choice. Confirmation, processing, uncertain writes and result-download failures retain their original operation.
- Persist provider selection, Feishu identity confirmation, operation intents, raw receipts and retry cooldowns; prevent concurrent task resume.
- Preserve complete raw transcripts, real timing granularity, audio hashes/encoding/track offsets, and block invalid transcription timing.
- Repair native Windows private persistence and runtime bootstrap, preserve supplied-subtitle selection, verify prepared audio and revalidate completed artifacts.
- **Breaking migration:** remove direct AIhub HTTP implementation and credential aliases. Retire `VIDEO_TO_MARKDOWN_ASR_MODEL`; do not copy credentials or silently change its model intent. Preserve but reject old task schemas without resubmission.
- Add user-facing three-host instructions and platform-specific update guidance. New real-service and host acceptance remain separately unverified; see README for recovery and existing video-evidence limitations.
