from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from contextlib import contextmanager

from . import __version__, private_files


SCHEMA_VERSION = 1
TASK_SCHEMA_VERSION = 4
SKILL_VERSION = __version__
MANIFEST_NAME = "manifest.json"
PRIVATE_RELATIVE = Path(".state") / "private.json"
ILLUSTRATIONS_MODE = "illustrations"


class StateError(ValueError):
    pass


def visual_mode(manifest: dict) -> str:
    return manifest.get("vision", {}).get("mode", "evidence")


def _check_task_schema(task_dir: Path) -> None:
    if read_json(task_dir / MANIFEST_NAME).get("schema_version") != TASK_SCHEMA_VERSION:
        raise StateError("unsupported task schema: this version resumes only schema 4; files were preserved and no transcription was resubmitted")


@contextmanager
def task_lock(task_dir: Path):
    """Lock before reading mutable task state; the OS releases it after a crash."""
    if os.name == "nt":
        import pywintypes
        import win32con
        import win32file
        import winerror

        # A file byte-range lock is shared by native and sandboxed processes
        # opening the same task on disk, even in different object namespaces.
        # Keep it outside the task because Windows cannot rename a directory
        # with this descendant handle open, even with FILE_SHARE_DELETE.
        # The directory's file ID survives rename and needs no manifest read.
        identity = task_dir.stat()
        lock_dir = task_dir.parent / ".video-to-markdown-locks"
        lock_dir.mkdir(exist_ok=True)
        lock_path = lock_dir / f"{identity.st_dev:x}-{identity.st_ino:x}.lock"
        try:
            handle = win32file.CreateFile(str(lock_path), win32con.GENERIC_WRITE,
                                         win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                                         None, win32con.OPEN_ALWAYS, win32con.FILE_ATTRIBUTE_NORMAL, None)
        except pywintypes.error as exc:
            raise StateError("cannot open task lock: %s" % exc) from exc
        overlapped = pywintypes.OVERLAPPED()
        try:
            try:
                win32file.LockFileEx(handle, win32con.LOCKFILE_EXCLUSIVE_LOCK | win32con.LOCKFILE_FAIL_IMMEDIATELY,
                                     1, 0, overlapped)
            except pywintypes.error as exc:
                if exc.winerror == winerror.ERROR_LOCK_VIOLATION:
                    raise StateError("task is already running in another process") from exc
                raise StateError("cannot lock task state: %s" % exc) from exc
            try:
                _check_task_schema(task_dir)
                yield
            finally:
                win32file.UnlockFileEx(handle, 1, 0, overlapped)
        finally:
            handle.Close()
    else:
        import importlib
        _check_task_schema(task_dir)
        fcntl = importlib.import_module("fcntl")
        with (task_dir / ".state" / "task.lock").open("a+b") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise StateError("task is already running in another process") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".%s.%s.%s" % (path.name, os.getpid(), uuid.uuid4().hex))
    descriptor = None
    try:
        if os.name == "nt" and mode == 0o600:
            descriptor = private_files.create_private_file(temporary)
        else:
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                mode,
            )
            os.fchmod(descriptor, mode)
        offset = 0
        while offset < len(data):
            offset += os.write(descriptor, data[offset:])
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = None
        private_files.replace_file(temporary, path)
    finally:
        primary_error = sys.exception()
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError as cleanup_error:
            if primary_error is None:
                raise
            primary_error.add_note("Temporary state cleanup also failed: %s (%s)" % (temporary, cleanup_error))


def atomic_write_json(path: Path, value: Any, *, mode: int = 0o600) -> None:
    atomic_write_bytes(path, canonical_json(value), mode=mode)


