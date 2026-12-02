## Workflow Reference

## Output Resolution

The invocation directory, project root, and Skill directory are separate facts:

1. Capture `$PWD` when the process starts. Read only its `.env.video-to-markdown`, `.env.local` and `.env`.
2. Resolve the project root from `--project-root`, otherwise `git rev-parse --show-toplevel`, otherwise `$PWD`.
3. Resolve the output base from `VIDEO_TO_MARKDOWN_TASK_OUTPUT_DIR`, otherwise the project root.
4. Unless `--output-parent` was supplied, append `data/video-to-markdown/`.
5. Create `YYYYMMDDHHMMSS-<complete-original-video-filename>/` without overwriting an existing path. Task/subdirectory/runtime permissions use OS/parent defaults, including `.state/`; later writes and recovery do not tighten them. Private files retain their separate protection. The timestamp is local time to seconds. A same-second collision fails explicitly; use another output parent or start after the next second, never overwrite a task.
6. Set the initial document to `<complete-original-video-filename>.md`, preserving the video extension. Resolve `--copy-dir` relative to the invocation directory. Without it, use the original local video's parent; URL inputs have no extra copy. This destination is independent of source storage policy and `--output-parent`.

`VIDEO_TO_MARKDOWN_SOURCE_VIDEO_DIR` is independent:

- unset: keep a local input in place; download a URL input to `<task-dir>/source/`;
- `project`: copy/download to `<task-dir>/source/`;
- absolute path: copy/download to `<value>/<task-dir-name>/`;
- any other relative value: reject before copying or downloading.

## Agent Loop

