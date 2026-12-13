"""Benchmark LRCLIB lyrics lookup latency from resolved media metadata."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from karaoke_app.lyrics import fetch_lrclib_lyrics
from karaoke_app.source_resolver import extract_performer, load_ytdlp_json, string_or_none


def main() -> None:
    args = parse_args()
    metadata_started = time.perf_counter()
    data = load_ytdlp_json(args.url, yt_dlp_path=args.yt_dlp, timeout_seconds=args.metadata_timeout_seconds)
    metadata_ms = elapsed_ms(metadata_started)
    title = string_or_none(data.get("track") or data.get("title"))
    performer = extract_performer(data)
    duration = float_or_none(data.get("duration"))

    runs: list[dict[str, Any]] = []
    for _ in range(args.runs):
        result = fetch_lrclib_lyrics(
            track_name=title,
            artist_name=performer,
            duration=duration,
            cached_timeout_seconds=args.cached_timeout_seconds,
            search_timeout_seconds=args.search_timeout_seconds,
        )
        runs.append(result.summary())
        if args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

    payload = {
        "url": args.url,
        "metadata": {
            "title": title,
            "performer": performer,
            "duration": duration,
            "ytDlpLatencyMs": metadata_ms,
        },
        "timeouts": {
            "cachedSeconds": args.cached_timeout_seconds,
            "searchSeconds": args.search_timeout_seconds,
        },
        "runs": runs,
        "summary": summarize_runs(runs),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [float(item.get("lookup_latency_ms") or 0.0) for item in runs]
    cached = [float(item.get("cached_latency_ms") or 0.0) for item in runs if item.get("cached_latency_ms") is not None]
    search = [float(item.get("search_latency_ms") or 0.0) for item in runs if item.get("search_latency_ms") is not None]
    return {
        "count": len(runs),
        "statuses": {status: sum(1 for item in runs if item.get("status") == status) for status in sorted({str(item.get("status")) for item in runs})},
        "lookupMs": summarize_numbers(latencies),
        "cachedMs": summarize_numbers(cached),
        "searchMs": summarize_numbers(search),
    }


def summarize_numbers(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "median": None, "max": None}
    return {
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
    }


def elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://music.youtube.com/watch?v=P4SDPyGfxho")
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--metadata-timeout-seconds", type=float, default=20.0)
    parser.add_argument("--cached-timeout-seconds", type=float, default=0.75)
    parser.add_argument("--search-timeout-seconds", type=float, default=1.25)
    parser.add_argument("--sleep-seconds", type=float, default=0.2)
    return parser.parse_args()


if __name__ == "__main__":
    main()
