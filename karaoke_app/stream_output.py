"""Localhost audio streaming output for processed PCM."""

from __future__ import annotations

import json
import queue
import struct
import threading
import time
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import numpy as np


STREAM_END = object()


@dataclass
class StreamStats:
    started_at: float = field(default_factory=time.time)
    source_kind: str = "unknown"
    source_title: str | None = None
    source_performer: str | None = None
    source_thumbnail_url: str | None = None
    source_url: str | None = None
    source_duration_seconds: float | None = None
    lyrics_status: str = "idle"
    lyrics_source: str | None = None
    lyrics_synced: str | None = None
    lyrics_plain: str | None = None
    lyrics_lookup_latency_ms: float = 0.0
    lyrics_cached_latency_ms: float | None = None
    lyrics_search_latency_ms: float | None = None
    lyrics_error: str | None = None
    resolved_format: str | None = None
    resolved_audio_format: str | None = None
    resolved_video_format: str | None = None
    resolved_mux_format: str | None = None
    audio_track_count: int = 0
    original_audio_track_enabled: bool = False
    preferred_audio_mode: str = "cleaned"
    media_input_mode: str = "direct"
    media_first_byte_ms: float | None = None
    media_start_wait_ms: float | None = None
    video_input_bytes: int = 0
    video_written_bytes: int = 0
    stream_url: str = ""
    state: str = "starting"
    model_name: str | None = None
    providers: list[str] = field(default_factory=list)
    warmup_latency_ms: float = 0.0
    resolve_latency_ms: float = 0.0
    first_pcm_chunk_ms: float | None = None
    first_compressed_audio_ms: float | None = None
    first_window_ready_ms: float | None = None
    first_audio_chunk_ms: float | None = None
    producer_stage: str = "idle"
    processing_stage: str = "idle"
    processed_windows: int = 0
    emitted_audio_chunks: int = 0
    output_frames: int = 0
    underrun_count: int = 0
    warning_count: int = 0
    hard_failure_count: int = 0
    last_inference_latency_ms: float = 0.0
    max_inference_latency_ms: float = 0.0
    average_inference_latency_ms: float = 0.0
    adaptive_inference_enabled: bool = True
    adaptive_max_context_seconds: float = 20.0
    current_inference_window_seconds: float = 2.0
    next_inference_window_seconds: float = 2.0
    fixed_overlap_seconds: float = 1.0
    newly_committed_seconds: float = 1.0
    decoded_input_wait_ms: float = 0.0
    estimated_buffer_gain_seconds: float = 0.0
    adaptive_growth_reason: str = "startup_baseline"
    input_queue_depth: int = 0
    audio_pipe_queue_depth: int = 0
    audio_writer_state: str = "idle"
    cleaned_audio_chunks_written: int = 0
    original_audio_bytes_written: int = 0
    shared_audio_bytes: int = 0
    output_queue_depth: int = 0
    muxer_state: str = "not_started"
    muxer_stderr_tail: str | None = None
    output_bytes: int = 0
    client_connected: bool = False
    client_disconnected: bool = False
    stream_drained: bool = False
    eof: bool = False
    media_completed: bool = False
    terminal_warning: str | None = None
    error: str | None = None


class AudioStreamState:
    def __init__(self, sample_rate: int, channel_count: int, queue_max_chunks: int) -> None:
        self.sample_rate = sample_rate
        self.channel_count = channel_count
        self.audio_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=queue_max_chunks)
        self.stats = StreamStats()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

    def update(self, **updates: Any) -> None:
        with self.lock:
            for key, value in updates.items():
                setattr(self.stats, key, value)
            self.stats.output_queue_depth = self.audio_queue.qsize()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            data = asdict(self.stats)
            data["sampleRate"] = self.sample_rate
            data["channelCount"] = self.channel_count
            data["uptimeSeconds"] = time.time() - self.stats.started_at
            data["outputQueueDepth"] = self.audio_queue.qsize()
            return data

    def put_audio(self, pcm_bytes: bytes) -> None:
        while not self.stop_event.is_set():
            try:
                self.audio_queue.put(pcm_bytes, timeout=0.1)
                self.update(
                    emitted_audio_chunks=self.stats.emitted_audio_chunks + 1,
                    output_queue_depth=self.audio_queue.qsize(),
                )
                return
            except queue.Full:
                self.update(output_queue_depth=self.audio_queue.qsize())

    def finish(self) -> None:
        self.update(eof=True, state="finished")
        while True:
            try:
                self.audio_queue.put(STREAM_END, timeout=0.1)
                return
            except queue.Full:
                if self.stop_event.is_set():
                    return

    def wait_until_drained(self, timeout_seconds: float) -> bool:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            snapshot = self.snapshot()
            if snapshot["stream_drained"]:
                return True
            if snapshot["client_disconnected"] or not snapshot["client_connected"]:
                return False
            time.sleep(0.05)
        return False


