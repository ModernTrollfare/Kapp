"""Portable user configuration loading, validation, and persistence."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from karaoke_app.processing import DEFAULT_VOCAL_REMOVAL_MODEL, VOCAL_REMOVAL_MODELS


SCHEMA_VERSION = 1
_BITRATE_PATTERN = re.compile(r"^[1-9][0-9]*[kKmM]$")
_SCHEMA: dict[str, Any] = {
    "schemaVersion": None,
    "inference": {
        "adaptiveEnabled": None,
        "maximumContextSeconds": None,
        "baselineWindowSeconds": None,
        "fixedOverlapSeconds": None,
        "provider": None,
        "warningThresholdMs": None,
        "failureThresholdMs": None,
    },
    "playback": {
        "audioMode": None,
        "frontendBufferSeconds": None,
        "vlcFullscreen": None,
        "randomPlayback": None,
        "lyricsEnabled": None,
    },
    "video": {
        "maximumHeight": None,
        "realtimeInput": None,
        "mediaInputMode": None,
    },
    "audio": {
        "vocalRemovalModel": None,
        "cleanedBitrate": None,
        "originalBitrate": None,
        "pipeLeadSeconds": None,
    },
    "streaming": {
        "inputQueueChunks": None,
        "outputQueueChunks": None,
        "audioPipeQueueChunks": None,
        "audioSourceQueueChunks": None,
        "ffmpegInputQueuePackets": None,
        "consumerTimeoutSeconds": None,
        "mediaStartTimeoutSeconds": None,
        "muxerShutdownTimeoutSeconds": None,
    },
    "updates": {"ytDlpEnabled": None, "ytDlpChannel": None},
}


def load_app_config(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"Kapp configuration file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in Kapp configuration at line {exc.lineno}: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("Kapp configuration root must be a JSON object.")
    # Backfill settings introduced within schema version 1 so existing installs
    # remain portable and are upgraded the next time preferences are persisted.
    if isinstance(data.get("playback"), dict):
        data["playback"].setdefault("frontendBufferSeconds", 1.0)
    if isinstance(data.get("audio"), dict):
        data["audio"].setdefault("vocalRemovalModel", DEFAULT_VOCAL_REMOVAL_MODEL)
    _reject_unknown_keys(data, _SCHEMA, "config")
    _validate(data)
    return data


def config_to_argparse_defaults(config: dict[str, Any]) -> dict[str, Any]:
    inference = config["inference"]
    playback = config["playback"]
    video = config["video"]
    audio = config["audio"]
    streaming = config["streaming"]
    updates = config["updates"]
    return {
        "adaptive_inference": inference["adaptiveEnabled"],
        "adaptive_max_context_seconds": inference["maximumContextSeconds"],
        "window_seconds": inference["baselineWindowSeconds"],
        "hop_seconds": inference["fixedOverlapSeconds"],
        "inference_provider": inference["provider"],
        "warning_threshold_ms": inference["warningThresholdMs"],
        "failure_threshold_ms": inference["failureThresholdMs"],
        "default_audio_mode": playback["audioMode"],
        "default_vlc_fullscreen": playback["vlcFullscreen"],
        "default_random_playback": playback["randomPlayback"],
        "default_lyrics_enabled": playback["lyricsEnabled"],
        "max_video_height": video["maximumHeight"],
        "realtime_video": video["realtimeInput"],
        "media_input_mode": video["mediaInputMode"],
        "vocal_removal_model": audio["vocalRemovalModel"],
        "audio_bitrate": audio["cleanedBitrate"],
        "original_audio_bitrate": audio["originalBitrate"],
        "audio_pipe_lead_seconds": audio["pipeLeadSeconds"],
        "input_queue_chunks": streaming["inputQueueChunks"],
        "output_queue_chunks": streaming["outputQueueChunks"],
        "audio_pipe_queue_chunks": streaming["audioPipeQueueChunks"],
        "audio_source_queue_chunks": streaming["audioSourceQueueChunks"],
        "ffmpeg_input_queue_packets": streaming["ffmpegInputQueuePackets"],
        "consumer_timeout_seconds": streaming["consumerTimeoutSeconds"],
        "media_start_timeout_seconds": streaming["mediaStartTimeoutSeconds"],
        "muxer_shutdown_timeout_seconds": streaming["muxerShutdownTimeoutSeconds"],
        "disable_ytdlp_updates": not updates["ytDlpEnabled"],
        "ytdlp_channel": updates["ytDlpChannel"],
    }


def persist_playback_preferences(path: Path, preferences: dict[str, Any]) -> None:
    config = load_app_config(path)
    playback = config["playback"]
    playback.update(
        {
            "audioMode": preferences["audioMode"],
            "vlcFullscreen": preferences["vlcFullscreen"],
            "randomPlayback": preferences["randomPlayback"],
            "lyricsEnabled": preferences["lyricsEnabled"],
        }
    )
    _validate(config)
    _write_config(path, config)


def persist_ytdlp_channel(path: Path, channel: str) -> None:
    config = load_app_config(path)
    config["updates"]["ytDlpChannel"] = channel
    _validate(config)
    _write_config(path, config)


def persist_vocal_removal_model(path: Path, model: str) -> None:
    config = load_app_config(path)
    config["audio"]["vocalRemovalModel"] = model
    _validate(config)
    _write_config(path, config)


def _write_config(path: Path, config: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _reject_unknown_keys(data: dict[str, Any], schema: dict[str, Any], location: str) -> None:
    for key, value in data.items():
        if key.startswith("_"):
            continue
        if key not in schema:
            raise ValueError(f"Unknown Kapp configuration setting: {location}.{key}")
        child_schema = schema[key]
        if isinstance(child_schema, dict):
            if not isinstance(value, dict):
                raise ValueError(f"{location}.{key} must be a JSON object.")
            _reject_unknown_keys(value, child_schema, f"{location}.{key}")


def _validate(config: dict[str, Any]) -> None:
    required_sections = ("inference", "playback", "video", "audio", "streaming", "updates")
    if config.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"schemaVersion must be {SCHEMA_VERSION}.")
    for section in required_sections:
        if not isinstance(config.get(section), dict):
            raise ValueError(f"config.{section} must be present as a JSON object.")

    inference = config["inference"]
    _require_keys(inference, _SCHEMA["inference"], "config.inference")
    _boolean(inference["adaptiveEnabled"], "config.inference.adaptiveEnabled")
    baseline = _positive_number(inference["baselineWindowSeconds"], "config.inference.baselineWindowSeconds")
    overlap = _positive_number(inference["fixedOverlapSeconds"], "config.inference.fixedOverlapSeconds")
    maximum = _positive_number(inference["maximumContextSeconds"], "config.inference.maximumContextSeconds")
    if baseline < overlap * 2.0:
        raise ValueError("baselineWindowSeconds must be at least twice fixedOverlapSeconds.")
    if maximum < baseline:
        raise ValueError("maximumContextSeconds must be at least baselineWindowSeconds.")
    _choice(inference["provider"], {"auto", "dml", "coreml", "cpu"}, "config.inference.provider")
    warning = _positive_number(inference["warningThresholdMs"], "config.inference.warningThresholdMs")
    failure = _positive_number(inference["failureThresholdMs"], "config.inference.failureThresholdMs")
    if failure < warning:
        raise ValueError("failureThresholdMs must be at least warningThresholdMs.")

    playback = config["playback"]
    _require_keys(playback, _SCHEMA["playback"], "config.playback")
    _choice(playback["audioMode"], {"cleaned", "original"}, "config.playback.audioMode")
    _positive_number(playback["frontendBufferSeconds"], "config.playback.frontendBufferSeconds")
    for key in ("vlcFullscreen", "randomPlayback", "lyricsEnabled"):
        _boolean(playback[key], f"config.playback.{key}")

    video = config["video"]
    _require_keys(video, _SCHEMA["video"], "config.video")
    _positive_integer(video["maximumHeight"], "config.video.maximumHeight")
    _boolean(video["realtimeInput"], "config.video.realtimeInput")
    _choice(video["mediaInputMode"], {"ytdlp-pipe", "direct"}, "config.video.mediaInputMode")

    audio = config["audio"]
    _require_keys(audio, _SCHEMA["audio"], "config.audio")
    _choice(audio["vocalRemovalModel"], set(VOCAL_REMOVAL_MODELS), "config.audio.vocalRemovalModel")
    for key in ("cleanedBitrate", "originalBitrate"):
        if not isinstance(audio[key], str) or not _BITRATE_PATTERN.fullmatch(audio[key]):
            raise ValueError(f"config.audio.{key} must look like '192k' or '2M'.")
    _positive_number(audio["pipeLeadSeconds"], "config.audio.pipeLeadSeconds", allow_zero=True)

    streaming = config["streaming"]
    _require_keys(streaming, _SCHEMA["streaming"], "config.streaming")
    for key in (
        "inputQueueChunks",
        "outputQueueChunks",
        "audioPipeQueueChunks",
        "audioSourceQueueChunks",
        "ffmpegInputQueuePackets",
    ):
        _positive_integer(streaming[key], f"config.streaming.{key}")
    for key in ("consumerTimeoutSeconds", "mediaStartTimeoutSeconds", "muxerShutdownTimeoutSeconds"):
        _positive_number(streaming[key], f"config.streaming.{key}")

    updates = config["updates"]
    _require_keys(updates, _SCHEMA["updates"], "config.updates")
    _boolean(updates["ytDlpEnabled"], "config.updates.ytDlpEnabled")
    _choice(updates["ytDlpChannel"], {"nightly", "stable"}, "config.updates.ytDlpChannel")


def _require_keys(data: dict[str, Any], schema: dict[str, Any], location: str) -> None:
    missing = [key for key in schema if key not in data]
    if missing:
        raise ValueError(f"Missing Kapp configuration setting: {location}.{missing[0]}")


def _boolean(value: Any, location: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{location} must be true or false.")


def _positive_number(value: Any, location: str, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{location} must be a number.")
    number = float(value)
    if number < 0.0 if allow_zero else number <= 0.0:
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{location} must be {qualifier}.")
    return number


def _positive_integer(value: Any, location: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{location} must be a positive integer.")


def _choice(value: Any, choices: set[str], location: str) -> None:
    if value not in choices:
        raise ValueError(f"{location} must be one of: {', '.join(sorted(choices))}.")
