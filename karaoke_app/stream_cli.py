"""CLI for audio-only localhost karaoke streaming."""

from __future__ import annotations

import argparse
import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from karaoke_app.benchmark_streaming_ingestion import ProducerStats, StreamingWindowAssembler, put_with_stop
from karaoke_app.ingestion import PcmChunk, stream_audio_pcm_chunks
from karaoke_app.processing import AudioSeparatorProcessor, OnlineOverlapEmitter, fit_frame_count, seconds_to_frames
from karaoke_app.source_resolver import ResolvedMediaSource, resolve_media_url
from karaoke_app.stream_output import AudioStreamState, pcm_float_to_s16le, serve_in_thread


DEFAULT_URL = "https://www.youtube.com/watch?v=AEVaK0e1kTE"


def main() -> None:
    args = parse_args()
    state = AudioStreamState(
        sample_rate=args.sample_rate,
        channel_count=2,
        queue_max_chunks=args.output_queue_chunks,
    )
    server, server_thread = serve_in_thread(state, args.host, args.port)
    stream_url = state.snapshot()["stream_url"]
    status_url = stream_url.replace("/stream.wav", "/status")
    print(f"Stream URL: {stream_url}")
    print(f"Status URL: {status_url}")
    print("Open the stream URL in VLC, or rerun with --launch-vlc.")

    pipeline_thread = threading.Thread(
        target=run_pipeline,
        args=(args, state),
        name="karaoke-stream-pipeline",
        daemon=True,
    )
    pipeline_thread.start()

    vlc_process: subprocess.Popen[Any] | None = None
    if args.launch_vlc:
        vlc_process = launch_vlc(stream_url, args.vlc)

    try:
        while pipeline_thread.is_alive() and not state.stop_event.is_set():
            time.sleep(args.status_interval_seconds)
            print_status(state.snapshot())
        pipeline_thread.join(timeout=5.0)
    except KeyboardInterrupt:
        print("Stopping stream...")
        state.stop_event.set()
    finally:
        state.finish()
        state.wait_until_drained(args.drain_timeout_seconds)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5.0)
        if vlc_process is not None and args.stop_vlc_on_exit:
            vlc_process.terminate()


def run_pipeline(args: argparse.Namespace, state: AudioStreamState) -> None:
    pipeline_started_at = time.perf_counter()
    source: Path | str
    headers: dict[str, str] = {}
    producer_stats_holder: dict[str, ProducerStats] = {}

    try:
        if args.url:
            state.update(state="resolving", source_kind="url", source_url=args.url)
            resolve_started = time.perf_counter()
            resolved = resolve_media_url(args.url, yt_dlp_path=args.yt_dlp)
            resolve_ms = (time.perf_counter() - resolve_started) * 1000.0
            source = resolved.stream_url
            headers = resolved.http_headers
            state.update(
                source_title=resolved.title,
                source_duration_seconds=resolved.duration,
                resolved_format=resolved.format_id,
                resolve_latency_ms=resolve_ms,
            )
        else:
            source = args.input.resolve()
            state.update(state="preparing", source_kind="local", source_url=str(source))

        processor = AudioSeparatorProcessor(
            models_dir=args.models_dir,
            model_name=args.model,
            sample_rate=args.sample_rate,
        )
        state.update(state="warming_model", model_name=processor.model_name, providers=processor.providers)
        processor.warm_up(args.window_seconds)
        state.update(warmup_latency_ms=processor.warmup_latency_ms)

        chunk_queue: queue.Queue[PcmChunk | ProducerStats] = queue.Queue(maxsize=args.input_queue_chunks)
        producer = threading.Thread(
            target=produce_chunks,
            args=(args, source, headers, chunk_queue, state.stop_event, pipeline_started_at, producer_stats_holder),
            daemon=True,
        )
        assembler = StreamingWindowAssembler(args.sample_rate, args.window_seconds, args.hop_seconds)
        emitter = OnlineOverlapEmitter(seconds_to_frames(args.hop_seconds, args.sample_rate))
        producer.start()
        state.update(state="streaming")

        producer_done = False
        latency_total = 0.0
        window_frames = seconds_to_frames(args.window_seconds, args.sample_rate)

        while not producer_done and not state.stop_event.is_set():
            item = chunk_queue.get(timeout=args.consumer_timeout_seconds)
            if isinstance(item, ProducerStats):
                producer_done = True
                producer_stats_holder["stats"] = item
                if item.error:
                    raise RuntimeError(item.error)
                continue

            ready_windows = assembler.append(item)
            state.update(input_queue_depth=chunk_queue.qsize())
            for window in ready_windows:
                if state.snapshot()["first_window_ready_ms"] is None:
                    state.update(first_window_ready_ms=(time.perf_counter() - pipeline_started_at) * 1000.0)

                inference_started = time.perf_counter()
                processed = processor.process_window(window.samples)
                latency_ms = (time.perf_counter() - inference_started) * 1000.0
                processed = fit_frame_count(processed, window_frames)
                output_chunks = emitter.push(processed)

                snapshot = state.snapshot()
                processed_windows = int(snapshot["processed_windows"]) + 1
                latency_total += latency_ms
                warning = latency_ms >= args.warning_threshold_ms
                failure = latency_ms >= args.failure_threshold_ms
                state.update(
                    processed_windows=processed_windows,
                    last_inference_latency_ms=latency_ms,
                    max_inference_latency_ms=max(float(snapshot["max_inference_latency_ms"]), latency_ms),
                    average_inference_latency_ms=latency_total / processed_windows,
                    warning_count=int(snapshot["warning_count"]) + int(warning),
                    underrun_count=int(snapshot["underrun_count"]) + int(failure),
                    hard_failure_count=int(snapshot["hard_failure_count"]) + int(failure),
                )

                for output in output_chunks:
                    if state.snapshot()["first_audio_chunk_ms"] is None:
                        state.update(first_audio_chunk_ms=(time.perf_counter() - pipeline_started_at) * 1000.0)
                    state.update(output_frames=int(state.snapshot()["output_frames"]) + int(output.shape[0]))
                    state.put_audio(pcm_float_to_s16le(output))

                if args.max_windows is not None and processed_windows >= args.max_windows:
                    producer_done = True
                    break

        for output in emitter.finish():
            state.update(output_frames=int(state.snapshot()["output_frames"]) + int(output.shape[0]))
            state.put_audio(pcm_float_to_s16le(output))

        producer.join(timeout=5.0)
        state.finish()
    except Exception as exc:  # noqa: BLE001 - status endpoint should expose pipeline failure.
        state.update(state="error", error=str(exc))
        state.finish()


