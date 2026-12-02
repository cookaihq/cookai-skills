from __future__ import annotations

import json
import http.client
import math
from email.utils import parsedate_to_datetime
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from bisect import bisect_left
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from PIL import Image as PILImage

from . import paths, state


USER_AGENT = "video-to-markdown/1.0"
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_TIMEOUT_SECONDS = 120


class MediaError(ValueError):
    pass


class IncompleteDownload(ConnectionError):
    pass


def _run(command: list[str], *, timeout: float, operation: str) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        name = command[0]
        hint = "brew install ffmpeg" if "ff" in Path(name).name else "install %s" % name
        raise MediaError("%s is unavailable. Run: %s" % (name, hint)) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError("%s exceeded %.0f seconds" % (operation, timeout)) from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace")[-2000:]
        raise MediaError("%s failed: %s" % (operation, detail.strip()))
    return result


def preflight(ffmpeg_bin: str, ffprobe_bin: str) -> dict:
    versions = {}
    for key, binary in (("ffmpeg", ffmpeg_bin), ("ffprobe", ffprobe_bin)):
        result = _run([binary, "-version"], timeout=30, operation=key + " preflight")
        line = result.stdout.decode("utf-8", "replace").splitlines()
        versions[key] = line[0] if line else "unknown"
    try:
        import PIL
    except Exception as exc:
        raise MediaError("Pillow import failed: %s" % exc) from exc
    versions["pillow"] = getattr(PIL, "__version__", "unknown")
    return versions


def probe_video(path: Path, ffprobe_bin: str) -> dict:
    result = _run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        timeout=120,
        operation="ffprobe source video",
    )
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise MediaError("ffprobe returned invalid JSON") from exc
    streams = document.get("streams") if isinstance(document, dict) else None
    if not isinstance(streams, list) or not any(
        isinstance(item, dict) and item.get("codec_type") == "video" for item in streams
    ):
        raise MediaError("source has no video stream")
    duration_values = []
    format_data = document.get("format") if isinstance(document.get("format"), dict) else {}
    duration_values.append(format_data.get("duration"))
    duration_values.extend(
        item.get("duration") for item in streams if isinstance(item, dict)
    )
    duration = None
    for value in duration_values:
        if value is None:
            continue
        try:
            candidate = float(value)
        except (TypeError, ValueError):
            continue
        if candidate > 0:
            duration = candidate if duration is None else max(duration, candidate)
    if duration is None:
        raise MediaError("ffprobe did not report a positive duration")
    return {
        "duration_ms": int(round(duration * 1000)),
        "format": format_data,
        "streams": streams,
    }


