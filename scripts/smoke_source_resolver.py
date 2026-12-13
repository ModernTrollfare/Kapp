"""Deterministic checks for non-segmented media format selection."""

from __future__ import annotations

import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.source_resolver import (
    choose_audio_format,
    choose_h264_mux_format,
    choose_h264_video_format,
    is_segmented_format,
)


def main() -> None:
    assert_segment_detection()
    assert_direct_formats_win_over_segmented_formats()
    assert_segment_only_inputs_are_rejected()
    print("Source resolver non-segmented format checks passed.")


def assert_segment_detection() -> None:
    segmented = [
        {"protocol": "m3u8_native"},
        {"protocol": "m3u8"},
        {"protocol": "http_dash_segments"},
        {"protocol": "dash"},
        {"protocol": "https+m3u8_native"},
        {"protocol": "https", "manifest_url": "https://example.test/manifest.mpd"},
        {"protocol": "https", "fragment_base_url": "https://example.test/fragments/"},
        {"protocol": "https", "fragments": [{"url": "segment-1.m4s"}]},
        {"protocol": "https", "url": "https://example.test/master.m3u8?token=example"},
        {"protocol": "https", "url": "https://example.test/manifest.mpd?token=example"},
    ]
    for item in segmented:
        if not is_segmented_format(item):
            raise RuntimeError(f"Expected segmented format to be rejected: {item}")

    if is_segmented_format({"protocol": "https", "url": "https://example.test/video.mp4"}):
        raise RuntimeError("A direct HTTPS media file must remain eligible.")


def assert_direct_formats_win_over_segmented_formats() -> None:
    data = {
        "formats": [
            audio_format("hls-audio", "m3u8_native", abr=256),
            audio_format("dash-audio", "http_dash_segments", abr=192),
            audio_format("direct-audio", "https", abr=128),
            video_format("hls-video", "m3u8_native", vbr=3000),
            video_format("dash-video", "http_dash_segments", vbr=2500),
            video_format("manifest-video", "https", vbr=2200, manifest=True),
            video_format("direct-video", "https", vbr=1200),
            mux_format("hls-mux", "m3u8_native", vbr=1800),
            mux_format("direct-mux", "https", vbr=900),
        ]
    }
    assert_format_id(choose_audio_format(data), "direct-audio", "audio")
    assert_format_id(choose_h264_video_format(data), "direct-video", "video")
    assert_format_id(choose_h264_mux_format(data), "direct-mux", "mux")


def assert_segment_only_inputs_are_rejected() -> None:
    audio_only = {"formats": [audio_format("hls-audio", "m3u8_native", abr=256)]}
    video_only = {"formats": [video_format("dash-video", "http_dash_segments", vbr=2500)]}

    assert_runtime_error(lambda: choose_audio_format(audio_only), "non-segmented audio")
    assert_runtime_error(lambda: choose_h264_video_format(video_only), "non-segmented H.264")
    if choose_h264_mux_format({"formats": [mux_format("hls-mux", "m3u8_native", vbr=1800)]}) is not None:
        raise RuntimeError("Segment-only mux formats must not produce a fallback selection.")


def audio_format(format_id: str, protocol: str, *, abr: int) -> dict:
    return {
        "format_id": format_id,
        "url": f"https://example.test/{format_id}",
        "protocol": protocol,
        "ext": "webm",
        "acodec": "opus",
        "vcodec": "none",
        "abr": abr,
    }


def video_format(format_id: str, protocol: str, *, vbr: int, manifest: bool = False) -> dict:
    result = {
        "format_id": format_id,
        "url": f"https://example.test/{format_id}",
        "protocol": protocol,
        "ext": "mp4",
        "acodec": "none",
        "vcodec": "avc1.64002a",
        "height": 1080,
        "fps": 50,
        "vbr": vbr,
    }
    if manifest:
        result["manifest_url"] = "https://example.test/manifest.mpd"
    return result


def mux_format(format_id: str, protocol: str, *, vbr: int) -> dict:
    result = video_format(format_id, protocol, vbr=vbr)
    result["acodec"] = "mp4a.40.2"
    return result


def assert_format_id(selected: dict | None, expected: str, label: str) -> None:
    actual = selected.get("format_id") if selected else None
    if actual != expected:
        raise RuntimeError(f"Expected {label} format {expected!r}, got {actual!r}.")


def assert_runtime_error(callback, expected_text: str) -> None:
    try:
        callback()
    except RuntimeError as exc:
        if expected_text not in str(exc):
            raise RuntimeError(f"Expected error containing {expected_text!r}, got {exc!r}.") from exc
        return
    raise RuntimeError(f"Expected RuntimeError containing {expected_text!r}.")


if __name__ == "__main__":
    main()
