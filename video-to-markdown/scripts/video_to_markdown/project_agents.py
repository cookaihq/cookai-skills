"""Read and update the managed video-to-markdown ASR method note in project AGENTS.md."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from . import state

START_MARKER = "<!-- video-to-markdown:asr-method v1 -->"
END_MARKER = "<!-- /video-to-markdown:asr-method -->"
BLOCK_PATTERN = re.compile(
    r"<!-- video-to-markdown:asr-method(?:\s+v\d+)? -->.*?<!-- /video-to-markdown:asr-method -->",
    re.DOTALL,
)
SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bBearer\s+\S+", re.IGNORECASE),
    re.compile(r"\b(?:AIHUB_API_KEY|OPENAI_API_KEY|API_KEY|ACCESS_TOKEN|SECRET_KEY|PASSWORD)\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"https?://[^\s/:]+:[^\s/@]+@", re.IGNORECASE),
)


def _reject_secrets(label: str, text: str) -> None:
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise state.StateError(
                f"{label} appears to contain a credential or secret; never store API keys or tokens in AGENTS.md"
            )


def _clean_single_line(label: str, value: str, *, required: bool) -> str:
    cleaned = " ".join(value.strip().splitlines()).strip()
    if required and not cleaned:
        raise state.StateError(f"{label} must be a non-empty description")
    if len(cleaned) > 1000:
        raise state.StateError(f"{label} exceeds the 1000-character limit")
    _reject_secrets(label, cleaned)
    return cleaned


def render_section(method: str, notes: str = "") -> str:
    clean_method = _clean_single_line("other ASR method", method, required=True)
    clean_notes = _clean_single_line("other ASR notes", notes, required=False) if notes else ""
    lines = [
        START_MARKER,
        "## video-to-markdown 语音转文字方式",
        "",
        "当前项目使用 `video-to-markdown` 且本机未安装或未正确配置 `aihub-studio` / `lark-cli` 时，默认采用以下语音转文字方式：",
        "",
        f"- 方式：{clean_method}",
    ]
    if clean_notes:
        lines.append(f"- 说明：{clean_notes}")
    lines.extend([
        "- 衔接要求：按上述方式将视频或任务目录中的 `source/audio-for-asr.mp3` 转为带时间戳的字幕或转写文本（SRT、VTT 或约定时间戳格式），再通过 `video-to-markdown` 的 `--subtitle` 参数传入接续后续画面分析与成稿。",
        "- 凭证边界：不得在本文件中写入任何 API Key、Token 或账号密码；所需密钥仅保存在被 Git 忽略的本地配置文件（如 `.env.local`）或进程环境变量中。",
        END_MARKER,
    ])
    return "\n".join(lines)


def read_project_asr_method(project_root: Path) -> dict | None:
    agents_md = Path(project_root).resolve() / "AGENTS.md"
    if not agents_md.is_file():
        return None
    try:
        text = agents_md.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    match = BLOCK_PATTERN.search(text)
    if not match:
        return None
    block = match.group(0)
    method_match = re.search(r"^- 方式：(.+)$", block, re.MULTILINE)
    if not method_match:
        return None
    notes_match = re.search(r"^- 说明：(.+)$", block, re.MULTILINE)
    return {
        "agents_md": str(agents_md),
        "method": method_match.group(1).strip(),
        "notes": notes_match.group(1).strip() if notes_match else "",
        "section": block,
    }


def record_project_asr_method(project_root: Path, *, method: str, notes: str = "") -> dict:
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise state.StateError(f"project root does not exist: {root}")
    agents_md = root / "AGENTS.md"
    if agents_md.exists() and agents_md.is_symlink():
        agents_md = agents_md.resolve()
    section = render_section(method, notes)
    if agents_md.exists():
        if not agents_md.is_file():
            raise state.StateError(f"cannot write project AGENTS.md because target is not a regular file: {agents_md}")
        existing = agents_md.read_text(encoding="utf-8")
        if BLOCK_PATTERN.search(existing):
            updated = BLOCK_PATTERN.sub(lambda _m: section, existing, count=1)
        else:
            trimmed = existing.rstrip("\r\n")
            updated = (trimmed + "\n\n" if trimmed else "") + section + "\n"
        status = "updated"
    else:
        updated = section + "\n"
        status = "created"
    fd, tmp_name = tempfile.mkstemp(prefix=".agents-md-", suffix=".tmp", dir=str(agents_md.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, agents_md)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return {
        "path": str(agents_md),
        "status": status,
        "method": _clean_single_line("other ASR method", method, required=True),
        "notes": _clean_single_line("other ASR notes", notes, required=False) if notes else "",
        "section": section,
    }