def _copy_atomic(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / (".%s.%s.tmp" % (destination.name, uuid.uuid4().hex))
    try:
        with source.open("rb") as incoming, temporary.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        os.replace(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _transient_download(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or 500 <= exc.code <= 599
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead))


def _download_retry_delay(exc: Exception, attempt: int) -> float:
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
        raw = exc.headers.get("Retry-After")
        if raw:
            try:
                delay = float(raw)
            except ValueError:
                try:
                    delay = parsedate_to_datetime(raw).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    delay = float("nan")
            if math.isfinite(delay) and delay >= 0:
                return min(delay, 60.0)  # ADR 0006's cap for this Skill.
    return float(2 ** (attempt - 1))


def download_video(
    url: str,
    destination: Path,
    *,
    opener: Callable = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / (".%s.%s.download" % (destination.name, uuid.uuid4().hex))
    last_error: Exception | None = None
    try:
        for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with opener(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
                    content_type = response.headers.get_content_type()
                    if content_type.startswith("text/") or content_type in {
                        "application/json",
                        "text/html",
                    }:
                        raise MediaError(
                            "URL returned %s, not a directly downloadable video"
                            % content_type
                        )
                    raw_length = response.headers.get("Content-Length")
                    try:
                        expected_size = int(raw_length) if raw_length is not None else None
                    except ValueError as exc:
                        raise MediaError("download response has an invalid Content-Length") from exc
                    if expected_size is not None and expected_size < 0:
                        raise MediaError("download response has a negative Content-Length")
                    received_size = 0
                    with temporary.open("xb") as output:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            output.write(chunk)
                            received_size += len(chunk)
                        if expected_size is not None and received_size != expected_size:
                            raise IncompleteDownload("incomplete response body")
                        output.flush()
                        os.fsync(output.fileno())
                if temporary.stat().st_size == 0:
                    raise MediaError("downloaded video is empty")
                os.replace(temporary, destination)
                return
            except MediaError:
                raise
            except Exception as exc:
                last_error = exc
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                if not _transient_download(exc) or attempt == DOWNLOAD_ATTEMPTS:
                    break
                wait = _download_retry_delay(exc, attempt)
                print("video download attempt %d/%d failed (%s); retry in %.1fs"
                      % (attempt, DOWNLOAD_ATTEMPTS, type(exc).__name__, wait), file=sys.stderr)
                sleep(wait)
        reason = "incomplete response body" if isinstance(last_error, (IncompleteDownload, http.client.IncompleteRead)) else (
            "HTTP %d" % last_error.code if isinstance(last_error, urllib.error.HTTPError) else type(last_error).__name__
        )
        raise MediaError("video download failed after %d attempt(s): %s" % (attempt, reason))
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def prepare_source(
    video: str,
    *,
    task_dir: Path,
    task_name: str,
    policy: paths.SourcePolicy,
) -> tuple[Path, dict]:
    filename = paths.source_filename(video)
    remote = paths.is_http_url(video)
    if policy.mode == "absolute":
        assert policy.directory is not None
        destination = policy.directory / task_name / filename
        managed = True
    elif policy.mode == "project" or remote:
        destination = task_dir / "source" / filename
        managed = True
    else:
        destination = Path(video).expanduser().resolve()
        managed = False
    if remote:
        download_video(video, destination)
    else:
        source = Path(video).expanduser().resolve()
        if not source.is_file():
            raise MediaError("local video does not exist: %s" % source)
        if managed:
            _copy_atomic(source, destination)
    digest, size = state.sha256_file(destination)
    return destination.resolve(), {
        "kind": "url" if remote else "local",
        "origin": "%s://%s" % (urllib.parse.urlsplit(video).scheme, urllib.parse.urlsplit(video).hostname)
        if remote else video,
        "origin_is_private": remote,
        "original_filename": filename,
        "managed": managed,
        "physical_path": str(destination.resolve()),
        "sha256": digest,
        "size_bytes": size,
    }


def verify_source(source_record: dict) -> Path:
    path = Path(source_record.get("physical_path", ""))
    if not path.is_file():
        raise MediaError("source video is missing: %s" % path)
    digest, size = state.sha256_file(path)
    if digest != source_record.get("sha256") or size != source_record.get("size_bytes"):
        raise MediaError("source video changed since the task was created")
    return path


def verify_audio(task_dir: Path, audio_record: dict) -> Path:
    relative = Path(audio_record.get("path", ""))
    path = (task_dir / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(task_dir.resolve()):
        raise MediaError("prepared audio path is outside the task directory")
    if not path.is_file():
        raise MediaError("prepared audio is missing; restore the original audio before resuming")
    digest, size = state.sha256_file(path)
    if digest != audio_record.get("sha256") or size != audio_record.get("size_bytes"):
        raise MediaError("prepared audio changed; restore the original audio before resuming")
    return path


def extract_audio(source: Path, destination: Path, ffmpeg_bin: str, *, ffprobe_bin: str = "ffprobe", source_record: dict | None = None) -> dict:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / (".%s.%s.mp3" % (destination.name, uuid.uuid4().hex))
    streams = (source_record or {}).get("streams", [])
    audio_stream: dict = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
    if source_record is not None and not audio_stream:
        raise MediaError("video has no audio track; provide a timestamped transcript")
    # Keep the first audio track and its offset on the source video timeline.
    video_start = float((source_record or {}).get("format", {}).get("start_time", 0) or 0)
    offset_ms = round((float(audio_stream.get("start_time", video_start) or 0) - video_start) * 1000)
    try:
        _run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "24000",
                "-c:a",
                "libmp3lame",
                "-b:a", "64k",
                str(temporary),
            ],
            timeout=1800,
            operation="audio extraction",
        )
        os.replace(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    digest, size = state.sha256_file(destination)
    audio_probe = json.loads(_run([ffprobe_bin, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(destination)], timeout=120, operation="ffprobe extracted audio").stdout)
    audio_duration_ms = round(float(audio_probe["format"]["duration"]) * 1000)
    if len(audio_probe.get("streams", [])) != 1 or audio_probe["streams"][0].get("codec_type") != "audio" or audio_duration_ms <= 0:
        raise MediaError("extracted audio is not a complete decodable audio-only file")
    return {"path": str(destination), "sha256": digest, "size_bytes": size,
            "codec": "mp3", "sample_rate": 24000, "channels": 1, "bitrate": 64000,
            "track_index": audio_stream.get("index", 0), "time_offset_ms": offset_ms,
            "duration_ms": audio_duration_ms, "encoded_start_time": audio_probe["streams"][0].get("start_time"),
            "source_duration_ms": (source_record or {}).get("duration_ms")}


def parse_timecode(value: str | int) -> int:
    if isinstance(value, int):
        if value < 0:
            raise MediaError("time must not be negative")
        return value
    text = str(value).strip()
    match = re.fullmatch(r"(?:(\d+):)?([0-5]?\d):([0-5]?\d)(?:[.,](\d{1,3}))?", text)
    if not match:
        raise MediaError("invalid timecode: %s" % value)
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    fraction = (match.group(4) or "").ljust(3, "0")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(fraction or 0)


def format_timecode(milliseconds: int) -> str:
    value = max(0, int(milliseconds))
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return "%02d:%02d:%02d.%03d" % (hours, minutes, seconds, millis)


FRAME_INDEX_RELATIVE = Path(".state") / "frame-index.json"
ILLUSTRATIONS_THUMB_WIDTH = 480
ILLUSTRATIONS_THUMB_HEIGHT = 270
_FRAME_INDEX_CACHE: dict[tuple[str, int, int, str], tuple[float, tuple[int, ...], str]] = {}


def clear_frame_index_cache() -> None:
    _FRAME_INDEX_CACHE.clear()


def frame_index_path(task_dir: Path | None) -> Path | None:
    return task_dir / FRAME_INDEX_RELATIVE if task_dir is not None else None


def _build_frame_index_packets(path: str, ffprobe_bin: str) -> tuple[float, tuple[int, ...]] | None:
    result = _run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_packets",
            "-show_entries",
            "format=start_time:packet=pts_time",
            "-of",
            "json",
            path,
        ],
        timeout=600,
        operation="packet frame index",
    )
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    packets = document.get("packets") if isinstance(document, dict) else None
    if not isinstance(packets, list) or not packets:
        return None
    origin = float(document.get("format", {}).get("start_time", 0) or 0)
    raw_values: set[int] = set()
    for packet in packets:
        if not isinstance(packet, dict):
            return None
        pts_raw = packet.get("pts_time")
        if pts_raw is None:
            return None
        try:
            pts_float = float(pts_raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(pts_float):
            return None
        value = round((pts_float - origin) * 1000)
        if value >= 0:
            raw_values.add(value)
    if not raw_values:
        return None
    return origin, tuple(sorted(raw_values))


def _build_frame_index_frames(path: str, ffprobe_bin: str) -> tuple[float, tuple[int, ...]]:
    # Index actual decoded frames. A short seek window may end before the
    # requested frame on a long GOP and must never be used as a PTS authority.
    result = _run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "format=start_time:frame=best_effort_timestamp_time",
            "-of",
            "json",
            path,
        ],
        timeout=1800,
        operation="decoded frame index",
    )
    document = json.loads(result.stdout)
    origin = float(document.get("format", {}).get("start_time", 0) or 0)
    values = sorted({round((float(f["best_effort_timestamp_time"]) - origin) * 1000)
                     for f in document.get("frames", []) if f.get("best_effort_timestamp_time") is not None})
    values = [v for v in values if v >= 0]
    if not values:
        raise MediaError("ffprobe returned no decoded video timestamps")
    return origin, tuple(values)