class TransportStreamState:
    def __init__(
        self,
        queue_max_chunks: int,
        sample_rate: int = 48_000,
        stop_on_client_disconnect: bool = True,
        access_token: str | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.stop_on_client_disconnect = stop_on_client_disconnect
        self.access_token = access_token
        self.ts_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=queue_max_chunks)
        self.stats = StreamStats()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()

    def update(self, **updates: Any) -> None:
        with self.lock:
            for key, value in updates.items():
                setattr(self.stats, key, value)
            self.stats.output_queue_depth = self.ts_queue.qsize()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            data = asdict(self.stats)
            data["sampleRate"] = self.sample_rate
            data["stopOnClientDisconnect"] = self.stop_on_client_disconnect
            data["outputQueueDepth"] = self.ts_queue.qsize()
            data["uptimeSeconds"] = time.time() - self.stats.started_at
            return data

    def put_ts(self, data: bytes) -> None:
        while not self.stop_event.is_set():
            try:
                self.ts_queue.put(data, timeout=0.1)
                with self.lock:
                    self.stats.output_bytes += len(data)
                    self.stats.output_queue_depth = self.ts_queue.qsize()
                return
            except queue.Full:
                self.update(output_queue_depth=self.ts_queue.qsize())

    def finish(self, final_state: str = "finished") -> None:
        self.update(eof=True, state=final_state)
        while True:
            try:
                self.ts_queue.put(STREAM_END, timeout=0.1)
                return
            except queue.Full:
                if self.stop_event.is_set():
                    return

    def wait_until_drained(self, timeout_seconds: float) -> bool:
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            snapshot = self.snapshot()
            if snapshot["stream_drained"]:
                return True
            if snapshot["client_disconnected"] or not snapshot["client_connected"]:
                return False
            time.sleep(0.05)
        return False


class KaraokeHttpServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], state: AudioStreamState) -> None:
        super().__init__(server_address, KaraokeStreamHandler)
        self.state = state


class KaraokeTsHttpServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], state: TransportStreamState) -> None:
        super().__init__(server_address, KaraokeTsStreamHandler)
        self.state = state


class KaraokeStreamHandler(BaseHTTPRequestHandler):
    server: KaraokeHttpServer

    def do_OPTIONS(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        if self.path in ("/", "/status"):
            self.send_status()
            return
        if self.path == "/stream.wav":
            self.send_stream()
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_status(self) -> None:
        payload = json.dumps(self.server.state.snapshot(), indent=2).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)

    def send_stream(self) -> None:
        state = self.server.state
        state.update(client_connected=True, client_disconnected=False)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Cache-Control", "no-store")
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(wav_stream_header(state.sample_rate, state.channel_count))

        try:
            while True:
                try:
                    item = state.audio_queue.get(timeout=0.5)
                except queue.Empty:
                    if state.stop_event.is_set() and state.audio_queue.empty():
                        break
                    continue
                if item is STREAM_END:
                    state.update(stream_drained=True)
                    break
                self.wfile.write(item)  # type: ignore[arg-type]
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            state.update(client_disconnected=True)
        finally:
            state.stop_event.set()

    def send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range")


class KaraokeTsStreamHandler(BaseHTTPRequestHandler):
    server: KaraokeTsHttpServer

    def do_OPTIONS(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        if not self.is_authorized():
            self.send_json_error(HTTPStatus.UNAUTHORIZED, "Authentication required")
            return
        parsed_path = self.path.split("?", 1)[0]
        if parsed_path in ("/", "/status"):
            self.send_status()
            return
        if parsed_path == "/stream.ts":
            self.send_stream()
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def log_message(self, format: str, *args: Any) -> None:
        return

    def send_status(self) -> None:
        payload = json.dumps(self.server.state.snapshot(), indent=2).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)

    def send_stream(self) -> None:
        state = self.server.state
        state.update(client_connected=True, client_disconnected=False)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "video/MP2T")
        self.send_header("Cache-Control", "no-store")
        self.send_cors_headers()
        self.end_headers()

        try:
            while True:
                try:
                    item = state.ts_queue.get(timeout=0.5)
                except queue.Empty:
                    if state.stop_event.is_set() and state.ts_queue.empty():
                        break
                    continue
                if item is STREAM_END:
                    state.update(stream_drained=True)
                    break
                self.wfile.write(item)  # type: ignore[arg-type]
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            state.update(client_disconnected=True)
        finally:
            if state.stop_on_client_disconnect:
                state.stop_event.set()

    def send_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin == "app://kapp":
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Range, X-Kapp-Token")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range")

    def is_authorized(self) -> bool:
        expected = self.server.state.access_token
        return not expected or self.headers.get("X-Kapp-Token") == expected

    def send_json_error(self, status: HTTPStatus, message: str) -> None:
        payload = json.dumps({"error": message}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)


def wav_stream_header(sample_rate: int, channel_count: int) -> bytes:
    bits_per_sample = 16
    byte_rate = sample_rate * channel_count * bits_per_sample // 8
    block_align = channel_count * bits_per_sample // 8
    unknown_size = 0xFFFFFFFF
    return b"".join(
        [
            b"RIFF",
            struct.pack("<I", unknown_size),
            b"WAVE",
            b"fmt ",
            struct.pack("<IHHIIHH", 16, 1, channel_count, sample_rate, byte_rate, block_align, bits_per_sample),
            b"data",
            struct.pack("<I", unknown_size),
        ]
    )


def pcm_float_to_s16le(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2", copy=False)
    return pcm.tobytes()


def serve_in_thread(state: AudioStreamState, host: str, port: int) -> tuple[KaraokeHttpServer, threading.Thread]:
    server = KaraokeHttpServer((host, port), state)
    actual_host, actual_port = server.server_address
    state.update(stream_url=f"http://{actual_host}:{actual_port}/stream.wav")
    thread = threading.Thread(target=server.serve_forever, name="karaoke-http-server", daemon=True)
    thread.start()
    return server, thread


def serve_ts_in_thread(
    state: TransportStreamState,
    host: str,
    port: int,
) -> tuple[KaraokeTsHttpServer, threading.Thread]:
    server = KaraokeTsHttpServer((host, port), state)
    actual_host, actual_port = server.server_address
    state.update(stream_url=f"http://{actual_host}:{actual_port}/stream.ts")
    thread = threading.Thread(target=server.serve_forever, name="karaoke-ts-http-server", daemon=True)
    thread.start()
    return server, thread