def produce_chunks(
    args: argparse.Namespace,
    source: Path | str,
    headers: dict[str, str],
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
            source=source,
            sample_rate=args.sample_rate,
            channel_count=2,
            chunk_frames=args.chunk_frames,
            ffmpeg_path=args.ffmpeg,
            http_headers=headers,
        ):
            if stop_event.is_set():
                break
            if first_chunk_ms is None:
                first_chunk_ms = (time.perf_counter() - started_at) * 1000.0
            chunks += 1
            frames += chunk.frame_count
            put_with_stop(chunk_queue, chunk, stop_event)
    except Exception as exc:  # noqa: BLE001 - returned through status.
        error = str(exc)

    stats = ProducerStats(
        chunks=chunks,
        frames=frames,
        first_chunk_ms=first_chunk_ms,
        completed_ms=(time.perf_counter() - started_at) * 1000.0,
        error=error,
    )
    producer_stats_holder["stats"] = stats
    put_with_stop(chunk_queue, stats, stop_event)


def launch_vlc(stream_url: str, vlc_path: str | None) -> subprocess.Popen[Any]:
    executable = vlc_path or r"C:\Program Files\VideoLAN\VLC\vlc.exe"
    return subprocess.Popen([executable, stream_url])


def print_status(status: dict[str, Any]) -> None:
    print(
        "Status: "
        f"{status['state']} | "
        f"windows={status['processed_windows']} | "
        f"lastInference={status['last_inference_latency_ms']:.1f}ms | "
        f"avgInference={status['average_inference_latency_ms']:.1f}ms | "
        f"output={status['output_frames'] / status['sampleRate']:.1f}s | "
        f"outQ={status['outputQueueDepth']} | "
        f"underruns={status['underrun_count']}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve processed karaoke audio over localhost for VLC.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--url", default=None)
    source.add_argument("--input", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47800)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--chunk-frames", type=int, default=4_800)
    parser.add_argument("--window-seconds", type=float, default=2.0)
    parser.add_argument("--hop-seconds", type=float, default=1.0)
    parser.add_argument("--input-queue-chunks", type=int, default=4_096)
    parser.add_argument("--output-queue-chunks", type=int, default=16)
    parser.add_argument("--consumer-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--max-windows", type=int, default=None)
    parser.add_argument("--status-interval-seconds", type=float, default=2.0)
    parser.add_argument("--drain-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--launch-vlc", action="store_true")
    parser.add_argument("--vlc", default=None)
    parser.add_argument("--stop-vlc-on-exit", action="store_true")
    args = parser.parse_args()
    if args.url is None and args.input is None:
        args.url = DEFAULT_URL
    return args


if __name__ == "__main__":
    main()