def _read_persisted_frame_index(
    cache_path: Path,
    *,
    size_bytes: int,
    mtime_ns: int,
    source_sha256: str | None,
) -> tuple[float, tuple[int, ...], str] | None:
    if not cache_path.is_file():
        return None
    try:
        document = state.read_json(cache_path)
    except state.StateError:
        return None
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        return None
    method = document.get("index_method")
    if method not in {"packets", "frames"}:
        return None
    if document.get("source_size_bytes") != size_bytes:
        return None
    if source_sha256 is not None:
        if document.get("source_sha256") != source_sha256:
            return None
    elif document.get("source_mtime_ns") != mtime_ns:
        return None
    origin = document.get("origin")
    pts_ms = document.get("pts_ms")
    if not isinstance(origin, (int, float)) or not math.isfinite(float(origin)):
        return None
    if not isinstance(pts_ms, list) or not pts_ms:
        return None
    if not all(type(v) is int and v >= 0 for v in pts_ms):
        return None
    return float(origin), tuple(pts_ms), method


def _write_persisted_frame_index(
    cache_path: Path,
    *,
    origin: float,
    values: tuple[int, ...],
    index_method: str,
    size_bytes: int,
    mtime_ns: int,
    source_sha256: str | None,
) -> None:
    payload = {
        "schema_version": 1,
        "index_method": index_method,
        "source_size_bytes": size_bytes,
        "source_mtime_ns": mtime_ns,
        "source_sha256": source_sha256,
        "origin": origin,
        "pts_ms": list(values),
    }
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    state.atomic_write_bytes(cache_path, encoded, mode=0o600)