def read_json(path: Path) -> Any:
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise StateError("state path is not a regular single-link file: %s" % path)
        data = path.read_bytes()
        after = path.lstat()
    except OSError as exc:
        raise StateError("cannot read state file: %s" % path) from exc
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise StateError("state file changed while being read: %s" % path)
    try:
        return json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateError("invalid JSON state: %s" % path) from exc


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def initialize_task(task_dir: Path, *, settings_snapshot: dict, document_name: str = "document.md") -> tuple[dict, dict]:
    for relative in (
        "assets/frames",
        "assets/motion",
        "source",
        ".state/batches",
    ):
        (task_dir / relative).mkdir(parents=True, exist_ok=True)
    task_id = str(uuid.uuid4())
    created = utc_now()
    manifest = {
        "schema_version": TASK_SCHEMA_VERSION,
        "skill_version": SKILL_VERSION,
        "task_id": task_id,
        "task_dir_name": task_dir.name,
        "created_at": created,
        "updated_at": created,
        "stage": "created",
        "source": None,
        "settings": settings_snapshot,
        "asr": {
            "provider": settings_snapshot.get("asr_provider", "aihub-audio"),
            "state": "not_started",
            "file_id": None,
            "uploaded_at": None,
            "task_id": None,
            "url_expiry_notice": None,
        },
        "batches": [],
        "vision": {"enabled": True, "status": "awaiting_selection", "route": None,
                   "dispatches": [], "model_calls": 0, "issues": {}, "screenshot_reviews": []},
        "artifacts": {
            "document": document_name,
            "transcript": "transcript.json",
            "visual_observations": "visual-observations.json",
            "review_report": "review-report.json",
        },
        "validation": {"complete": False, "checked_at": None, "blockers": []},
    }
    private = {
        "schema_version": TASK_SCHEMA_VERSION,
        "task_id": task_id,
        "generation": 1,
        "transcription": {
            "default_provider": settings_snapshot.get("asr_provider", "aihub-audio"),
            "provider": settings_snapshot.get("asr_provider", "aihub-audio"),
            "status": "new", "attempted": [], "automatic_switches": 0, "providers": {},
        },
    }
    atomic_write_json(task_dir / MANIFEST_NAME, manifest)
    atomic_write_json(task_dir / PRIVATE_RELATIVE, private)
    return manifest, private


def load_task(task_dir_value: str | os.PathLike[str]) -> tuple[Path, dict, dict]:
    task_dir = Path(task_dir_value).expanduser().resolve()
    try:
        for relative in (MANIFEST_NAME, PRIVATE_RELATIVE):
            private_files.ensure_private_access(task_dir / relative, 0o600)
    except (OSError, ValueError) as exc:
        raise StateError(str(exc)) from exc
    manifest = read_json(task_dir / MANIFEST_NAME)
    private = read_json(task_dir / PRIVATE_RELATIVE)
    if not isinstance(manifest, dict) or not isinstance(private, dict):
        raise StateError("task state must be JSON objects")
    if manifest.get("schema_version") != TASK_SCHEMA_VERSION:
        raise StateError("unsupported task schema: this version resumes only schema 4; files were preserved and no transcription was resubmitted")
    if private.get("schema_version") != TASK_SCHEMA_VERSION:
        raise StateError("unsupported private state schema")
    if manifest.get("task_id") != private.get("task_id"):
        raise StateError("manifest and private state task IDs differ")
    return task_dir, manifest, private


def save_manifest(task_dir: Path, manifest: dict) -> None:
    manifest["updated_at"] = utc_now()
    atomic_write_json(task_dir / MANIFEST_NAME, manifest)


def save_private(task_dir: Path, private: dict) -> None:
    private["generation"] = int(private.get("generation", 0)) + 1
    atomic_write_json(task_dir / PRIVATE_RELATIVE, private)


def create_empty_artifacts(task_dir: Path, document_name: str = "document.md") -> None:
    if not (task_dir / "visual-observations.json").exists():
        atomic_write_json(
            task_dir / "visual-observations.json",
            {"schema_version": SCHEMA_VERSION, "revisions": []},
        )
    if not (task_dir / document_name).exists():
        atomic_write_bytes(
            task_dir / document_name,
            b"# Video document\n\n",
            mode=0o644,
        )
