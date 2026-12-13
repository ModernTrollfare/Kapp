"""Best-effort lyrics lookup providers."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import html
import json
import re
import time
import unicodedata
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


LRCLIB_BASE_URL = "https://lrclib.net"
LRCLIB_USER_AGENT = "karaoke-app/0.1"
CAPTION_USER_AGENT = "karaoke-app/0.1"
PREFERRED_CAPTION_LANGUAGES = ("yue-HK", "zh-HK", "zh-Hant", "zh-TW", "zh", "en")
PREFERRED_CAPTION_EXTENSIONS = ("vtt", "srt", "json3", "ttml", "srv3", "srv2", "srv1")


@dataclass(frozen=True)
class LyricsResult:
    status: str = "not_found"
    source: str = "lrclib"
    track_name: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration: float | None = None
    synced_lyrics: str | None = None
    plain_lyrics: str | None = None
    match_id: int | None = None
    lookup_latency_ms: float = 0.0
    cached_latency_ms: float | None = None
    search_latency_ms: float | None = None
    error: str | None = None

    def summary(self, include_text: bool = True) -> dict[str, Any]:
        data = asdict(self)
        data["has_synced_lyrics"] = bool(self.synced_lyrics)
        data["has_plain_lyrics"] = bool(self.plain_lyrics)
        if not include_text:
            data.pop("synced_lyrics", None)
            data.pop("plain_lyrics", None)
        return data


def fetch_lrclib_lyrics(
    *,
    track_name: str | None,
    artist_name: str | None,
    album_name: str | None = None,
    duration: float | None = None,
    cached_timeout_seconds: float = 1.5,
    search_timeout_seconds: float = 3.0,
) -> LyricsResult:
    """Fetch synced lyrics from LRCLIB with a low-latency cache-first policy."""

    started = time.perf_counter()
    normalized_track = normalize_query_text(track_name)
    normalized_artist = normalize_query_text(artist_name)
    normalized_album = normalize_query_text(album_name)
    rounded_duration = int(round(duration)) if duration else None
    if not normalized_track:
        return LyricsResult(status="not_found", error="Missing track name.")

    try:
        cached_started = time.perf_counter()
        cached = request_lrclib(
            "/api/get-cached",
            build_exact_params(normalized_track, normalized_artist, normalized_album, rounded_duration),
            timeout_seconds=cached_timeout_seconds,
        )
        cached_ms = elapsed_ms(cached_started)
        if isinstance(cached, dict):
            accepted = lyrics_from_lrclib_item(
                cached,
                status="found",
                lookup_latency_ms=elapsed_ms(started),
                cached_latency_ms=cached_ms,
            )
            if accepted.synced_lyrics:
                return accepted
    except LyricsNotFoundError:
        cached_ms = elapsed_ms(cached_started)
    except Exception as exc:  # noqa: BLE001 - fallback to search if budget remains.
        cached_ms = elapsed_ms(cached_started)
        cached_error = str(exc)
    else:
        cached_error = None

    try:
        search_started = time.perf_counter()
        items = request_lrclib(
            "/api/search",
            build_search_params(normalized_track, normalized_artist),
            timeout_seconds=search_timeout_seconds,
        )
        search_ms = elapsed_ms(search_started)
        best = choose_best_lrclib_match(items, normalized_track, normalized_artist, rounded_duration)
        if best is not None:
            return lyrics_from_lrclib_item(
                best,
                status="found",
                lookup_latency_ms=elapsed_ms(started),
                cached_latency_ms=cached_ms,
                search_latency_ms=search_ms,
            )
        return LyricsResult(
            status="not_found",
            track_name=normalized_track,
            artist_name=normalized_artist,
            album_name=normalized_album,
            duration=duration,
            lookup_latency_ms=elapsed_ms(started),
            cached_latency_ms=cached_ms,
            search_latency_ms=search_ms,
        )
    except Exception as exc:  # noqa: BLE001 - lyrics must never block playback.
        error = str(exc)
        if "cached_error" in locals() and cached_error:
            error = f"cached: {cached_error}; search: {error}"
        return LyricsResult(
            status="error",
            track_name=normalized_track,
            artist_name=normalized_artist,
            album_name=normalized_album,
            duration=duration,
            lookup_latency_ms=elapsed_ms(started),
            cached_latency_ms=cached_ms if "cached_ms" in locals() else None,
            error=error,
        )


def fetch_ytdlp_caption_lyrics(
    *,
    subtitles: Any,
    automatic_captions: Any | None = None,
    timeout_seconds: float = 2.5,
    preferred_languages: tuple[str, ...] = PREFERRED_CAPTION_LANGUAGES,
) -> LyricsResult:
    """Fetch a yt-dlp timed-text caption track and convert it to LRC."""

    started = time.perf_counter()
    track = choose_ytdlp_caption_track(subtitles, automatic_captions, preferred_languages)
    if track is None:
        return LyricsResult(
            status="not_found",
            source="youtube_captions",
            lookup_latency_ms=elapsed_ms(started),
            error="No supported caption track was found.",
        )

    try:
        payload = request_caption_text(track["url"], timeout_seconds=timeout_seconds)
        cues = parse_caption_payload(payload, track["ext"])
        if not cues:
            return LyricsResult(
                status="not_found",
                source=f"youtube_captions:{track['language']}",
                lookup_latency_ms=elapsed_ms(started),
                error="Caption track contained no timed text cues.",
            )
        synced_lyrics = caption_cues_to_lrc(cues)
        return LyricsResult(
            status="found",
            source=f"youtube_captions:{track['language']}",
            synced_lyrics=synced_lyrics,
            plain_lyrics="\n".join(cue["text"] for cue in cues),
            lookup_latency_ms=elapsed_ms(started),
        )
    except Exception as exc:  # noqa: BLE001 - lyrics must never block playback.
        return LyricsResult(
            status="error",
            source=f"youtube_captions:{track['language']}",
            lookup_latency_ms=elapsed_ms(started),
            error=str(exc),
        )


def choose_ytdlp_caption_track(
    subtitles: Any,
    automatic_captions: Any | None = None,
    preferred_languages: tuple[str, ...] = PREFERRED_CAPTION_LANGUAGES,
) -> dict[str, str] | None:
    manual = normalize_ytdlp_caption_map(subtitles)
    automatic = normalize_ytdlp_caption_map(automatic_captions)
    for caption_map in (manual, automatic):
        track = choose_caption_track_from_map(caption_map, preferred_languages)
        if track is not None:
            return track
    return None


def choose_caption_track_from_map(
    caption_map: dict[str, list[dict[str, Any]]],
    preferred_languages: tuple[str, ...],
) -> dict[str, str] | None:
    if not caption_map:
        return None
    language_order = [language for language in preferred_languages if language in caption_map]
    language_order.extend(language for language in caption_map if language not in language_order)
    for language in language_order:
        if language == "live_chat":
            continue
        formats = caption_map.get(language) or []
        track = choose_caption_format(language, formats)
        if track is not None:
            return track
    return None


def choose_caption_format(language: str, formats: list[dict[str, Any]]) -> dict[str, str] | None:
    candidates = []
    for item in formats:
        if not isinstance(item, dict):
            continue
        url = string_or_none(item.get("url"))
        ext = string_or_none(item.get("ext"))
        if not url or not ext:
            continue
        ext = ext.lower()
        if ext not in PREFERRED_CAPTION_EXTENSIONS:
            continue
        candidates.append((PREFERRED_CAPTION_EXTENSIONS.index(ext), ext, url))
    if not candidates:
        return None
    _, ext, url = min(candidates, key=lambda value: value[0])
    return {"language": language, "ext": ext, "url": url}


def normalize_ytdlp_caption_map(value: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, list[dict[str, Any]]] = {}
    for language, formats in value.items():
        if language == "live_chat" or not isinstance(formats, list):
            continue
        normalized[str(language)] = [item for item in formats if isinstance(item, dict)]
    return normalized


def request_caption_text(url: str, timeout_seconds: float) -> str:
    request = Request(url, headers={"User-Agent": CAPTION_USER_AGENT})
    with urlopen(request, timeout=timeout_seconds) as response:
        payload = response.read()
    return payload.decode("utf-8", errors="replace")


def parse_caption_payload(payload: str, extension: str) -> list[dict[str, Any]]:
    extension = extension.lower()
    if extension in ("vtt", "srt"):
        return parse_vtt_or_srt_cues(payload)
    if extension == "json3":
        return parse_json3_cues(payload)
    if extension in ("ttml", "srv1", "srv2", "srv3"):
        return parse_ttml_cues(payload)
    return []


def parse_vtt_or_srt_cues(payload: str) -> list[dict[str, Any]]:
    lines = payload.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line or line == "WEBVTT" or line.startswith(("NOTE", "STYLE", "REGION")):
            index += 1
            continue
        if "-->" not in line and index + 1 < len(lines) and "-->" in lines[index + 1]:
            index += 1
            line = lines[index].strip()
        if "-->" not in line:
            index += 1
            continue
        start_text = line.split("-->", 1)[0].strip()
        start_seconds = parse_caption_timestamp(start_text)
        index += 1
        text_lines = []
        while index < len(lines) and lines[index].strip():
            text_lines.append(lines[index].strip())
            index += 1
        text = clean_caption_text(" ".join(text_lines))
        if start_seconds is not None and text:
            cues.append({"start": start_seconds, "text": text})
        index += 1
    return cues


def parse_json3_cues(payload: str) -> list[dict[str, Any]]:
    data = json.loads(payload)
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []
    cues: list[dict[str, Any]] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        start_ms = float_or_none(event.get("tStartMs"))
        segments = event.get("segs")
        if start_ms is None or not isinstance(segments, list):
            continue
        text = "".join(str(segment.get("utf8") or "") for segment in segments if isinstance(segment, dict))
        text = clean_caption_text(text)
        if text:
            cues.append({"start": start_ms / 1000.0, "text": text})
    return cues


def parse_ttml_cues(payload: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    for match in re.finditer(r"<p\b([^>]*)>(.*?)</p>", payload, flags=re.IGNORECASE | re.DOTALL):
        attrs, raw_text = match.groups()
        begin = re.search(r'\bbegin=["\']([^"\']+)["\']', attrs)
        if begin is None:
            continue
        start_seconds = parse_caption_timestamp(begin.group(1))
        text = clean_caption_text(raw_text)
        if start_seconds is not None and text:
            cues.append({"start": start_seconds, "text": text})
    return cues


def parse_caption_timestamp(value: str) -> float | None:
    value = value.strip().split(" ", 1)[0].replace(",", ".")
    match = re.match(r"^(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?$", value)
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        fraction = (match.group(4) or "0").ljust(3, "0")[:3]
        return hours * 3600 + minutes * 60 + seconds + int(fraction) / 1000.0
    seconds_match = re.match(r"^(\d+(?:\.\d+)?)s$", value)
    if seconds_match:
        return float(seconds_match.group(1))
    millis_match = re.match(r"^(\d+)ms$", value)
    if millis_match:
        return int(millis_match.group(1)) / 1000.0
    return None


def clean_caption_text(value: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", value, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def caption_cues_to_lrc(cues: list[dict[str, Any]]) -> str:
    lines = []
    for cue in cues:
        start = max(0.0, float(cue["start"]))
        minutes = int(start // 60)
        seconds = int(start % 60)
        centiseconds = int(round((start - int(start)) * 100.0))
        if centiseconds >= 100:
            seconds += 1
            centiseconds -= 100
        if seconds >= 60:
            minutes += 1
            seconds -= 60
        lines.append(f"[{minutes:02d}:{seconds:02d}.{centiseconds:02d}]{cue['text']}")
    return "\n".join(lines)


class LyricsNotFoundError(RuntimeError):
    pass


def request_lrclib(path: str, params: dict[str, Any], timeout_seconds: float) -> Any:
    url = f"{LRCLIB_BASE_URL}{path}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": LRCLIB_USER_AGENT})
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = response.read()
    except HTTPError as exc:
        if exc.code == 404:
            raise LyricsNotFoundError("LRCLIB returned 404.") from exc
        raise
    except URLError:
        raise
    if not payload:
        raise LyricsNotFoundError("LRCLIB returned an empty response.")
    return json.loads(payload.decode("utf-8"))


def build_exact_params(
    track_name: str,
    artist_name: str | None,
    album_name: str | None,
    duration: int | None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"track_name": track_name}
    if artist_name:
        params["artist_name"] = artist_name
    if album_name:
        params["album_name"] = album_name
    if duration:
        params["duration"] = duration
    return params


def build_search_params(track_name: str, artist_name: str | None) -> dict[str, Any]:
    if artist_name:
        return {"track_name": track_name, "artist_name": artist_name}
    return {"q": track_name}


def lyrics_from_lrclib_item(
    item: dict[str, Any],
    *,
    status: str,
    lookup_latency_ms: float,
    cached_latency_ms: float | None = None,
    search_latency_ms: float | None = None,
) -> LyricsResult:
    return LyricsResult(
        status=status,
        track_name=string_or_none(item.get("trackName") or item.get("name")),
        artist_name=string_or_none(item.get("artistName")),
        album_name=string_or_none(item.get("albumName")),
        duration=float_or_none(item.get("duration")),
        synced_lyrics=string_or_none(item.get("syncedLyrics")),
        plain_lyrics=string_or_none(item.get("plainLyrics")),
        match_id=int_or_none(item.get("id")),
        lookup_latency_ms=lookup_latency_ms,
        cached_latency_ms=cached_latency_ms,
        search_latency_ms=search_latency_ms,
    )


def choose_best_lrclib_match(
    items: Any,
    track_name: str,
    artist_name: str | None,
    duration: int | None,
) -> dict[str, Any] | None:
    if not isinstance(items, list):
        return None
    scored = []
    for item in items:
        if not isinstance(item, dict) or not item.get("syncedLyrics"):
            continue
        item_track = normalize_query_text(item.get("trackName") or item.get("name"))
        item_artist = normalize_query_text(item.get("artistName"))
        title_score = token_overlap(track_name, item_track)
        artist_score = token_overlap(artist_name or "", item_artist or "") if artist_name else 0.5
        item_duration = int_or_none(item.get("duration"))
        duration_delta = abs(duration - item_duration) if duration and item_duration else 999
        if title_score < 0.55:
            continue
        if artist_name and artist_score < 0.35:
            continue
        if duration and duration_delta > 8:
            continue
        scored.append((title_score, artist_score, -duration_delta, item))
    if not scored:
        return None
    return max(scored, key=lambda value: value[:3])[3]


def normalize_query_text(value: Any) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"[\u2010-\u2015]", "-", text)
    text = re.sub(r"\s+", " ", text)
    text = text.replace("\uff0c", ",")
    text = text.strip(" \t\r\n-_,")
    return text or None


def token_overlap(left: str, right: str) -> float:
    left_tokens = set(re.findall(r"[\w]+", unicodedata.normalize("NFKC", left).lower()))
    right_tokens = set(re.findall(r"[\w]+", unicodedata.normalize("NFKC", right).lower()))
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def int_or_none(value: Any) -> int | None:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None