def _load_frame_index(
    source: Path,
    ffprobe_bin: str,
    *,
    cache_path: Path | None = None,
    source_sha256: str | None = None,
    force_decoded: bool = False,
) -> tuple[float, tuple[int, ...], str]:
    resolved = source.resolve()
    info = resolved.stat()
    key = (str(resolved), info.st_size, info.st_mtime_ns, ffprobe_bin)
    cached = _FRAME_INDEX_CACHE.get(key)
    if cached is not None and (not force_decoded or cached[2] == "frames"):
        if cache_path is not None and not cache_path.is_file():
            _write_persisted_frame_index(
                cache_path,
                origin=cached[0],
                values=cached[1],
                index_method=cached[2],
                size_bytes=info.st_size,
                mtime_ns=info.st_mtime_ns,
                source_sha256=source_sha256,
            )
        return cached
    if not force_decoded and cache_path is not None:
        persisted = _read_persisted_frame_index(
            cache_path,
            size_bytes=info.st_size,
            mtime_ns=info.st_mtime_ns,
            source_sha256=source_sha256,
        )
        if persisted is not None:
            _FRAME_INDEX_CACHE[key] = persisted
            return persisted
    if not force_decoded:
        packet_index = _build_frame_index_packets(str(resolved), ffprobe_bin)
        if packet_index is not None:
            origin, values = packet_index
            method = "packets"
        else:
            origin, values = _build_frame_index_frames(str(resolved), ffprobe_bin)
            method = "frames"
    else:
        origin, values = _build_frame_index_frames(str(resolved), ffprobe_bin)
        method = "frames"
    entry = (origin, values, method)
    _FRAME_INDEX_CACHE[key] = entry
    if cache_path is not None:
        _write_persisted_frame_index(
            cache_path,
            origin=origin,
            values=values,
            index_method=method,
            size_bytes=info.st_size,
            mtime_ns=info.st_mtime_ns,
            source_sha256=source_sha256,
        )
    return entry


def frame_index(
    source: Path,
    ffprobe_bin: str,
    *,
    cache_path: Path | None = None,
    source_sha256: str | None = None,
    force_decoded: bool = False,
) -> tuple[float, tuple[int, ...]]:
    origin, values, _ = _load_frame_index(
        source,
        ffprobe_bin,
        cache_path=cache_path,
        source_sha256=source_sha256,
        force_decoded=force_decoded,
    )
    return origin, values


def frame_index_method(
    source: Path,
    ffprobe_bin: str,
    *,
    cache_path: Path | None = None,
    source_sha256: str | None = None,
) -> str:
    _, _, method = _load_frame_index(
        source,
        ffprobe_bin,
        cache_path=cache_path,
        source_sha256=source_sha256,
    )
    return method


