"""Benchmark chunked FFmpeg ingestion feeding the inference pipeline."""

from __future__ import annotations

import argparse
import json
import queue
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from karaoke_app.ingestion import PcmChunk, stream_audio_pcm_chunks
from karaoke_app.processing import (
    AudioSeparatorProcessor,
    BoundaryMetric,
    PcmWindow,
    describe_series,
    equal_power_overlap_add,
    fit_frame_count,
    measure_boundaries,
    seconds_to_frames,
)


@dataclass(frozen=True)
class StreamingWindowMetric:
    index: int
    input_start_seconds: float
    input_end_seconds: float
    window_ready_ms: float
    inference_latency_ms: float
    queue_depth_chunks: int
    buffered_frames_after_emit: int
    underrun: bool


@dataclass(frozen=True)
class ProducerStats:
    chunks: int = 0
    frames: int = 0
    first_chunk_ms: float | None = None
    completed_ms: float | None = None
    error: str | None = None


class StreamingWindowAssembler:
    def __init__(self, sample_rate: int, window_seconds: float, hop_seconds: float) -> None:
        self.sample_rate = sample_rate
        self.window_frames = seconds_to_frames(window_seconds, sample_rate)
        self.hop_frames = seconds_to_frames(hop_seconds, sample_rate)
        self.buffer = np.zeros((0, 2), dtype=np.float32)
        self.buffer_start_frame = 0
        self.next_window_start_frame = 0
        self.next_window_index = 0

    @property
    def buffered_frames(self) -> int:
        return int(self.buffer.shape[0])

    def append(self, chunk: PcmChunk) -> list[PcmWindow]:
        if chunk.frame_count == 0:
            return []
        if not self.buffer.size:
            self.buffer_start_frame = chunk.start_frame
            self.buffer = chunk.samples.copy()
        else:
            self.buffer = np.concatenate((self.buffer, chunk.samples), axis=0)
        return self.pop_ready_windows()

    def pop_ready_windows(self) -> list[PcmWindow]:
        ready: list[PcmWindow] = []
        while self.next_window_start_frame + self.window_frames <= self.buffer_start_frame + self.buffered_frames:
            offset = self.next_window_start_frame - self.buffer_start_frame
            if offset < 0:
                raise RuntimeError("Window assembler dropped frames needed for the next window.")

            start = self.next_window_start_frame
            end = start + self.window_frames
            ready.append(
                PcmWindow(
                    index=self.next_window_index,
                    start_frame=start,
                    end_frame=end,
                    samples=self.buffer[offset : offset + self.window_frames].copy(),
                )
            )
            self.next_window_index += 1
            self.next_window_start_frame += self.hop_frames
            self._drop_before(self.next_window_start_frame)
        return ready

    def _drop_before(self, frame: int) -> None:
        drop_count = min(max(0, frame - self.buffer_start_frame), self.buffered_frames)
        if drop_count <= 0:
            return
        self.buffer = self.buffer[drop_count:].copy()
        self.buffer_start_frame += drop_count


def main() -> None:
    args = parse_args()
    result = run_streaming_benchmark(args)
    print_summary(result)
    if args.metrics_json is not None:
        args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
        args.metrics_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Metrics JSON: {args.metrics_json.resolve()}")


def run_streaming_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    started_at = time.perf_counter()
    chunk_queue: queue.Queue[PcmChunk | ProducerStats] = queue.Queue(maxsize=args.queue_max_chunks)
    stop_event = threading.Event()
    producer_stats_holder: dict[str, ProducerStats] = {}

    processor = AudioSeparatorProcessor(
        models_dir=args.models_dir,
        model_name=args.model,
        sample_rate=args.sample_rate,
    )
    warmup_started = time.perf_counter()
    processor.warm_up(args.window_seconds)
    warmup_ms = (time.perf_counter() - warmup_started) * 1000.0

    ingestion_started_at = time.perf_counter()
    producer = threading.Thread(
        target=produce_chunks,
        args=(args, chunk_queue, stop_event, ingestion_started_at, producer_stats_holder),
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

            ready_windows = assembler.append(item)
            for window in ready_windows:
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
        raise RuntimeError("No inference windows were produced from the streaming ingestion pipeline.")

    hop_frames = seconds_to_frames(args.hop_seconds, args.sample_rate)
    output = equal_power_overlap_add(processed_windows, hop_frames)
    boundary_metrics = measure_boundaries(processed_windows, hop_frames)
    producer_stats = producer_stats_holder.get("stats", ProducerStats())
    latency_values = [metric.inference_latency_ms for metric in metrics]
    ready_values = [metric.window_ready_ms for metric in metrics]

    return {
        "input": {
            "path": str(args.input.resolve()),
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


def produce_chunks(
    args: argparse.Namespace,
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
            source=args.input,
            sample_rate=args.sample_rate,
            channel_count=2,
            chunk_frames=args.chunk_frames,
            ffmpeg_path=args.ffmpeg,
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


def put_with_stop(
    chunk_queue: queue.Queue[PcmChunk | ProducerStats],
    item: PcmChunk | ProducerStats,
    stop_event: threading.Event,
    force: bool = False,
) -> None:
    while force or not stop_event.is_set():
        try:
            chunk_queue.put(item, timeout=0.1)
            return
        except queue.Full:
            if force:
                try:
                    chunk_queue.get_nowait()
                except queue.Empty:
                    pass
                continue


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run chunked FFmpeg ingestion into local inference.")
    parser.add_argument("--input", type=Path, default=Path("testAsset/generated_test.wav"))
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--chunk-frames", type=int, default=4_800)
    parser.add_argument("--window-seconds", type=float, default=2.0)
    parser.add_argument("--hop-seconds", type=float, default=1.0)
    parser.add_argument("--max-windows", type=int, default=5)
    parser.add_argument("--queue-max-chunks", type=int, default=32)
    parser.add_argument("--consumer-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--metrics-json", type=Path, default=None)
    return parser.parse_args()


def print_summary(result: dict[str, Any]) -> None:
    processing = result["processing"]
    latency = processing["latencyMs"]
    ready = processing["windowReadyMs"]
    output = result["output"]
    producer = result["producer"]

    print("Karaoke streaming-ingestion benchmark")
    print(f"Input: {result['input']['path']}")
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


def format_optional(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):.1f}"


if __name__ == "__main__":
    main()
