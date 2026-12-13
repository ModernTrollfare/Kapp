"""CLI for the offline local inference benchmark."""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from karaoke_app.ingestion import decode_audio_to_pcm
from karaoke_app.processing import (
    AudioSeparatorProcessor,
    metrics_to_dict,
    run_inference_benchmark,
)


def main() -> None:
    args = parse_args()
    started_at = time.perf_counter()

    decoded = decode_audio_to_pcm(
        source=args.input,
        sample_rate=args.sample_rate,
        channel_count=2,
        ffmpeg_path=args.ffmpeg,
    )
    decode_ms = (time.perf_counter() - started_at) * 1000.0

    processor = AudioSeparatorProcessor(
        models_dir=args.models_dir,
        model_name=args.model,
        sample_rate=args.sample_rate,
    )
    processed_pcm, stats, window_metrics = run_inference_benchmark(
        samples=decoded.samples,
        sample_rate=decoded.sample_rate,
        processor=processor,
        window_seconds=args.window_seconds,
        hop_seconds=args.hop_seconds,
        max_windows=args.max_windows,
        warning_threshold_ms=args.warning_threshold_ms,
        failure_threshold_ms=args.failure_threshold_ms,
    )
    total_ms = (time.perf_counter() - started_at) * 1000.0

    result = {
        "input": {
            "path": str(decoded.source),
            "sampleRate": decoded.sample_rate,
            "channelCount": decoded.channel_count,
            "frameCount": decoded.frame_count,
            "durationSeconds": decoded.duration_seconds,
        },
        "decodeMs": decode_ms,
        "processing": stats.summarize(),
        "output": {
            "frameCount": int(processed_pcm.shape[0]),
            "durationSeconds": float(processed_pcm.shape[0] / decoded.sample_rate),
            "initialDelaySecondsApprox": args.window_seconds
            + (stats.latency_ms[0] / 1000.0 if stats.latency_ms else 0.0),
            "persistentMediaWritten": False,
        },
        "windowMetrics": metrics_to_dict(window_metrics),
        "boundaryMetrics": [asdict(metric) for metric in stats.boundary_metrics],
        "totalMs": total_ms,
    }

    print_summary(result)
    if args.metrics_json is not None:
        args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Metrics JSON: {args.metrics_json.resolve()}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the offline karaoke inference benchmark.")
    parser.add_argument("--input", type=Path, default=Path("testAsset/generated_test.wav"))
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--window-seconds", type=float, default=2.0)
    parser.add_argument("--hop-seconds", type=float, default=1.0)
    parser.add_argument("--max-windows", type=int, default=None)
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--metrics-json", type=Path, default=None)
    return parser.parse_args()


def print_summary(result: dict[str, Any]) -> None:
    processing = result["processing"]
    latency = processing["latencyMs"]
    boundary_rms = processing["boundaryDiscontinuityRms"]
    output = result["output"]

    print("Karaoke inference benchmark")
    print(f"Input: {result['input']['path']}")
    print(
        "Decoded PCM: "
        f"{result['input']['durationSeconds']:.2f}s, "
        f"{result['input']['sampleRate']} Hz, "
        f"{result['input']['channelCount']} channels"
    )
    print(f"Model: {processing['modelName']}")
    print(f"Providers: {', '.join(processing['providers'])}")
    print(
        "Windows: "
        f"{processing['processedWindows']} processed, "
        f"{processing['windowSeconds']:.2f}s window, "
        f"{processing['hopSeconds']:.2f}s hop"
    )
    print(
        "Latency ms: "
        f"warmup={processing['warmupLatencyMs']:.1f}, "
        f"median={format_optional(latency['median'])}, "
        f"max={format_optional(latency['max'])}, "
        f"mean={format_optional(latency['mean'])}"
    )
    print(
        "Scheduling: "
        f"warnings={processing['warningCount']}, "
        f"underruns={processing['underrunCount']}, "
        f"hardFailures={processing['hardFailureCount']}"
    )
    print(
        "Boundary RMS: "
        f"median={format_optional(boundary_rms['median'])}, "
        f"max={format_optional(boundary_rms['max'])}"
    )
    print(
        "Output PCM: "
        f"{output['durationSeconds']:.2f}s in memory, "
        f"initialDelayApprox={output['initialDelaySecondsApprox']:.3f}s, "
        f"persistentMediaWritten={output['persistentMediaWritten']}"
    )
    print(f"Total elapsed ms: {result['totalMs']:.1f}")


def format_optional(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):.1f}"


if __name__ == "__main__":
    main()
