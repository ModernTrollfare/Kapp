"""Benchmark yt-dlp URL resolution feeding FFmpeg chunk ingestion and inference."""

from __future__ import annotations

import argparse
import json
import queue
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from karaoke_app.benchmark_streaming_ingestion import (
    ProducerStats,
    StreamingWindowAssembler,
    StreamingWindowMetric,
    format_optional,
    put_with_stop,
)
from karaoke_app.ingestion import PcmChunk, stream_audio_pcm_chunks
from karaoke_app.processing import (
    AudioSeparatorProcessor,
    describe_series,
    equal_power_overlap_add,
    fit_frame_count,
    measure_boundaries,
    seconds_to_frames,
)
from karaoke_app.source_resolver import ResolvedMediaSource, resolve_media_url


DEFAULT_URL = "https://www.youtube.com/watch?v=AEVaK0e1kTE"


def main() -> None:
    args = parse_args()
    result = run_ytdlp_benchmark(args)
    print_summary(result)
    if args.metrics_json is not None:
        args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Metrics JSON: {args.metrics_json.resolve()}")


def run_ytdlp_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    started_at = time.perf_counter()
    resolve_started = time.perf_counter()
    resolved = resolve_media_url(args.url, yt_dlp_path=args.yt_dlp)
    resolve_ms = (time.perf_counter() - resolve_started) * 1000.0

    processor = AudioSeparatorProcessor(
        models_dir=args.models_dir,
        model_name=args.model,
        sample_rate=args.sample_rate,
    )
    warmup_started = time.perf_counter()
    processor.warm_up(args.window_seconds)
    warmup_ms = (time.perf_counter() - warmup_started) * 1000.0

    chunk_queue: queue.Queue[PcmChunk | ProducerStats] = queue.Queue(maxsize=args.queue_max_chunks)
    stop_event = threading.Event()
    producer_stats_holder: dict[str, ProducerStats] = {}
    ingestion_started_at = time.perf_counter()
    producer = threading.Thread(
        target=produce_resolved_chunks,
        args=(args, resolved, chunk_queue, stop_event, ingestion_started_at, producer_stats_holder),
        daemon=True,
    )
    assembler = StreamingWindowAssembler(args.sample_rate, args.window_seconds, args.hop_seconds)
    producer.start()

    processed_windows: list[np.ndarray] = []
    metrics: list[StreamingWindowMetric] = []
    producer_done = False
    warning_count = 0
    underrun_count = 0
    failure_count = 0

    try:
        while not producer_done:
            item = chunk_queue.get(timeout=args.consumer_timeout_seconds)
            if isinstance(item, ProducerStats):
                producer_done = True
                producer_stats_holder["stats"] = item
                continue

            for window in assembler.append(item):
                window_ready_ms = (time.perf_counter() - ingestion_started_at) * 1000.0
                inference_started = time.perf_counter()
                processed = processor.process_window(window.samples)
                inference_ms = (time.perf_counter() - inference_started) * 1000.0

                processed_windows.append(fit_frame_count(processed, assembler.window_frames))
                underrun = inference_ms >= args.failure_threshold_ms
                warning_count += int(inference_ms >= args.warning_threshold_ms)
                underrun_count += int(underrun)
                failure_count += int(underrun)
                metrics.append(
                    StreamingWindowMetric(
                        index=window.index,
                        input_start_seconds=window.start_frame / args.sample_rate,
                        input_end_seconds=window.end_frame / args.sample_rate,
                        window_ready_ms=window_ready_ms,
                        inference_latency_ms=inference_ms,
                        queue_depth_chunks=chunk_queue.qsize(),
                        buffered_frames_after_emit=assembler.buffered_frames,
                        underrun=underrun,
                    )
                )

                if args.max_windows is not None and len(metrics) >= args.max_windows:
                    stop_event.set()
                    producer_done = True
                    break
    finally:
        stop_event.set()
        producer.join(timeout=5.0)

    if not metrics:
        producer_stats = producer_stats_holder.get("stats", ProducerStats())
        error_suffix = f" Producer error: {producer_stats.error}" if producer_stats.error else ""
        raise RuntimeError(f"No inference windows were produced from the yt-dlp ingestion pipeline.{error_suffix}")

    hop_frames = seconds_to_frames(args.hop_seconds, args.sample_rate)
    output = equal_power_overlap_add(processed_windows, hop_frames)
    boundary_metrics = measure_boundaries(processed_windows, hop_frames)
    producer_stats = producer_stats_holder.get("stats", ProducerStats())
    latency_values = [metric.inference_latency_ms for metric in metrics]
    ready_values = [metric.window_ready_ms for metric in metrics]

    return {
        "source": {
            "originalUrl": resolved.original_url,
            "title": resolved.title,
            "extractor": resolved.extractor,
            "durationSeconds": resolved.duration,
            "formatId": resolved.format_id,
            "extension": resolved.extension,
            "protocol": resolved.protocol,
            "resolveMs": resolve_ms,
        },
        "input": {
            "sampleRate": args.sample_rate,
            "channelCount": 2,
            "chunkFrames": args.chunk_frames,
            "windowSeconds": args.window_seconds,
            "hopSeconds": args.hop_seconds,
        },
        "producer": asdict(producer_stats),
        "processing": {
            "modelName": processor.model_name,
            "providers": processor.providers,
            "warmupLatencyMs": warmup_ms,
            "processedWindows": len(metrics),
            "latencyMs": describe_series(latency_values),
            "windowReadyMs": describe_series(ready_values),
            "warningCount": warning_count,
            "underrunCount": underrun_count,
            "hardFailureCount": failure_count,
            "boundaryDiscontinuityRms": describe_series(
                [metric.discontinuity_rms for metric in boundary_metrics]
            ),
            "boundaryDiscontinuityPeak": describe_series(
                [metric.discontinuity_peak for metric in boundary_metrics]
            ),
        },
        "output": {
            "frameCount": int(output.shape[0]),
            "durationSeconds": float(output.shape[0] / args.sample_rate),
            "firstWindowReadyMs": metrics[0].window_ready_ms,
            "firstWindowCompleteMs": metrics[0].window_ready_ms + metrics[0].inference_latency_ms,
            "persistentMediaWritten": False,
        },
        "windowMetrics": [asdict(metric) for metric in metrics],
        "boundaryMetrics": [asdict(metric) for metric in boundary_metrics],
        "streamingElapsedMs": (time.perf_counter() - ingestion_started_at) * 1000.0,
        "totalMs": (time.perf_counter() - started_at) * 1000.0,
    }