For a saved `visual_mode: illustrations`, follow [Webinar illustrations](#webinar-illustrations).

1. Run `start` or `resume` and inspect its JSON result.
   Relay any `vision_notice` according to [the mandatory notice rule](vision-routing.md#announce-before-recognition), including with fixed settings and pending transcription, before the first image call in this run.
   If it returns a transcription action, follow [transcription.md](transcription.md) before continuing. Exit code zero alone does not mean transcription or the document is complete. Always relay default/identity save results and dependency result-check notices, including after a successful resume.
2. If visuals are explicitly skipped, use subtitle/audio coverage and proceed to writing. No-audio visual tasks have an empty transcript with a verified `no_audio` source.
3. For enabled visuals, choose once through [vision-routing.md](vision-routing.md), then run `batch` and execute every returned dispatch with that route. Originals, contact sheets and results share a saved parent batch. A batch is not complete merely because its contact sheet was opened.
4. Save supported observations and unresolved details through `vision-record` (native/main) or `vision-run` (API/independent). Follow the same route for supplements; the writing Agent uses returned facts when another model is selected.
5. After all first-pass batches, run at least one second-pass decision over the observation set. Use `resample` where evidence is incomplete; otherwise persist the no-resampling decision with `adaptive-review --reason ...`.
6. Generate GIFs only where motion is information.
7. Write the returned `document` path, then `review-report.json` with that document's filename.
8. Review final screenshots through `screenshot-review`, selected-route execution and `--accept`. Run `validate`; repair blockers. Bounded unresolved work uses timed draft intervals and the `--draft` flag on adaptive review, validation and finalization.
9. Follow the naming decision in SKILL.md, then run `finalize --title <title>` or `finalize --keep-name`. It applies the final names and produces the requested copy. Return the paths from the command, including the optional copy.

### Webinar illustrations

Use `start --visual-mode illustrations` for a source-faithful record of the spoken explanation with optional images. Supply timed subtitles when available. The task saves `vision.mode=illustrations` and resumes using that mode. Add `--skip-visuals <user-reason>` when the task explicitly calls for text only.

1. Read the saved transcript in source order and write the full explanation. Keep substantive spoken claims, examples and qualifications. Mark any genuine missing explanation with its source time and reason. Relay the saved vision notice before viewing images.
2. When visuals are enabled, every batch across the full video must complete visual screening before `validate` and `finalize` can pass. `illustrations` mode splits the video into 10-minute batches, persists a packet-first PTS frame index (`.state/frame-index.json`, falling back to decoded `-show_frames` whenever packet PTS is absent or disagrees with decoded `showinfo`), prepares `batch-0001` on `start`, and prepares remaining `pending` batches lazily on demand via `batch`. Each batch uses single-pass 0.5 Hz light thumbnail scanning with perceptual deduplication (64-bit dHash + multi-tile grayscale diff + 60-second anchor, capped at 36 candidates / 3 contact sheets) and does not extract full-resolution PNGs until candidates are shortlisted.
3. Repeat `batch` -> `vision-run` (plus `vision-begin` / `vision-record` for native/main routes) until `batch` returns `next_action: write_document`:
   - **Stage 1 (`purpose: screen`)**: send only the batch's contact sheets and transcript. The viewer returns `selected_frame_ids` and a non-empty `screening_summary` (with `observations: []`, `checks: []`). If no frame in that batch helps the reader, return `selected_frame_ids: []`; the batch completes as `observed` (`illustration_outcome: no_illustrations`) and skips original extraction.
   - **Stage 2 (`purpose: confirm`)**: when `selected_frame_ids` is non-empty, the next `batch` call extracts original-resolution `pts_verified` PNGs only for those shortlisted frames and prepares a `confirm` dispatch. The viewer inspects each original and returns `observations` only for clear, helpful illustrations (or `[]` if none are suitable). Use a short GIF via `make-gif` when motion helps.
4. Put each confirmed image beside its narrated passage and fill in the [illustrations review report](schemas.md#illustrations-review-report). A zero-image result uses `illustrations: []` after all batches have completed screening. Any remaining `pending`, unscreened, or unconfirmed batch blocks `validate`, `validate --draft`, and `finalize`. Use `--draft` only when the report marks genuine unresolved speech after full visual screening. Follow the saved naming rules for a new task.

To reopen a previously delivered evidence-mode draft, prepare a reviewed Markdown and the matching illustrations report. The report's `document` is the supplied file's basename. Use the same local links in Markdown and the report, including when the input is a portable copy with adjacent media.

```text
illustrations-reopen --task-dir <saved-task> --document <reviewed.md> --review-report <review.json> --reason <user-requested-change>
resume --task-dir <saved-task>
finalize --task-dir <saved-task>
```

Prefix each operation with the Skill's pinned `uv run --frozen --project <skill-dir> <skill-dir>/scripts/workflow.py` command. The import checks portable image bytes against saved originals and uses the originals' timestamps. It creates the new edition's paths only after validating the input. Retrying the same import returns the recorded edition. For further edits, use the new document and report paths returned by the command, then validate again. Pass `--draft` to finalize while substantive speech gaps remain. The new edition uses a distinct filename in the original task directory, and the old draft and delivery receipt remain available.

## Finalization and Recovery

Validation checks structural evidence and coverage; semantic fidelity still requires the selected viewer and writing Agent. `validated` still requires finalization. Naming is saved before renaming. Directory/document/internal dispatch paths change together; recovery replays unfinished renames under a lock whose identity survives the move. V4 supports task schema 4 only and preserves unsupported tasks without migration or resubmission.

The copy is `<copy-directory>/<final-document-filename>`. Its PNG/GIF references point into adjacent `<final-document-name-without-.md>.assets/`; only referenced media is copied. Relative URLs are encoded for spaces, Unicode and punctuation. Keep these together when sharing. Private state, audio, source video and unused frames are excluded.

Every copy target is checked before writing. Existing identical bytes can be reused; different bytes fail without overwrite. Each file is published atomically. If delivery is interrupted, run `finalize --task-dir <current-directory>` again; missing files are completed and the saved title is reused. A conflict can be resolved using `--copy-dir <another-directory>`. A new naming decision is not accepted after naming has begun.

If the process stops during renaming, use the printed final directory if it exists, otherwise the original directory. `resume`, `validate` and `finalize` repair saved pending path changes before using the task. No transcription is repeated for a task that already reached validation. `resume` rechecks the document and copy; a missing or changed copy returns `next_action: finalize`, not a successful delivery claim.

Drafts use `draft_validated` and `draft_delivered`, never complete-success. Resume keeps their saved route, issue budgets and timed gaps. Repair local artifacts/results without repeating a possibly executed model request. An explicit route switch archives and invalidates only affected work; finish its saved intent before resuming.

### Windows Private File Access

From 4.2.2, Windows private files grant access to their owner, SYSTEM, Administrators and the owner's current logon session. This lets native restricted owner tokens create, read, atomically replace and delete temporary state files without changing directory permissions. Temporary-file cleanup errors retain the original write/replace exception.

Loading a task verifies its manifest/private files and renews their session ACE only when the caller already has file-level WRITE_DAC. The renewal uses a file handle, rejects directories, reparse points, multiple hard links, other owners and grants to unrelated identities, and preserves file content and task IDs. Previous logon SIDs must resolve to the same owner or an expired session; other lookup failures are rejected.

Legacy files can remain unreadable or unwritable to a restricted token that cannot update their DACL. Report the exact file and failed operation, preserve the state and stop; do not change directory/global ACLs, elevate or disable the sandbox. A caller that already has the owner's necessary file rights can renew the manifest/private session access on load. This does not recursively repair old task files or authorize a separate owner-permission operation on business data. New tasks need no legacy repair.

### Early Initialization Failure

`resume --task-dir` requires the real schema-4 `manifest.json` and `.state/private.json` with the same saved task UUID. A directory name, business request ID or timestamp is not that UUID. Missing initialization records produce a failure; this is not a supported task to reconstruct by hand. Preserve the directory and report which initialization step completed, without publishing private records.

Before any new `start`, reconcile the original execution log and known provider/operation IDs. An uncertain upload, ASR or model request must be reconciled through its provider's public recovery path first; missing local state alone does not prove no external write occurred. If the original execution is confirmed stopped before those actions, the caller may start once with the original frozen inputs/options in a fresh output parent. Keep the old partial directory; obtain the new task's actual ID and returned paths from the successful public `start`. The business caller handles any version/binding update through its own public protocol. Never edit private JSON, fabricate a UUID or modify a business ledger to make recovery appear successful.

This version does not change permissions on old directories. If an old task root or `.state/` prevents access, report its exact resolved directory and inspect inheritance/link boundaries. A separately authorized, directory-only repair may enable inheritance on the specifically listed directory (Windows: `icacls <exact-directory> /inheritance:e`). Inspect and verify each target independently; do not use `/T`, reset ACLs, change owners, touch files or broaden project/global permissions. On other operating systems, propose a separately scoped operation after inspecting the actual parent/default policy. After access is restored, use public `resume` only when genuine initialization records exist; otherwise follow the preceding early-failure protocol.

## Observation Rules

- Describe visible facts, not likely intent.
- Bind each fact to one or more `frame_id` values.
- Keep OCR text as observed; mark illegible parts uncertain.
- A frame before and after an action does not prove the intermediate motion.
- When transcript and image conflict, record the conflict and resample before writing.
- A static screenshot may represent a stable state. Use a GIF when direction, order, transformation, or interaction is the content.

## Document Rules

- Preserve chronological order.
- Keep source detail. Compression is allowed only for fillers, false starts, and exact repetition.
- Give images useful alt text and include `HH:MM:SS.mmm` in the alt text or nearby prose.
- Use inline image links with paths relative to the document, such as `assets/frames/...`.
- Do not claim millisecond ASR accuracy when the source transcript only supplies seconds.
- Use `start_ms` and `end_ms` to place transcript content on the video timeline. Treat `raw_start` and `raw_end` as audit evidence; when `timing_adjustments` exists, do not restore the out-of-range raw value into review intervals.
- Surface uncertainty in the prose instead of choosing an unsupported interpretation.