def nearest_frame_pts(
    source: Path,
    target_ms: int,
    ffprobe_bin: str,
    *,
    cache_path: Path | None = None,
    source_sha256: str | None = None,
    force_decoded: bool = False,
) -> int:
    _, values = frame_index(
        source,
        ffprobe_bin,
        cache_path=cache_path,
        source_sha256=source_sha256,
        force_decoded=force_decoded,
    )
    position = bisect_left(values, max(0, target_ms))
    return values[min(position, len(values) - 1)]


def _extract_verified_png(
    source: Path,
    *,
    actual_ms: int,
    origin: float,
    destination: Path,
    ffmpeg_bin: str,
    crop: tuple[int, int, int, int] | None,
) -> bool:
    output_dir = destination.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    filters = []
    if crop is not None:
        x, y, width, height = crop
        filters.append("crop=%d:%d:%d:%d" % (width, height, x, y))
    command = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
        "-copyts",
        "-ss",
        "%.6f" % (max(0, actual_ms - 1) / 1000.0),
        "-i",
        str(source),
        "-frames:v",
        "1",
    ]
    # Millisecond rounding can otherwise seek past a 29.97 fps frame.
    filters.insert(0, "select='gte(t,%.9f)'" % (origin + (actual_ms - 0.5) / 1000))
    filters.append("showinfo")
    temporary = output_dir / ("." + uuid.uuid4().hex + ".png")
    command.extend(["-vf", ",".join(filters), "-fps_mode", "passthrough", "-update", "1", str(temporary)])
    try:
        result = _run(command, timeout=180, operation="frame extraction")
        match = re.search(r"n:\s*0\s+pts:\s*-?\d+\s+pts_time:([-0-9.]+)", result.stderr.decode("utf-8", "replace"))
        decoded_ms = round((float(match.group(1)) - origin) * 1000) if match else None
        if decoded_ms is None or abs(decoded_ms - actual_ms) > 1 or not temporary.is_file():
            return False
        os.replace(temporary, destination)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def extract_frame(
    source: Path,
    *,
    requested_ms: int,
    output_dir: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    crop: tuple[int, int, int, int] | None = None,
    task_dir: Path | None = None,
    source_sha256: str | None = None,
) -> dict:
    cache_path = frame_index_path(task_dir)
    suffix = "-crop-%d-%d-%d-%d" % crop if crop is not None else ""
    for attempt_decoded in (False, True):
        origin, values, method = _load_frame_index(
            source,
            ffprobe_bin,
            cache_path=cache_path,
            source_sha256=source_sha256,
            force_decoded=attempt_decoded,
        )
        position = bisect_left(values, max(0, requested_ms))
        actual_ms = values[min(position, len(values) - 1)]
        frame_id = "frame-%012d%s" % (actual_ms, suffix)
        destination = output_dir / (frame_id + ".png")
        if destination.exists():
            break
        if _extract_verified_png(
            source,
            actual_ms=actual_ms,
            origin=origin,
            destination=destination,
            ffmpeg_bin=ffmpeg_bin,
            crop=crop,
        ):
            break
        if attempt_decoded or method == "frames":
            raise MediaError("decoded image PTS does not match the frame index; no frame published")
    digest, size = state.sha256_file(destination)
    return {
        "frame_id": frame_id,
        "requested_ms": requested_ms,
        "pts_ms": actual_ms,
        "source_pts_ms": round(origin * 1000) + actual_ms,
        "pts_verified": True,
        "timestamp": format_timecode(actual_ms),
        "path": str(destination),
        "sha256": digest,
        "size_bytes": size,
        "crop": list(crop) if crop is not None else None,
    }


SCENE_PTS = re.compile(r"pts_time:([0-9.]+)")


def blur_score(path: Path, ffmpeg_bin: str, crop: tuple[int, int, int, int] | None = None) -> float:
    filters = []
    if crop:
        x, y, width, height = crop
        filters.append("crop=%d:%d:%d:%d" % (width, height, x, y))
    filters.append("blurdetect")
    result = _run([ffmpeg_bin, "-nostdin", "-hide_banner", "-i", str(path), "-vf", ",".join(filters),
                   "-an", "-f", "null", "-"], timeout=120, operation="FFmpeg blurdetect")
    match = re.search(r"blur mean:\s*([0-9.]+)", result.stderr.decode("utf-8", "replace"))
    if not match or not math.isfinite(float(match.group(1))):
        raise MediaError("blurdetect returned no finite score; inspect the original with the selected vision route")
    return float(match.group(1))