def produce_resolved_chunks(
    args: argparse.Namespace,
    resolved: ResolvedMediaSource,
    chunk_queue: queue.Queue[PcmChunk | ProducerStats],
    stop_event: threading.Event,
    started_at: float,
    producer_stats_holder: dict[str, ProducerStats],
) -> None:
    chunks = 0
    frames = 0
    first_chunk_ms: float | None = None
    error: str | None = None
    try:
        for chunk in stream_audio_pcm_chunks(
            source=resolved.stream_url,
            sample_rate=args.sample_rate,
            channel_count=2,
            chunk_frames=args.chunk_frames,
            ffmpeg_path=args.ffmpeg,
            http_headers=resolved.http_headers,
        ):
            if stop_event.is_set():
                break
            if first_chunk_ms is None:
                first_chunk_ms = (time.perf_counter() - started_at) * 1000.0
            chunks += 1
            frames += chunk.frame_count
            put_with_stop(chunk_queue, chunk, stop_event)
    except Exception as exc:  # noqa: BLE001 - returned in benchmark metrics.
        error = str(exc)

    stats = ProducerStats(
        chunks=chunks,
        frames=frames,
        first_chunk_ms=first_chunk_ms,
        completed_ms=(time.perf_counter() - started_at) * 1000.0,
        error=error,
    )
    producer_stats_holder["stats"] = stats
    put_with_stop(chunk_queue, stats, stop_event, force=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run yt-dlp URL ingestion into FFmpeg and local inference.")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--chunk-frames", type=int, default=4_800)
    parser.add_argument("--window-seconds", type=float, default=2.0)
    parser.add_argument("--hop-seconds", type=float, default=1.0)
    parser.add_argument("--max-windows", type=int, default=5)
    parser.add_argument("--queue-max-chunks", type=int, default=32)
    parser.add_argument("--consumer-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--metrics-json", type=Path, default=None)
    return parser.parse_args()


def print_summary(result: dict[str, Any]) -> None:
    source = result["source"]
    producer = result["producer"]
    processing = result["processing"]
    latency = processing["latencyMs"]
    ready = processing["windowReadyMs"]
    output = result["output"]

    print("Karaoke yt-dlp ingestion benchmark")
    print(f"URL: {source['originalUrl']}")
    print(f"Title: {source['title']}")
    print(
        "Resolved source: "
        f"extractor={source['extractor']}, "
        f"format={source['formatId']}, "
        f"ext={source['extension']}, "
        f"protocol={source['protocol']}, "
        f"resolveMs={source['resolveMs']:.1f}"
    )
    print(
        "FFmpeg chunks: "
        f"{producer['chunks']} chunks, "
        f"{producer['frames']} frames, "
        f"firstChunk={format_optional(producer['first_chunk_ms'])} ms"
    )
    print(f"Model: {processing['modelName']}")
    print(f"Providers: {', '.join(processing['providers'])}")
    print(
        "Window readiness ms: "
        f"first={output['firstWindowReadyMs']:.1f}, "
        f"median={format_optional(ready['median'])}, "
        f"max={format_optional(ready['max'])}"
    )
    print(
        "Inference ms: "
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
        "Output PCM: "
        f"{output['durationSeconds']:.2f}s in memory, "
        f"firstWindowComplete={output['firstWindowCompleteMs']:.1f} ms, "
        f"persistentMediaWritten={output['persistentMediaWritten']}"
    )
    print(f"Streaming elapsed ms: {result['streamingElapsedMs']:.1f}")
    print(f"Total elapsed ms: {result['totalMs']:.1f}")
    if producer["error"]:
        print(f"Producer error: {producer['error']}")


if __name__ == "__main__":
    main()
