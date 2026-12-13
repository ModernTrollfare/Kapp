"""Source resolution for remote media URLs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse


@dataclass(frozen=True)
class ResolvedMediaSource:
    original_url: str
    stream_url: str
    title: str | None
    performer: str | None
    thumbnail_url: str | None
    extractor: str | None
    duration: float | None
    format_id: str | None
    extension: str | None
    protocol: str | None
    http_headers: dict[str, str]


@dataclass(frozen=True)
class ResolvedAvMediaSource:
    original_url: str
    title: str | None
    performer: str | None
    thumbnail_url: str | None
    extractor: str | None
    duration: float | None
    audio: ResolvedMediaSource
    video: ResolvedMediaSource
    mux: ResolvedMediaSource | None
    http_headers: dict[str, str]
    subtitles: dict[str, Any]
    automatic_captions: dict[str, Any]


YOUTUBE_VIDEO_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
}

SEGMENTED_PROTOCOL_PREFIXES = (
    "dash",
    "f4m",
    "hds",
    "hls",
    "http_dash_segments",
    "ism",
    "m3u8",
    "mss",
)

SEGMENTED_FORMAT_FIELDS = (
    "manifest_url",
    "fragment_base_url",
    "fragments",
)

SEGMENTED_URL_SUFFIXES = (
    ".f4m",
    ".m3u",
    ".m3u8",
    ".mpd",
)


def canonicalize_media_url(url: str) -> str:
    """Strip non-video context from supported YouTube URLs."""

    value = str(url).strip()
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/", 1)[0]
        return canonical_youtube_watch_url(video_id)
    if host not in YOUTUBE_VIDEO_HOSTS:
        return value

    video_id = (parse_qs(parsed.query).get("v") or [""])[0]
    return canonical_youtube_watch_url(video_id)


def canonical_youtube_watch_url(video_id: str) -> str:
    value = str(video_id).strip()
    if not value or len(value) > 64 or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for character in value):
        raise ValueError("YouTube URLs must identify one video with a valid v parameter.")
    return f"https://www.youtube.com/watch?v={value}"


def resolve_media_url(url: str, yt_dlp_path: str | None = None) -> ResolvedMediaSource:
    """Resolve a remote media URL to a direct stream URL with yt-dlp."""

    yt_dlp = yt_dlp_path or shutil.which("yt-dlp")
    if yt_dlp is None:
        raise RuntimeError("yt-dlp was not found on PATH. Run through the audio-separator conda env.")

    command = [
        yt_dlp,
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        *extra_ytdlp_args(),
        "--format",
        "bestaudio/best",
        url,
    ]
    process = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8")
    if process.returncode != 0:
        stderr = process.stderr.strip()
        raise RuntimeError(f"yt-dlp failed to resolve URL: {stderr}")

    try:
        data = json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"yt-dlp returned invalid JSON: {exc}") from exc

    selected = choose_audio_format(data)
    stream_url = selected.get("url") or data.get("url")
    if not isinstance(stream_url, str) or not stream_url:
        raise RuntimeError("yt-dlp did not return a direct media stream URL.")

    return ResolvedMediaSource(
        original_url=url,
        stream_url=stream_url,
        title=string_or_none(data.get("title")),
        performer=extract_performer(data),
        thumbnail_url=extract_thumbnail_url(data),
        extractor=string_or_none(data.get("extractor")),
        duration=float_or_none(data.get("duration")),
        format_id=string_or_none(selected.get("format_id") or data.get("format_id")),
        extension=string_or_none(selected.get("ext") or data.get("ext")),
        protocol=string_or_none(selected.get("protocol") or data.get("protocol")),
        http_headers=normalize_headers(data.get("http_headers")),
    )


def resolve_av_media_url(
    url: str,
    yt_dlp_path: str | None = None,
    max_video_height: int = 1080,
) -> ResolvedAvMediaSource:
    """Resolve separate audio and TS-compatible video stream URLs."""

    data = load_ytdlp_json(url, yt_dlp_path)
    audio = choose_audio_format(data)
    video = choose_h264_video_format(data, max_height=max_video_height)
    mux = choose_h264_mux_format(data, max_height=max_video_height)
    headers = normalize_headers(data.get("http_headers"))
    return ResolvedAvMediaSource(
        original_url=url,
        title=string_or_none(data.get("title")),
        performer=extract_performer(data),
        thumbnail_url=extract_thumbnail_url(data),
        extractor=string_or_none(data.get("extractor")),
        duration=float_or_none(data.get("duration")),
        audio=media_source_from_format(url, data, audio, headers),
        video=media_source_from_format(url, data, video, headers),
        mux=media_source_from_format(url, data, mux, headers) if mux is not None else None,
        http_headers=headers,
        subtitles=normalize_caption_map(data.get("subtitles")),
        automatic_captions=normalize_caption_map(data.get("automatic_captions")),
    )


def load_ytdlp_json(url: str, yt_dlp_path: str | None = None, timeout_seconds: float | None = None) -> dict[str, Any]:
    yt_dlp = yt_dlp_path or shutil.which("yt-dlp")
    if yt_dlp is None:
        raise RuntimeError("yt-dlp was not found on PATH. Run through the audio-separator conda env.")

    command = [
        yt_dlp,
        "--dump-single-json",
        "--no-playlist",
        "--no-warnings",
        *extra_ytdlp_args(),
        url,
    ]
    try:
        process = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"yt-dlp timed out while resolving URL after {timeout_seconds:.1f}s") from exc
    if process.returncode != 0:
        stderr = process.stderr.strip()
        raise RuntimeError(f"yt-dlp failed to resolve URL: {stderr}")

    try:
        data = json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"yt-dlp returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("yt-dlp returned a non-object JSON payload.")
    return data


def media_source_from_format(
    original_url: str,
    data: dict[str, Any],
    selected: dict[str, Any],
    headers: dict[str, str],
) -> ResolvedMediaSource:
    stream_url = selected.get("url") or data.get("url")
    if not isinstance(stream_url, str) or not stream_url:
        raise RuntimeError("yt-dlp did not return a direct media stream URL.")
    stream_headers = headers | normalize_headers(selected.get("http_headers"))

    return ResolvedMediaSource(
        original_url=original_url,
        stream_url=stream_url,
        title=string_or_none(data.get("title")),
        performer=extract_performer(data),
        thumbnail_url=extract_thumbnail_url(data),
        extractor=string_or_none(data.get("extractor")),
        duration=float_or_none(data.get("duration")),
        format_id=string_or_none(selected.get("format_id") or data.get("format_id")),
        extension=string_or_none(selected.get("ext") or data.get("ext")),
        protocol=string_or_none(selected.get("protocol") or data.get("protocol")),
        http_headers=stream_headers,
    )


def choose_audio_format(data: dict[str, Any]) -> dict[str, Any]:
    formats = data.get("formats")
    if not isinstance(formats, list):
        if data.get("url") and not is_segmented_format(data):
            return data
        raise RuntimeError("yt-dlp did not return a non-segmented audio format.")

    usable: list[dict[str, Any]] = [
        item
        for item in formats
        if isinstance(item, dict) and item.get("url") and not is_segmented_format(item)
    ]
    audio_only = [
        item
        for item in usable
        if item.get("acodec") not in (None, "none") and item.get("vcodec") in (None, "none")
    ]
    candidates = audio_only or [item for item in usable if item.get("acodec") not in (None, "none")] or usable
    if not candidates:
        raise RuntimeError("yt-dlp did not return a non-segmented audio format.")

    return max(candidates, key=format_score)


def choose_h264_video_format(data: dict[str, Any], max_height: int = 1080) -> dict[str, Any]:
    formats = data.get("formats")
    if not isinstance(formats, list):
        raise RuntimeError("yt-dlp did not return format candidates for video selection.")

    candidates = []
    for item in formats:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        if is_segmented_format(item):
            continue
        if item.get("vcodec") in (None, "none") or item.get("acodec") not in (None, "none"):
            continue
        if item.get("ext") != "mp4":
            continue
        vcodec = str(item.get("vcodec", "")).lower()
        if not (vcodec.startswith("avc1") or vcodec.startswith("h264")):
            continue
        height = float_or_none(item.get("height")) or 0.0
        if height > max_height:
            continue
        candidates.append(item)

    if not candidates:
        raise RuntimeError(
            f"No non-segmented H.264 MP4 video-only format at or below {max_height}p was found for muxing."
        )

    return max(candidates, key=video_format_score)


def choose_h264_mux_format(data: dict[str, Any], max_height: int = 1080) -> dict[str, Any] | None:
    formats = data.get("formats")
    if not isinstance(formats, list):
        return None

    candidates = []
    for item in formats:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        if is_segmented_format(item):
            continue
        if item.get("vcodec") in (None, "none") or item.get("acodec") in (None, "none"):
            continue
        if item.get("ext") != "mp4":
            continue
        vcodec = str(item.get("vcodec", "")).lower()
        if not (vcodec.startswith("avc1") or vcodec.startswith("h264")):
            continue
        height = float_or_none(item.get("height")) or 0.0
        if height > max_height:
            continue
        candidates.append(item)

    if not candidates:
        return None
    return max(candidates, key=video_format_score)


def is_segmented_format(item: dict[str, Any]) -> bool:
    """Reject manifest- and fragment-backed formats from the linear pipe path."""

    protocol = str(item.get("protocol") or "").strip().lower()
    protocol_parts = protocol.replace(",", "+").split("+")
    if any(
        part.startswith(prefix)
        for part in protocol_parts
        for prefix in SEGMENTED_PROTOCOL_PREFIXES
    ):
        return True
    if any(bool(item.get(field)) for field in SEGMENTED_FORMAT_FIELDS):
        return True
    media_path = urlparse(str(item.get("url") or "")).path.lower()
    return media_path.endswith(SEGMENTED_URL_SUFFIXES)


def format_score(item: dict[str, Any]) -> tuple[float, float, float]:
    abr = float_or_none(item.get("abr")) or 0.0
    filesize = float_or_none(item.get("filesize") or item.get("filesize_approx")) or 0.0
    preference = float_or_none(item.get("preference")) or 0.0
    return (preference, abr, filesize)


def video_format_score(item: dict[str, Any]) -> tuple[float, float, float]:
    height = float_or_none(item.get("height")) or 0.0
    fps = float_or_none(item.get("fps")) or 0.0
    bitrate = float_or_none(item.get("vbr") or item.get("tbr")) or 0.0
    return (height, fps, bitrate)


def normalize_headers(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(header_value) for key, header_value in value.items()}


def extra_ytdlp_args() -> list[str]:
    raw = os.environ.get("KARAOKE_YTDLP_ARGS_JSON")
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"KARAOKE_YTDLP_ARGS_JSON is not valid JSON: {exc}") from exc
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuntimeError("KARAOKE_YTDLP_ARGS_JSON must be a JSON array of strings.")
    return value


def build_ytdlp_stdout_command(
    url: str,
    format_id: str,
    yt_dlp_path: str | None = None,
    use_ffmpeg_downloader: bool = False,
) -> list[str]:
    yt_dlp = yt_dlp_path or shutil.which("yt-dlp")
    if yt_dlp is None:
        raise RuntimeError("yt-dlp was not found on PATH. Run through the audio-separator conda env.")
    command = [
        yt_dlp,
        "--no-cache-dir",
        "--no-part",
        "--no-playlist",
        "--quiet",
        "--no-warnings",
        *extra_ytdlp_args(),
    ]
    if use_ffmpeg_downloader:
        command.extend(["--downloader", "ffmpeg"])
    command.extend(
        [
        "--format",
        format_id,
        "--output",
        "-",
        url,
        ]
    )
    return command


def normalize_caption_map(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def extract_performer(data: dict[str, Any]) -> str | None:
    for key in ("artist", "uploader", "channel", "creator"):
        value = string_or_none(data.get(key))
        if value:
            return value
    return None


def extract_thumbnail_url(data: dict[str, Any]) -> str | None:
    value = string_or_none(data.get("thumbnail"))
    if value:
        return value
    thumbnails = data.get("thumbnails")
    if not isinstance(thumbnails, list):
        return None
    for item in reversed(thumbnails):
        if isinstance(item, dict):
            value = string_or_none(item.get("url"))
            if value:
                return value
    return None


def string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