def local_change_candidates(source: Path, *, start_ms: int, end_ms: int, ffmpeg_bin: str,
                            threshold: float = 0.045) -> list[dict]:
    """A calibrated screening signal, not a semantic fast/slow classifier.

    At 2 Hz compare a 4x4 grid of normalized grayscale differences. Local UI
    changes can cross a tile threshold while whole-scene scores remain small.
    Events shorter than the analysis interval can still be missed.
    """
    from PIL import Image, ImageChops, ImageStat
    duration = (end_ms - start_ms) / 1000
    result = _run([ffmpeg_bin, "-nostdin", "-hide_banner", "-ss", str(start_ms / 1000),
                   "-t", str(duration), "-i", str(source), "-vf", "select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.5)',scale=160:96,format=gray,showinfo",
                   "-an", "-fps_mode", "vfr", "-f", "rawvideo", "-"], timeout=max(180, duration * 4), operation="local change screening")
    timestamps = [start_ms + round(float(m.group(1)) * 1000) for m in SCENE_PTS.finditer(result.stderr.decode("utf-8", "replace"))]
    frame_size = 160 * 96
    count = len(result.stdout) // frame_size
    if count != len(timestamps):
        raise MediaError("local change frames and PTS disagree")
    previous = None
    candidates = []
    for index, pts in enumerate(timestamps):
        current = Image.frombytes("L", (160, 96), result.stdout[index * frame_size:(index + 1) * frame_size])
        if previous is not None:
            delta = ImageChops.difference(previous, current)
            score = max(ImageStat.Stat(delta.crop((x, y, x + 40, y + 24))).mean[0] / 255
                        for y in range(0, 96, 24) for x in range(0, 160, 40))
            if score >= threshold and start_ms <= pts < end_ms:
                candidates.append({"requested_ms": pts, "score": round(score, 6), "threshold": threshold,
                                   "signal": "local_region_change", "analysis_interval_ms": 500})
        previous = current
    return candidates


def scene_candidates(
    source: Path,
    *,
    start_ms: int,
    end_ms: int,
    ffmpeg_bin: str,
    threshold: float = 0.30,
) -> list[int]:
    duration = max(0.001, (end_ms - start_ms) / 1000.0)
    command = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-ss",
        "%.6f" % (start_ms / 1000.0),
        "-t",
        "%.6f" % duration,
        "-i",
        str(source),
        "-vf",
        "select='gt(scene,%.4f)',showinfo" % threshold,
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=max(180, int(duration * 4)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaError("scene detection failed: %s" % exc) from exc
    if result.returncode != 0:
        raise MediaError(
            "scene detection failed: %s"
            % result.stderr.decode("utf-8", "replace")[-2000:].strip()
        )
    candidates = []
    for match in SCENE_PTS.finditer(result.stderr.decode("utf-8", "replace")):
        value = start_ms + int(round(float(match.group(1)) * 1000))
        if start_ms <= value < end_ms:
            candidates.append(value)
    return sorted(set(candidates))


def _dhash64(image) -> int:
    from PIL import Image

    small = image.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[base + col] > pixels[base + col + 1] else 0)
    return bits


def _tile_diff_summary(previous_gray, current_gray, *, threshold: float) -> tuple[int, float, float]:
    from PIL import ImageChops, ImageStat

    delta = ImageChops.difference(previous_gray, current_gray)
    scores = [
        ImageStat.Stat(delta.crop((x, y, x + 40, y + 24))).mean[0] / 255.0
        for y in range(0, 96, 24)
        for x in range(0, 160, 40)
    ]
    changed_tiles = sum(1 for score in scores if score >= threshold)
    ordered = sorted(scores, reverse=True)
    return changed_tiles, ordered[0], ordered[1]


def _read_exact(stream, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        piece = stream.read(remaining)
        if not piece:
            break
        chunks.append(piece)
        remaining -= len(piece)
    return b"".join(chunks)


def scan_illustrations_candidates(
    source: Path,
    *,
    start_ms: int,
    end_ms: int,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    task_dir: Path | None = None,
    source_sha256: str | None = None,
    scan_interval_s: float | None = None,
    dhash_threshold: int = 8,
    tile_threshold: float = 0.06,
    min_changed_tiles: int = 2,
    fallback_interval_ms: int = 60_000,
    max_candidates: int = 36,
) -> tuple[list[tuple[dict, PILImage.Image]], dict]:
    """Single-pass lightweight thumbnail scan with perceptual deduplication for illustrations mode."""
    from PIL import Image

    duration_ms = max(1, end_ms - start_ms)
    step = scan_interval_s if scan_interval_s is not None else (2.0 if duration_ms >= 30_000 else 0.5)
    duration_s = max(0.001, duration_ms / 1000.0)
    cache_path = frame_index_path(task_dir)
    origin, indexed_pts = frame_index(source, ffprobe_bin, cache_path=cache_path, source_sha256=source_sha256)
    command = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-ss",
        "%.6f" % (start_ms / 1000.0),
        "-t",
        "%.6f" % duration_s,
        "-i",
        str(source),
        "-vf",
        (
            "select='isnan(prev_selected_t)+gte(t-prev_selected_t,%.3f)',"
            "scale=%d:%d:force_original_aspect_ratio=decrease,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,"
            "showinfo"
        )
        % (step, ILLUSTRATIONS_THUMB_WIDTH, ILLUSTRATIONS_THUMB_HEIGHT, ILLUSTRATIONS_THUMB_WIDTH, ILLUSTRATIONS_THUMB_HEIGHT),
        "-an",
        "-fps_mode",
        "vfr",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    frame_bytes = ILLUSTRATIONS_THUMB_WIDTH * ILLUSTRATIONS_THUMB_HEIGHT * 3
    timeout_s = max(180.0, duration_s * 4.0)
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise MediaError("%s is unavailable. Run: brew install ffmpeg" % ffmpeg_bin) from exc
    stderr_chunks: list[bytes] = []

    def _drain_stderr() -> None:
        assert process.stderr is not None
        while True:
            chunk = process.stderr.read(65536)
            if not chunk:
                break
            stderr_chunks.append(chunk)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()
    raw_images: list[Image.Image] = []
    deadline = time.monotonic() + timeout_s
    try:
        assert process.stdout is not None
        while True:
            if time.monotonic() > deadline:
                process.kill()
                raise MediaError("illustrations thumbnail scan exceeded %.0f seconds" % timeout_s)
            buf = _read_exact(process.stdout, frame_bytes)
            if not buf:
                break
            if len(buf) < frame_bytes:
                raise MediaError("illustrations thumbnail scan returned a truncated video frame")
            raw_images.append(Image.frombytes("RGB", (ILLUSTRATIONS_THUMB_WIDTH, ILLUSTRATIONS_THUMB_HEIGHT), buf))
        remaining_timeout = max(5.0, deadline - time.monotonic())
        returncode = process.wait(timeout=remaining_timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        raise MediaError("illustrations thumbnail scan exceeded %.0f seconds" % timeout_s) from exc
    finally:
        stderr_thread.join(timeout=5)
    stderr_text = b"".join(stderr_chunks).decode("utf-8", "replace")
    if returncode != 0:
        raise MediaError("illustrations thumbnail scan failed: %s" % stderr_text[-2000:].strip())
    raw_timestamps = [start_ms + round(float(m.group(1)) * 1000) for m in SCENE_PTS.finditer(stderr_text)]
    if len(raw_timestamps) != len(raw_images):
        raise MediaError("illustrations thumbnail frames and PTS disagree")
    kept: list[tuple[dict, Image.Image, float]] = []
    last_hash: int | None = None
    last_gray: Image.Image | None = None
    last_pts: int | None = None
    seen_pts: set[int] = set()
    origin_ms = round(origin * 1000)
    for raw_pts, image in zip(raw_timestamps, raw_images):
        position = bisect_left(indexed_pts, max(0, raw_pts))
        actual_ms = indexed_pts[min(position, len(indexed_pts) - 1)]
        if actual_ms < start_ms or actual_ms >= end_ms:
            if actual_ms >= end_ms and not kept:
                start_pos = bisect_left(indexed_pts, max(0, start_ms))
                actual_ms = indexed_pts[min(start_pos, len(indexed_pts) - 1)]
            else:
                continue
        if actual_ms in seen_pts:
            continue
        current_hash = _dhash64(image)
        current_gray = image.convert("L").resize((160, 96), Image.Resampling.BILINEAR)
        reasons: list[str] = []
        dhash_dist = 0
        changed_tiles = 0
        max_tile = 0.0
        second_tile = 0.0
        change_score = 0.0
        if last_hash is None or last_gray is None or last_pts is None:
            reasons.append("batch_start")
            change_score = 100.0
        else:
            dhash_dist = (current_hash ^ last_hash).bit_count()
            changed_tiles, max_tile, second_tile = _tile_diff_summary(
                last_gray, current_gray, threshold=tile_threshold
            )
            if dhash_dist >= dhash_threshold:
                reasons.append("visual_change")
            if changed_tiles >= min_changed_tiles or max_tile >= 0.18:
                reasons.append("slide_content_change")
            if not reasons and (actual_ms - last_pts) >= fallback_interval_ms:
                reasons.append("periodic_anchor")
            change_score = (dhash_dist / 64.0) + second_tile * 2.0 + (0.05 if "periodic_anchor" in reasons else 0.0)
        if not reasons:
            continue
        seen_pts.add(actual_ms)
        last_hash = current_hash
        last_gray = current_gray
        last_pts = actual_ms
        candidate = {
            "frame_id": "frame-%012d" % actual_ms,
            "requested_ms": raw_pts,
            "pts_ms": actual_ms,
            "source_pts_ms": origin_ms + actual_ms,
            "timestamp": format_timecode(actual_ms),
            "candidate_reasons": reasons,
            "change_metrics": {
                "dhash_distance": dhash_dist,
                "changed_tiles": changed_tiles,
                "max_tile_diff": round(max_tile, 6),
                "second_tile_diff": round(second_tile, 6),
            },
        }
        kept.append((candidate, image, change_score))
    if not kept:
        # Guarantee at least one candidate if the batch window is shorter than one frame interval.
        start_pos = bisect_left(indexed_pts, max(0, start_ms))
        actual_ms = indexed_pts[min(start_pos, len(indexed_pts) - 1)]
        fallback_image = raw_images[0] if raw_images else Image.new("RGB", (ILLUSTRATIONS_THUMB_WIDTH, ILLUSTRATIONS_THUMB_HEIGHT), "black")
        kept.append((
            {
                "frame_id": "frame-%012d" % actual_ms,
                "requested_ms": start_ms,
                "pts_ms": actual_ms,
                "source_pts_ms": origin_ms + actual_ms,
                "timestamp": format_timecode(actual_ms),
                "candidate_reasons": ["batch_start"],
                "change_metrics": {"dhash_distance": 0, "changed_tiles": 0, "max_tile_diff": 0.0, "second_tile_diff": 0.0},
            },
            fallback_image,
            100.0,
        ))
    deduped_before_cap = len(kept)
    if len(kept) > max_candidates and max_candidates >= 2:
        middle = list(enumerate(kept[1:-1], start=1))
        chosen_indices = {0, len(kept) - 1}
        middle.sort(key=lambda item: (-item[1][2], item[0]))
        for idx, _ in middle[: max_candidates - 2]:
            chosen_indices.add(idx)
        kept = [kept[idx] for idx in sorted(chosen_indices)]
    detector_info = {
        "scan_interval_s": step,
        "dhash_threshold": dhash_threshold,
        "tile_threshold": tile_threshold,
        "min_changed_tiles": min_changed_tiles,
        "fallback_interval_ms": fallback_interval_ms,
        "max_candidates": max_candidates,
        "raw_sampled_count": len(raw_images),
        "deduped_count": deduped_before_cap,
        "kept_count": len(kept),
        **({"capped_from": deduped_before_cap} if deduped_before_cap > len(kept) else {}),
        "note": "illustrations light screening with perceptual deduplication; originals extracted on demand for shortlisted candidates only",
    }
    return [(record, img) for record, img, _ in kept], detector_info
