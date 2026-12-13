"""CLI for video passthrough plus processed audio muxing over localhost."""

from __future__ import annotations

import argparse
import ctypes
import errno
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, BinaryIO, Protocol

import numpy as np

from karaoke_app.benchmark_streaming_ingestion import ProducerStats, StreamingWindowAssembler, put_with_stop
from karaoke_app.ingestion import PcmChunk, extend_ffmpeg_http_options, stream_audio_pcm_chunks
from karaoke_app.lyrics import fetch_ytdlp_caption_lyrics
from karaoke_app.processing import (
    AdaptiveOverlapEmitter,
    AdaptivePcmWindow,
    AdaptiveStreamingWindowAssembler,
    AudioSeparatorProcessor,
    OnlineOverlapEmitter,
    PcmWindow,
    fit_frame_count,
    seconds_to_frames,
)
from karaoke_app.source_resolver import ResolvedAvMediaSource, build_ytdlp_stdout_command, resolve_av_media_url
from karaoke_app.stream_output import TransportStreamState, pcm_float_to_s16le, serve_ts_in_thread


DEFAULT_URL = "https://www.youtube.com/watch?v=AEVaK0e1kTE"
AUDIO_PIPE_END = object()
BYTE_STREAM_END = object()


def main() -> None:
    args = parse_args()
    session = VideoStreamSession(args)
    session.start()
    stream_url = session.stream_url
    status_url = session.status_url
    print(f"Stream URL: {stream_url}")
    print(f"Status URL: {status_url}")
    print("Open the stream URL in VLC, or rerun with --launch-vlc.")

    try:
        while session.is_running and not session.state.stop_event.is_set():
            time.sleep(args.status_interval_seconds)
            print_status(session.snapshot())
    except KeyboardInterrupt:
        print("Stopping stream...")
    finally:
        session.stop(stop_vlc=args.stop_vlc_on_exit)


class VideoStreamSession:
    def __init__(self, args: argparse.Namespace, processor: AudioSeparatorProcessor | None = None) -> None:
        self.args = args
        self.processor = processor
        self.state = TransportStreamState(
            queue_max_chunks=args.output_queue_chunks,
            sample_rate=args.sample_rate,
            stop_on_client_disconnect=args.stop_on_client_disconnect,
            access_token=getattr(args, "access_token", None),
        )
        self.server: Any | None = None
        self.server_thread: threading.Thread | None = None
        self.pipeline_thread: threading.Thread | None = None
        self.vlc_process: subprocess.Popen[Any] | None = None
        self._started = False
        self._stopped = False
        self._lock = threading.Lock()

    @property
    def stream_url(self) -> str:
        return str(self.state.snapshot().get("stream_url") or "")

    @property
    def status_url(self) -> str:
        return self.stream_url.replace("/stream.ts", "/status")

    @property
    def is_running(self) -> bool:
        return self.pipeline_thread is not None and self.pipeline_thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("Video stream session has already been started.")
            self.server, self.server_thread = serve_ts_in_thread(self.state, self.args.host, self.args.port)
            self.pipeline_thread = threading.Thread(
                target=run_pipeline,
                args=(self.args, self.state, self.processor),
                daemon=True,
            )
            self.pipeline_thread.start()
            if self.args.launch_vlc:
                self.vlc_process = launch_vlc(self.stream_url, self.args.vlc, self.args.vlc_fullscreen)
            self._started = True

    def stop(self, stop_vlc: bool = True) -> None:
        with self._lock:
            if self._stopped:
                return
            if self.is_running:
                self.state.stop_event.set()
            self.state.finish()
            self.state.wait_until_drained(self.args.drain_timeout_seconds)
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
            if self.server_thread is not None:
                self.server_thread.join(timeout=5.0)
            if self.pipeline_thread is not None:
                self.pipeline_thread.join(timeout=5.0)
            if self.vlc_process is not None and stop_vlc and self.vlc_process.poll() is None:
                self.vlc_process.terminate()
            self._stopped = True

    def snapshot(self) -> dict[str, Any]:
        data = self.state.snapshot()
        data["sessionRunning"] = self.is_running
        data["sessionStopped"] = self._stopped
        data["statusUrl"] = self.status_url
        return data


class ProcessStdinAudioSink:
    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.stream = process.stdin

    def write(self, data: bytes) -> None:
        if self.stream is None:
            raise RuntimeError("Muxer stdin was not available.")
        self.stream.write(data)
        self.stream.flush()

    def close(self) -> None:
        safe_close_stream(self.stream)
        self.stream = None


class AudioPipeSink(Protocol):
    path: str

    def start_connect(self) -> None: ...

    def wait_connected(self, timeout_seconds: float = 10.0) -> None: ...

    def write(self, data: bytes) -> None: ...

    def close(self) -> None: ...


class WindowsNamedPipeAudioSink:
    def __init__(self, label: str = "cleaned", connection_timeout_seconds: float = 45.0) -> None:
        if os.name != "nt":
            raise RuntimeError("Named-pipe audio input is currently implemented for Windows only.")
        self.label = label
        self.connection_timeout_seconds = connection_timeout_seconds
        self.path = rf"\\.\pipe\karaoke-{label}-{uuid.uuid4().hex}"
        self._handle = create_windows_named_pipe(self.path)
        self._stream: BinaryIO | None = None
        self._connect_error: BaseException | None = None
        self._connected = threading.Event()
        self._thread = threading.Thread(target=self._connect, name=f"karaoke-{label}-pipe-connect", daemon=True)

    def start_connect(self) -> None:
        self._thread.start()

    def wait_connected(self, timeout_seconds: float = 10.0) -> None:
        if not self._connected.wait(timeout_seconds):
            raise RuntimeError(f"Timed out waiting for FFmpeg to open {self.label} pipe {self.path}.")
        if self._connect_error is not None:
            raise RuntimeError(f"Failed to connect {self.label} pipe: {self._connect_error}") from self._connect_error

    def write(self, data: bytes) -> None:
        if self._stream is None:
            self.wait_connected(self.connection_timeout_seconds)
        if self._stream is None:
            raise RuntimeError(f"{self.label.capitalize()} named pipe connection completed without a stream.")
        self._stream.write(data)
        self._stream.flush()

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
            self._stream = None
        elif self._handle:
            close_windows_handle(self._handle)
            self._handle = 0

    def _connect(self) -> None:
        try:
            connect_windows_named_pipe(self._handle)
            import msvcrt

            fd = msvcrt.open_osfhandle(self._handle, os.O_WRONLY)
            self._handle = 0
            self._stream = os.fdopen(fd, "wb", buffering=0)
        except BaseException as exc:  # noqa: BLE001 - surfaced through wait_connected.
            self._connect_error = exc
        finally:
            self._connected.set()


class PosixFifoAudioSink:
    """Feed an FFmpeg input through a private, memory-backed POSIX FIFO."""

    def __init__(self, label: str = "cleaned", connection_timeout_seconds: float = 45.0) -> None:
        if os.name == "nt" or not hasattr(os, "mkfifo"):
            raise RuntimeError("POSIX FIFO audio input is unavailable on this platform.")
        self.label = label
        self.connection_timeout_seconds = connection_timeout_seconds
        self._directory = Path(tempfile.mkdtemp(prefix=f"kapp-{label}-"))
        self.path = str(self._directory / "audio.fifo")
        os.mkfifo(self.path, mode=0o600)
        self._stream: BinaryIO | None = None
        self._connect_error: BaseException | None = None
        self._connected = threading.Event()
        self._started = False
        self._closing = False
        self._lock = threading.RLock()
        self._thread = threading.Thread(target=self._connect, name=f"kapp-{label}-fifo-connect", daemon=True)

    def start_connect(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._thread.start()

    def wait_connected(self, timeout_seconds: float = 10.0) -> None:
        if not self._connected.wait(timeout_seconds):
            raise RuntimeError(f"Timed out waiting for FFmpeg to open {self.label} FIFO {self.path}.")
        if self._connect_error is not None:
            raise RuntimeError(f"Failed to connect {self.label} FIFO: {self._connect_error}") from self._connect_error

    def write(self, data: bytes) -> None:
        if self._stream is None:
            self.wait_connected(self.connection_timeout_seconds)
        if self._stream is None:
            raise RuntimeError(f"{self.label.capitalize()} FIFO connection completed without a stream.")
        self._stream.write(data)
        self._stream.flush()

    def close(self) -> None:
        with self._lock:
            if self._closing:
                return
            self._closing = True
            stream = self._stream
            self._stream = None
            started = self._started
        safe_close_stream(stream)

        # Opening a temporary reader releases a writer thread that is still
        # blocked in open() because FFmpeg exited before consuming the FIFO.
        unblock_fd: int | None = None
        if started and not self._connected.is_set():
            try:
                unblock_fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
                self._thread.join(timeout=2.0)
            except OSError:
                pass
            finally:
                if unblock_fd is not None:
                    os.close(unblock_fd)
        elif started:
            self._thread.join(timeout=2.0)
        self._cleanup()

    def _connect(self) -> None:
        fd: int | None = None
        try:
            fd = os.open(self.path, os.O_WRONLY)
            with self._lock:
                if self._closing:
                    os.close(fd)
                    fd = None
                else:
                    self._stream = os.fdopen(fd, "wb", buffering=0)
                    fd = None
        except BaseException as exc:  # noqa: BLE001 - surfaced through wait_connected.
            with self._lock:
                if not self._closing:
                    self._connect_error = exc
        finally:
            if fd is not None:
                os.close(fd)
            self._connected.set()

    def _cleanup(self) -> None:
        try:
            Path(self.path).unlink(missing_ok=True)
            self._directory.rmdir()
        except OSError:
            shutil.rmtree(self._directory, ignore_errors=True)


def create_audio_pipe_sink(label: str, timeout_seconds: float) -> AudioPipeSink:
    """Create the platform pipe used for FFmpeg's independent audio inputs."""
    if os.name == "nt":
        return WindowsNamedPipeAudioSink(label, timeout_seconds)
    return PosixFifoAudioSink(label, timeout_seconds)


class SharedYtDlpAudioSource:
    """Fan one yt-dlp audio stream into the original and ML decode paths."""

    def __init__(
        self,
        args: argparse.Namespace,
        resolved: ResolvedAvMediaSource,
        state: TransportStreamState,
        pipeline_started_at: float,
    ) -> None:
        if not resolved.audio.format_id:
            raise RuntimeError("No audio-only format was available for shared yt-dlp audio.")
        self.args = args
        self.resolved = resolved
        self.state = state
        self.pipeline_started_at = pipeline_started_at
        max_chunks = max(2, args.audio_source_queue_chunks)
        self.original_pcm_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=max_chunks)
        self.decode_queue: queue.Queue[bytes | object] = queue.Queue(maxsize=max_chunks)
        self.fetcher: subprocess.Popen[bytes] | None = None
        self.fanout_thread: threading.Thread | None = None
        self.original_writer_thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self._first_bytes = threading.Event()
        self._fetch_complete = threading.Event()

    def start(self) -> None:
        self.state.update(producer_stage="starting_audio_fetch")
        command = build_ytdlp_stdout_command(
            self.resolved.original_url,
            str(self.resolved.audio.format_id),
            yt_dlp_path=self.args.yt_dlp,
            use_ffmpeg_downloader=self.args.ytdlp_downloader_ffmpeg,
        )
        self.fetcher = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.state.update(producer_stage="waiting_audio_bytes")
        self.fanout_thread = threading.Thread(
            target=self._fanout,
            name="karaoke-ytdlp-audio-fanout",
            daemon=True,
        )
        self.fanout_thread.start()

    def attach_original_sink(self, sink: AudioPipeSink) -> None:
        self.original_writer_thread = threading.Thread(
            target=self._write_original,
            args=(sink,),
            name="karaoke-original-audio-writer",
            daemon=True,
        )
        self.original_writer_thread.start()

    def wait_for_first_bytes(self, timeout_seconds: float) -> None:
        if self._first_bytes.wait(timeout_seconds):
            self._raise_if_failed()
            return
        self._raise_if_failed()
        return_code = self.fetcher.poll() if self.fetcher is not None else None
        raise RuntimeError(
            f"Audio startup timed out after {timeout_seconds:.1f}s waiting for first yt-dlp bytes "
            f"(fetcher exit={return_code})."
        )

    def wait_until_fetched(self, timeout_seconds: float) -> None:
        if not self._fetch_complete.wait(timeout_seconds):
            self._raise_if_failed()
            raise RuntimeError(
                f"Audio startup timed out after {timeout_seconds:.1f}s while buffering the shared audio source."
            )
        self._raise_if_failed()
        self.state.update(producer_stage="audio_fetch_ready")

    def iter_pcm_chunks(self):
        ffmpeg = self.args.ffmpeg or shutil.which("ffmpeg")
        if ffmpeg is None:
            raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-vn",
            "-ac",
            "2",
            "-ar",
            str(self.args.sample_rate),
            "-f",
            "f32le",
            "pipe:1",
        ]
        decoder = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if decoder.stdout is None or decoder.stdin is None:
            decoder.kill()
            raise RuntimeError("FFmpeg shared-audio decoder pipes were unavailable.")
        pump = threading.Thread(
            target=self._pump_decoder_input,
            args=(decoder,),
            name="karaoke-shared-audio-decoder-input",
            daemon=True,
        )
        pump.start()
        self.state.update(producer_stage="decoding_pcm")

        bytes_per_frame = 2 * np.dtype(np.float32).itemsize
        bytes_per_chunk = self.args.chunk_frames * bytes_per_frame
        chunk_index = 0
        next_frame = 0
        try:
            while not self.state.stop_event.is_set():
                data = decoder.stdout.read(bytes_per_chunk)
                if not data:
                    break
                usable = (len(data) // bytes_per_frame) * bytes_per_frame
                if usable == 0:
                    continue
                samples = np.frombuffer(data[:usable], dtype=np.float32).reshape((-1, 2)).copy()
                self._put_bytes(self.original_pcm_queue, data[:usable])
                if chunk_index == 0:
                    self.state.update(
                        first_pcm_chunk_ms=(time.perf_counter() - self.pipeline_started_at) * 1000.0,
                        producer_stage="waiting_first_window",
                    )
                yield PcmChunk(index=chunk_index, start_frame=next_frame, samples=samples)
                chunk_index += 1
                next_frame += samples.shape[0]

            decoder_return = decoder.wait(timeout=self.args.muxer_shutdown_timeout_seconds)
            pump.join(timeout=self.args.muxer_shutdown_timeout_seconds)
            self._raise_if_failed()
            if decoder_return != 0 and not self.state.stop_event.is_set():
                stderr = decoder.stderr.read() if decoder.stderr is not None else b""
                detail = stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Shared audio FFmpeg decoder exited {decoder_return}: {detail}")
        finally:
            self._signal_end(self.original_pcm_queue)
            if decoder.poll() is None:
                decoder.kill()
            safe_close_stream(decoder.stdin)
            safe_close_stream(decoder.stdout)
            safe_close_stream(decoder.stderr)

    def finish(self, timeout_seconds: float) -> None:
        for thread in (self.fanout_thread, self.original_writer_thread):
            if thread is not None:
                thread.join(timeout=timeout_seconds)
        self._raise_if_failed()
        if self.fetcher is not None and self.fetcher.poll() is None:
            raise RuntimeError("Shared yt-dlp audio fetcher did not exit at media EOF.")

    def stop(self) -> None:
        if self.fetcher is not None and self.fetcher.poll() is None:
            self.fetcher.kill()
        self._signal_end(self.original_pcm_queue)
        self._signal_end(self.decode_queue)

    def _fanout(self) -> None:
        assert self.fetcher is not None
        if self.fetcher.stdout is None:
            self.error = RuntimeError("Shared yt-dlp audio stdout was unavailable.")
            self._finish_queues()
            return
        try:
            while not self.state.stop_event.is_set():
                data = self.fetcher.stdout.read(64 * 1024)
                if not data:
                    break
                if not self._first_bytes.is_set():
                    self._first_bytes.set()
                    self.state.update(
                        first_compressed_audio_ms=(time.perf_counter() - self.pipeline_started_at) * 1000.0
                    )
                snapshot = self.state.snapshot()
                self.state.update(shared_audio_bytes=int(snapshot.get("shared_audio_bytes") or 0) + len(data))
                self._put_bytes(self.decode_queue, data)
            return_code = self.fetcher.wait()
            if return_code not in (0, 120) and not self.state.stop_event.is_set():
                stderr = self.fetcher.stderr.read() if self.fetcher.stderr is not None else b""
                detail = stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Shared yt-dlp audio fetch failed ({return_code}): {detail}")
        except BaseException as exc:  # noqa: BLE001 - relayed to pipeline consumer.
            self.error = exc
        finally:
            safe_close_stream(self.fetcher.stdout)
            safe_close_stream(self.fetcher.stderr)
            self._finish_queues()
            self._fetch_complete.set()

    def _write_original(self, sink: AudioPipeSink) -> None:
        try:
            sink.wait_connected(self.args.media_start_timeout_seconds)
            while not self.state.stop_event.is_set():
                item = self.original_pcm_queue.get(timeout=self.args.consumer_timeout_seconds)
                if item is BYTE_STREAM_END:
                    break
                sink.write(item)
                snapshot = self.state.snapshot()
                self.state.update(
                    original_audio_bytes_written=int(snapshot.get("original_audio_bytes_written") or 0)
                    + len(item)
                )
        except queue.Empty:
            self.error = RuntimeError("Timed out waiting for shared original-audio bytes.")
        except BaseException as exc:  # noqa: BLE001 - relayed to pipeline owner.
            if not self.state.stop_event.is_set():
                self.error = exc
        finally:
            sink.close()

    def _pump_decoder_input(self, decoder: subprocess.Popen[bytes]) -> None:
        assert decoder.stdin is not None
        try:
            while not self.state.stop_event.is_set():
                item = self.decode_queue.get(timeout=self.args.consumer_timeout_seconds)
                if item is BYTE_STREAM_END:
                    break
                decoder.stdin.write(item)
                decoder.stdin.flush()
        except queue.Empty:
            self.error = RuntimeError("Timed out waiting for shared audio decoder bytes.")
        except BaseException as exc:  # noqa: BLE001 - relayed to decoder consumer.
            if not self.state.stop_event.is_set() and not is_muxer_pipe_error(exc):
                self.error = exc
        finally:
            safe_close_stream(decoder.stdin)

    def _put_bytes(self, target: queue.Queue[bytes | object], data: bytes) -> None:
        while not self.state.stop_event.is_set():
            try:
                target.put(data, timeout=0.1)
                return
            except queue.Full:
                self._raise_if_failed()

    def _finish_queues(self) -> None:
        self._signal_end(self.decode_queue)

    def _signal_end(self, target: queue.Queue[bytes | object]) -> None:
        while not self.state.stop_event.is_set():
            try:
                target.put(BYTE_STREAM_END, timeout=0.1)
                return
            except queue.Full:
                continue

    def _raise_if_failed(self) -> None:
        if self.error is not None:
            raise RuntimeError(f"Shared audio source failed: {self.error}") from self.error


class MuxerRuntime:
    def __init__(
        self,
        process: subprocess.Popen[bytes],
        audio_sink: ProcessStdinAudioSink | AudioPipeSink,
        media_fetchers: list[subprocess.Popen[bytes]] | None = None,
        media_bridge_threads: list[threading.Thread] | None = None,
        auxiliary_sinks: list[AudioPipeSink] | None = None,
        shared_audio_source: SharedYtDlpAudioSource | None = None,
        media_started: threading.Event | None = None,
    ) -> None:
        self.process = process
        self.audio_sink = audio_sink
        self.media_fetchers = media_fetchers or []
        self.media_bridge_threads = media_bridge_threads or []
        self.auxiliary_sinks = auxiliary_sinks or []
        self.shared_audio_source = shared_audio_source
        self.media_started = media_started

    def close_audio(self) -> None:
        self.audio_sink.close()

    def stop(self) -> None:
        self.close_audio()
        for sink in self.auxiliary_sinks:
            sink.close()
        for fetcher in self.media_fetchers:
            if fetcher.poll() is None:
                fetcher.kill()
        if self.shared_audio_source is not None:
            self.shared_audio_source.stop()
        if self.process.poll() is None:
            self.process.kill()

    def wait_for_media_start(self, timeout_seconds: float) -> None:
        if self.media_started is None:
            return
        deadline = time.perf_counter() + timeout_seconds
        while not self.media_started.is_set():
            failed = [fetcher.returncode for fetcher in self.media_fetchers if fetcher.poll() is not None]
            if failed:
                raise RuntimeError(f"yt-dlp media fetcher exited before mux media start: {failed}.")
            if time.perf_counter() >= deadline:
                raise RuntimeError(f"Timed out waiting {timeout_seconds:.1f}s for yt-dlp media bytes.")
            time.sleep(0.05)


def create_windows_named_pipe(path: str) -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_named_pipe = kernel32.CreateNamedPipeW
    create_named_pipe.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    create_named_pipe.restype = ctypes.c_void_p
    pipe_access_outbound = 0x00000002
    pipe_type_byte = 0x00000000
    pipe_wait = 0x00000000
    handle = create_named_pipe(
        path,
        pipe_access_outbound,
        pipe_type_byte | pipe_wait,
        1,
        1 << 20,
        1 << 20,
        0,
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def connect_windows_named_pipe(handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    connect_named_pipe = kernel32.ConnectNamedPipe
    connect_named_pipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    connect_named_pipe.restype = ctypes.c_int
    result = connect_named_pipe(ctypes.c_void_p(handle), None)
    if result:
        return
    error = ctypes.get_last_error()
    error_pipe_connected = 535
    if error != error_pipe_connected:
        raise ctypes.WinError(error)


def close_windows_handle(handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle(ctypes.c_void_p(handle))


def run_pipeline(
    args: argparse.Namespace,
    state: TransportStreamState,
    warmed_processor: AudioSeparatorProcessor | None = None,
) -> None:
    pipeline_started_at = time.perf_counter()
    muxer_runtime: MuxerRuntime | None = None
    shared_audio_source: SharedYtDlpAudioSource | None = None
    producer_stats_holder: dict[str, ProducerStats] = {}

    try:
        state.update(state="resolving", source_kind="url", source_url=args.url)
        resolve_started = time.perf_counter()
        resolved = resolve_av_media_url(args.url, yt_dlp_path=args.yt_dlp, max_video_height=args.max_video_height)
        state.update(
            source_title=resolved.title,
            source_performer=resolved.performer,
            source_thumbnail_url=resolved.thumbnail_url,
            source_duration_seconds=resolved.duration,
            resolve_latency_ms=(time.perf_counter() - resolve_started) * 1000.0,
            resolved_audio_format=resolved.audio.format_id,
            resolved_video_format=resolved.video.format_id,
            resolved_mux_format=(
                resolved.mux.format_id
                if args.media_input_mode == "direct" and resolved.mux is not None
                else None
            ),
            audio_track_count=2,
            original_audio_track_enabled=True,
            preferred_audio_mode=args.audio_mode,
        )
        lyrics = fetch_ytdlp_caption_lyrics(
            subtitles=resolved.subtitles,
            automatic_captions=resolved.automatic_captions,
        )
        state.update(
            lyrics_status=lyrics.status,
            lyrics_source=lyrics.source,
            lyrics_synced=lyrics.synced_lyrics,
            lyrics_plain=lyrics.plain_lyrics,
            lyrics_lookup_latency_ms=lyrics.lookup_latency_ms,
            lyrics_cached_latency_ms=lyrics.cached_latency_ms,
            lyrics_search_latency_ms=lyrics.search_latency_ms,
            lyrics_error=lyrics.error,
        )

        processor = warmed_processor or AudioSeparatorProcessor(
            models_dir=args.models_dir,
            model_name=args.model,
            sample_rate=args.sample_rate,
            providers=providers_for_mode(args.inference_provider, args.coreml_cache_dir),
        )
        if warmed_processor is None:
            state.update(state="warming_model", model_name=processor.model_name, providers=processor.providers)
            processor.warm_up(args.window_seconds)
        else:
            state.update(model_name=processor.model_name, providers=processor.providers)
        state.update(warmup_latency_ms=processor.warmup_latency_ms)

        chunk_queue: queue.Queue[PcmChunk | ProducerStats] = queue.Queue(maxsize=args.input_queue_chunks)
        if args.media_input_mode == "ytdlp-pipe":
            shared_audio_source = SharedYtDlpAudioSource(args, resolved, state, pipeline_started_at)
            shared_audio_source.start()
        producer = threading.Thread(
            target=produce_audio_chunks,
            args=(
                args,
                resolved,
                chunk_queue,
                state.stop_event,
                pipeline_started_at,
                producer_stats_holder,
                shared_audio_source,
            ),
            daemon=True,
        )
        validate_inference_window_config(args)
        if args.adaptive_inference:
            assembler = AdaptiveStreamingWindowAssembler(
                args.sample_rate,
                args.window_seconds,
                args.hop_seconds,
                args.adaptive_max_context_seconds,
            )
            emitter = AdaptiveOverlapEmitter(seconds_to_frames(args.hop_seconds, args.sample_rate))
        else:
            assembler = StreamingWindowAssembler(args.sample_rate, args.window_seconds, args.hop_seconds)
            emitter = OnlineOverlapEmitter(seconds_to_frames(args.hop_seconds, args.sample_rate))
        state.update(
            adaptive_inference_enabled=args.adaptive_inference,
            adaptive_max_context_seconds=args.adaptive_max_context_seconds,
            current_inference_window_seconds=args.window_seconds,
            next_inference_window_seconds=args.window_seconds,
            fixed_overlap_seconds=args.hop_seconds,
            newly_committed_seconds=args.window_seconds - args.hop_seconds,
            adaptive_growth_reason="startup_baseline" if args.adaptive_inference else "feature_disabled",
        )
        producer.start()
        state.update(state="prebuffering_audio")

        stdout_thread: threading.Thread | None = None
        stderr_thread: threading.Thread | None = None
        if shared_audio_source is not None:
            shared_audio_source.wait_for_first_bytes(args.media_start_timeout_seconds)
            shared_audio_source.wait_until_fetched(args.media_start_timeout_seconds)
            muxer_runtime = start_muxer(args, resolved, state, shared_audio_source)
            muxer = muxer_runtime.process
            state.update(muxer_state="running")
            stdout_thread = threading.Thread(target=read_muxer_stdout, args=(muxer, state), daemon=True)
            stdout_thread.start()
            stderr_thread = threading.Thread(target=drain_muxer_stderr, args=(muxer, state), daemon=True)
            stderr_thread.start()

        first_audio = wait_for_processed_audio(
            args=args,
            state=state,
            chunk_queue=chunk_queue,
            assembler=assembler,
            emitter=emitter,
            processor=processor,
            pipeline_started_at=pipeline_started_at,
            producer_stats_holder=producer_stats_holder,
        )
        state.update(producer_stage="prebuffer_ready")

        if muxer_runtime is None:
            muxer_runtime = start_muxer(args, resolved, state)
            muxer = muxer_runtime.process
            stdout_thread = threading.Thread(target=read_muxer_stdout, args=(muxer, state), daemon=True)
            stdout_thread.start()
            stderr_thread = threading.Thread(target=drain_muxer_stderr, args=(muxer, state), daemon=True)
            stderr_thread.start()
        else:
            muxer = muxer_runtime.process
        state.update(state="muxing", muxer_state="running")

        latency_total = float(state.snapshot()["average_inference_latency_ms"]) * int(
            state.snapshot()["processed_windows"]
        )
        audio_pacer = RealtimeAudioPacer(
            args.sample_rate,
            args.audio_pipe_lead_seconds,
            enabled=not args.realtime_video,
        )
        audio_writer = MuxerAudioWriter(
            args,
            muxer_runtime,
            state,
            audio_pacer,
            max_chunks=args.audio_pipe_queue_chunks,
        )
        audio_writer.start()
        audio_writer.put(first_audio)

        media_wait_started_at = time.perf_counter()
        muxer_runtime.wait_for_media_start(args.media_start_timeout_seconds)
        state.update(media_start_wait_ms=(time.perf_counter() - media_wait_started_at) * 1000.0)

        continue_audio_pipeline(
            args=args,
            state=state,
            audio_writer=audio_writer,
            chunk_queue=chunk_queue,
            assembler=assembler,
            emitter=emitter,
            processor=processor,
            producer_stats_holder=producer_stats_holder,
            pipeline_started_at=pipeline_started_at,
            latency_total=latency_total,
        )

        for output in emitter.finish():
            audio_writer.put(pcm_float_to_s16le(output))
            state.update(output_frames=int(state.snapshot()["output_frames"]) + int(output.shape[0]))

        audio_writer.finish(args.muxer_shutdown_timeout_seconds)
        muxer.wait(timeout=args.muxer_shutdown_timeout_seconds)
        if stdout_thread is not None:
            wait_for_muxer_stdout(stdout_thread, state, args.muxer_shutdown_timeout_seconds)
        if stderr_thread is not None:
            stderr_thread.join(timeout=5.0)
        state.update(muxer_state=f"exited:{muxer.returncode}")
        if muxer.returncode != 0 and not state.stop_event.is_set():
            detail = str(state.snapshot().get("muxer_stderr_tail") or "").strip()
            raise RuntimeError(f"Muxer exited {muxer.returncode}: {detail}")
        producer.join(timeout=5.0)
        if shared_audio_source is not None:
            shared_audio_source.finish(args.muxer_shutdown_timeout_seconds)
        # Completion is only safe after the processed-audio writer has drained,
        # FFmpeg has exited, and its complete stdout stream has entered the
        # transport queue. STREAM_END is enqueued immediately after this marker.
        state.update(error=None, terminal_warning=None, media_completed=True)
        state.finish()
    except Exception as exc:  # noqa: BLE001 - surface through status.
        if muxer_runtime is not None:
            muxer_runtime.stop()
        elif shared_audio_source is not None:
            shared_audio_source.stop()
        finalize_pipeline_error(state, exc)


def finalize_pipeline_error(state: TransportStreamState, exc: BaseException) -> None:
    message = str(exc)
    if state.snapshot().get("media_completed"):
        state.update(state="finished", error=None, terminal_warning=message, muxer_state="terminal_warning")
        state.finish(final_state="finished")
        return
    state.update(
        state="error",
        error=message,
        terminal_warning=None,
        muxer_state="error",
        media_completed=False,
    )
    state.finish(final_state="error")


def wait_for_muxer_stdout(
    stdout_thread: threading.Thread,
    state: TransportStreamState,
    stop_timeout_seconds: float,
) -> None:
    """Preserve TS ordering by waiting until every muxer byte is queued."""

    while stdout_thread.is_alive() and not state.stop_event.is_set():
        stdout_thread.join(timeout=0.25)
    if stdout_thread.is_alive():
        stdout_thread.join(timeout=stop_timeout_seconds)
    if stdout_thread.is_alive():
        raise RuntimeError("Timed out while draining muxed transport output.")


def wait_for_processed_audio(
    args: argparse.Namespace,
    state: TransportStreamState,
    chunk_queue: queue.Queue[PcmChunk | ProducerStats],
    assembler: StreamingWindowAssembler | AdaptiveStreamingWindowAssembler,
    emitter: OnlineOverlapEmitter | AdaptiveOverlapEmitter,
    processor: AudioSeparatorProcessor,
    pipeline_started_at: float,
    producer_stats_holder: dict[str, ProducerStats],
) -> bytes:
    while not state.stop_event.is_set():
        try:
            item = chunk_queue.get(timeout=args.consumer_timeout_seconds)
        except queue.Empty as exc:
            stage = state.snapshot().get("producer_stage") or "unknown"
            raise RuntimeError(
                f"Audio startup timed out after {args.consumer_timeout_seconds:.1f}s during {stage}."
            ) from exc
        if isinstance(item, ProducerStats):
            producer_stats_holder["stats"] = item
            raise RuntimeError(item.error or "Audio source ended before first inference window.")

        state.update(input_queue_depth=chunk_queue.qsize())
        for window in assembler.append(item):
            return process_window_to_audio_bytes(
                args=args,
                state=state,
                processor=processor,
                emitter=emitter,
                window=window,
                assembler=assembler,
                pipeline_started_at=pipeline_started_at,
                latency_total=0.0,
                count_scheduling=False,
            )[0]
    raise RuntimeError("Stopped before prebuffering first processed audio chunk.")


def continue_audio_pipeline(
    args: argparse.Namespace,
    state: TransportStreamState,
    audio_writer: "MuxerAudioWriter",
    chunk_queue: queue.Queue[PcmChunk | ProducerStats],
    assembler: StreamingWindowAssembler | AdaptiveStreamingWindowAssembler,
    emitter: OnlineOverlapEmitter | AdaptiveOverlapEmitter,
    processor: AudioSeparatorProcessor,
    producer_stats_holder: dict[str, ProducerStats],
    pipeline_started_at: float,
    latency_total: float,
) -> None:
    producer_done = False
    while not producer_done and not state.stop_event.is_set():
        state.update(processing_stage="waiting_pcm_chunk")
        item = chunk_queue.get(timeout=args.consumer_timeout_seconds)
        if isinstance(item, ProducerStats):
            producer_done = True
            producer_stats_holder["stats"] = item
            if item.error:
                raise RuntimeError(item.error)
            if isinstance(assembler, AdaptiveStreamingWindowAssembler):
                final_window = assembler.finish_window()
                if final_window is not None:
                    state.update(processing_stage="inference")
                    audio_bytes, latency_total = process_window_to_audio_bytes(
                        args=args,
                        state=state,
                        processor=processor,
                        emitter=emitter,
                        window=final_window,
                        assembler=assembler,
                        pipeline_started_at=pipeline_started_at,
                        latency_total=latency_total,
                        count_scheduling=True,
                    )
                    state.update(processing_stage="queueing_cleaned_audio")
                    audio_writer.put(audio_bytes)
            continue

        state.update(input_queue_depth=chunk_queue.qsize())
        ready_windows = assembler.append(item)
        while ready_windows:
            for window in ready_windows:
                state.update(processing_stage="inference")
                audio_bytes, latency_total = process_window_to_audio_bytes(
                    args=args,
                    state=state,
                    processor=processor,
                    emitter=emitter,
                    window=window,
                    assembler=assembler,
                    pipeline_started_at=pipeline_started_at,
                    latency_total=latency_total,
                    count_scheduling=True,
                )
                state.update(processing_stage="queueing_cleaned_audio")
                audio_writer.put(audio_bytes)
                state.update(processing_stage="waiting_pcm_chunk")
                if args.max_windows is not None and int(state.snapshot()["processed_windows"]) >= args.max_windows:
                    return
            ready_windows = assembler.pop_ready_windows()


def process_window_to_audio_bytes(
    args: argparse.Namespace,
    state: TransportStreamState,
    processor: AudioSeparatorProcessor,
    emitter: OnlineOverlapEmitter | AdaptiveOverlapEmitter,
    window: PcmWindow | AdaptivePcmWindow,
    assembler: StreamingWindowAssembler | AdaptiveStreamingWindowAssembler,
    pipeline_started_at: float,
    latency_total: float,
    count_scheduling: bool,
) -> tuple[bytes, float]:
    if state.snapshot()["first_window_ready_ms"] is None:
        state.update(first_window_ready_ms=(time.perf_counter() - pipeline_started_at) * 1000.0)

    inference_started = time.perf_counter()
    processed = processor.process_window(window.samples)
    latency_ms = (time.perf_counter() - inference_started) * 1000.0
    processed = fit_frame_count(processed, int(window.samples.shape[0]))
    if isinstance(emitter, AdaptiveOverlapEmitter):
        if not isinstance(window, AdaptivePcmWindow):
            raise TypeError("Adaptive overlap emitter requires an adaptive PCM window.")
        outputs = emitter.push(processed, window)
    else:
        outputs = emitter.push(processed)
    if not outputs:
        return b"", latency_total

    output = outputs[0]
    snapshot = state.snapshot()
    processed_windows = int(snapshot["processed_windows"]) + 1
    latency_total += latency_ms
    warning = count_scheduling and latency_ms >= args.warning_threshold_ms
    failure = count_scheduling and latency_ms >= args.failure_threshold_ms
    adaptive_updates: dict[str, Any] = {}
    if isinstance(assembler, AdaptiveStreamingWindowAssembler) and not (
        isinstance(window, AdaptivePcmWindow) and window.final
    ):
        decision = assembler.complete_window(latency_ms / 1000.0)
        adaptive_updates = {
            "current_inference_window_seconds": decision.window_seconds,
            "next_inference_window_seconds": decision.next_window_seconds,
            "newly_committed_seconds": decision.committed_seconds,
            "decoded_input_wait_ms": decision.input_wait_seconds * 1000.0,
            "estimated_buffer_gain_seconds": decision.buffer_gain_seconds,
            "adaptive_growth_reason": decision.reason,
        }
    if snapshot["first_audio_chunk_ms"] is None:
        state.update(first_audio_chunk_ms=(time.perf_counter() - pipeline_started_at) * 1000.0)
    state.update(
        processed_windows=processed_windows,
        output_frames=int(snapshot["output_frames"]) + int(output.shape[0]),
        last_inference_latency_ms=latency_ms,
        max_inference_latency_ms=max(float(snapshot["max_inference_latency_ms"]), latency_ms),
        average_inference_latency_ms=latency_total / processed_windows,
        warning_count=int(snapshot["warning_count"]) + int(warning),
        underrun_count=int(snapshot["underrun_count"]) + int(failure),
        hard_failure_count=int(snapshot["hard_failure_count"]) + int(failure),
        **adaptive_updates,
    )
    return pcm_float_to_s16le(output), latency_total


def start_muxer(
    args: argparse.Namespace,
    resolved: ResolvedAvMediaSource,
    state: TransportStreamState,
    shared_audio_source: SharedYtDlpAudioSource | None = None,
) -> MuxerRuntime:
    if args.media_input_mode == "ytdlp-pipe":
        if shared_audio_source is None:
            raise RuntimeError("Shared yt-dlp audio source was not initialized.")
        return start_ytdlp_pipe_muxer(args, resolved, state, shared_audio_source)
    return start_direct_url_muxer(args, resolved)


def start_direct_url_muxer(args: argparse.Namespace, resolved: ResolvedAvMediaSource) -> MuxerRuntime:
    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    extend_ffmpeg_http_options(command, resolved.video.http_headers)
    if args.realtime_video:
        command.append("-re")
    command.extend(
        [
            "-i",
            resolved.video.stream_url,
            "-f",
            "s16le",
            "-ar",
            str(args.sample_rate),
            "-ac",
            "2",
            "-i",
            "pipe:0",
        ]
    )
    extend_ffmpeg_http_options(command, resolved.audio.http_headers)
    command.extend(["-i", resolved.audio.stream_url])
    audio_maps = ["-map", "1:a:0", "-map", "2:a:0"]
    command.extend(
        [
            "-map",
            "0:v:0",
            *audio_maps,
            "-metadata:s:a:0",
            "title=Instrumental",
            "-metadata:s:a:1",
            "title=Original",
            "-disposition:a:0",
            "default",
            "-disposition:a:1",
            "0",
            "-c:v",
            "copy",
            "-c:a:0",
            "aac",
            "-ar:a:0",
            str(args.sample_rate),
            "-ac:a:0",
            "2",
            "-b:a:0",
            args.audio_bitrate,
            "-c:a:1",
            "aac",
            "-ar:a:1",
            str(args.sample_rate),
            "-ac:a:1",
            "2",
            "-b:a:1",
            args.original_audio_bitrate,
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-f",
            "mpegts",
            "pipe:1",
        ]
    )
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return MuxerRuntime(process=process, audio_sink=ProcessStdinAudioSink(process))


def start_ytdlp_pipe_muxer(
    args: argparse.Namespace,
    resolved: ResolvedAvMediaSource,
    state: TransportStreamState,
    shared_audio_source: SharedYtDlpAudioSource,
) -> MuxerRuntime:
    if not resolved.video.format_id:
        raise RuntimeError("No H.264 video-only format was found for yt-dlp pipe muxing.")
    if not resolved.audio.format_id:
        raise RuntimeError("No audio-only format was found for yt-dlp pipe muxing.")

    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")

    original_audio_pipe = create_audio_pipe_sink("original-audio", args.media_start_timeout_seconds)
    cleaned_audio_pipe = create_audio_pipe_sink("cleaned-audio", args.media_start_timeout_seconds)
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    if args.realtime_video:
        command.append("-re")
    command.extend(
        [
            "-thread_queue_size",
            str(args.ffmpeg_input_queue_packets),
            "-i",
            "pipe:0",
            "-thread_queue_size",
            str(args.ffmpeg_input_queue_packets),
            "-f",
            "f32le",
            "-ar",
            str(args.sample_rate),
            "-ac",
            "2",
            "-i",
            original_audio_pipe.path,
            "-thread_queue_size",
            str(args.ffmpeg_input_queue_packets),
            "-f",
            "s16le",
            "-ar",
            str(args.sample_rate),
            "-ac",
            "2",
            "-i",
            cleaned_audio_pipe.path,
        ]
    )
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "2:a:0",
            "-map",
            "1:a:0",
            "-metadata:s:a:0",
            "title=Instrumental",
            "-metadata:s:a:1",
            "title=Original",
            "-disposition:a:0",
            "default",
            "-disposition:a:1",
            "0",
            "-c:v",
            "copy",
            "-c:a:0",
            "aac",
            "-ar:a:0",
            str(args.sample_rate),
            "-ac:a:0",
            "2",
            "-b:a:0",
            args.audio_bitrate,
            "-c:a:1",
            "aac",
            "-ar:a:1",
            str(args.sample_rate),
            "-ac:a:1",
            "2",
            "-b:a:1",
            args.original_audio_bitrate,
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-f",
            "mpegts",
            "pipe:1",
        ]
    )
    original_audio_pipe.start_connect()
    cleaned_audio_pipe.start_connect()
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    video_fetcher_command = build_ytdlp_stdout_command(
        resolved.original_url,
        resolved.video.format_id,
        yt_dlp_path=args.yt_dlp,
        use_ffmpeg_downloader=args.ytdlp_downloader_ffmpeg,
    )
    media_started = threading.Event()
    media_fetch_started_at = time.perf_counter()
    video_fetcher = subprocess.Popen(video_fetcher_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    video_sink = ProcessStdinAudioSink(process)
    video_bridge_thread = threading.Thread(
        target=bridge_fetcher_to_sink,
        args=(video_fetcher, video_sink, state, media_started, media_fetch_started_at, "video"),
        name="karaoke-ytdlp-video-bridge",
        daemon=True,
    )
    video_bridge_thread.start()
    shared_audio_source.attach_original_sink(original_audio_pipe)
    state.update(media_input_mode="ytdlp-pipe")
    return MuxerRuntime(
        process=process,
        audio_sink=cleaned_audio_pipe,
        media_fetchers=[video_fetcher],
        media_bridge_threads=[video_bridge_thread],
        auxiliary_sinks=[original_audio_pipe],
        shared_audio_source=shared_audio_source,
        media_started=media_started,
    )


def bridge_fetcher_to_sink(
    media_fetcher: subprocess.Popen[bytes],
    sink: ProcessStdinAudioSink | AudioPipeSink,
    state: TransportStreamState,
    media_started: threading.Event | None,
    media_fetch_started_at: float,
    label: str,
) -> None:
    if media_fetcher.stdout is None:
        state.update(error=f"yt-dlp {label} stdout was not available.", muxer_state="error")
        return
    try:
        while not state.stop_event.is_set():
            data = media_fetcher.stdout.read(64 * 1024)
            if not data:
                break
            if media_started is not None and not media_started.is_set():
                media_started.set()
                state.update(media_first_byte_ms=(time.perf_counter() - media_fetch_started_at) * 1000.0)
            if label == "video":
                snapshot = state.snapshot()
                state.update(video_input_bytes=int(snapshot.get("video_input_bytes") or 0) + len(data))
            sink.write(data)
            if label == "video":
                snapshot = state.snapshot()
                state.update(video_written_bytes=int(snapshot.get("video_written_bytes") or 0) + len(data))
    except OSError as exc:
        if not is_muxer_pipe_error(exc):
            state.update(error=f"yt-dlp {label} bridge failed: {exc}", muxer_state="error")
    finally:
        sink.close()
        safe_close_stream(media_fetcher.stdout)


def read_muxer_stdout(muxer: subprocess.Popen[bytes], state: TransportStreamState) -> None:
    if muxer.stdout is None:
        state.update(error="Muxer stdout was not available.", muxer_state="error")
        return
    try:
        while not state.stop_event.is_set():
            data = muxer.stdout.read(188 * 32)
            if not data:
                break
            state.put_ts(data)
    finally:
        if muxer.stdout is not None:
            muxer.stdout.close()


def drain_muxer_stderr(muxer: subprocess.Popen[bytes], state: TransportStreamState) -> None:
    if muxer.stderr is None:
        return
    tail = ""
    try:
        while not state.stop_event.is_set():
            data = muxer.stderr.read(4096)
            if not data:
                break
            tail = (tail + data.decode("utf-8", errors="replace"))[-4096:]
            state.update(muxer_stderr_tail=tail)
    finally:
        safe_close_stream(muxer.stderr)


class RealtimeAudioPacer:
    def __init__(self, sample_rate: int, lead_seconds: float, *, enabled: bool = True) -> None:
        self.sample_rate = sample_rate
        self.lead_seconds = max(0.0, lead_seconds)
        self.enabled = enabled
        self.started_at = time.perf_counter()
        self.frames_written = 0

    def wait_before_write(self, audio_bytes: bytes) -> None:
        frame_count = len(audio_bytes) // 4
        if not self.enabled:
            self.frames_written += frame_count
            return
        target_elapsed = max(0.0, (self.frames_written / self.sample_rate) - self.lead_seconds)
        remaining = target_elapsed - (time.perf_counter() - self.started_at)
        if remaining > 0:
            time.sleep(remaining)
        self.frames_written += frame_count


class MuxerAudioWriter:
    """Write processed hops independently so inference overlaps FFmpeg pacing."""

    def __init__(
        self,
        args: argparse.Namespace,
        muxer_runtime: MuxerRuntime,
        state: TransportStreamState,
        audio_pacer: RealtimeAudioPacer,
        *,
        max_chunks: int,
    ) -> None:
        self.args = args
        self.muxer_runtime = muxer_runtime
        self.state = state
        self.audio_pacer = audio_pacer
        self.queue: queue.Queue[bytes | object] = queue.Queue(maxsize=max(1, max_chunks))
        self.error: BaseException | None = None
        self._pending_frames = 0
        self._pending_frames_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="karaoke-mux-audio-writer", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def put(self, audio_bytes: bytes) -> None:
        if not audio_bytes:
            return
        frame_count = len(audio_bytes) // 4
        self._adjust_pending_frames(frame_count)
        while not self.state.stop_event.is_set():
            try:
                self._raise_if_failed()
            except BaseException:
                self._adjust_pending_frames(-frame_count)
                raise
            try:
                self.queue.put(audio_bytes, timeout=0.1)
                self.state.update(audio_pipe_queue_depth=self.queue.qsize())
                return
            except queue.Full:
                self.state.update(audio_pipe_queue_depth=self.queue.qsize())
        self._adjust_pending_frames(-frame_count)
        raise RuntimeError("Stopped while queueing processed audio for the muxer.")

    def finish(self, timeout_seconds: float) -> None:
        while not self.state.stop_event.is_set():
            self._raise_if_failed()
            try:
                self.queue.put(AUDIO_PIPE_END, timeout=0.1)
                break
            except queue.Full:
                self.state.update(audio_pipe_queue_depth=self.queue.qsize())
        # The writer is deliberately realtime-paced. Its queue can contain much
        # more playable audio than the teardown grace period, especially after
        # fast adaptive inference. Allow that valid media duration to play out,
        # then retain timeout_seconds as the actual no-progress grace period.
        drain_timeout_seconds = self.drain_timeout_seconds(timeout_seconds)
        self.thread.join(timeout=drain_timeout_seconds)
        if self.thread.is_alive():
            raise RuntimeError("Timed out while draining processed audio into the muxer.")
        self._raise_if_failed()

    def pending_audio_seconds(self) -> float:
        with self._pending_frames_lock:
            return self._pending_frames / self.args.sample_rate

    def drain_timeout_seconds(self, grace_seconds: float) -> float:
        return grace_seconds + self.pending_audio_seconds()

    def _adjust_pending_frames(self, amount: int) -> None:
        with self._pending_frames_lock:
            self._pending_frames = max(0, self._pending_frames + amount)

    def _run(self) -> None:
        try:
            while not self.state.stop_event.is_set():
                self.state.update(audio_writer_state="waiting_queue")
                item = self.queue.get()
                self.state.update(audio_pipe_queue_depth=self.queue.qsize())
                if item is AUDIO_PIPE_END:
                    break
                self.state.update(audio_writer_state="writing_pipe")
                write_audio_to_muxer(
                    self.args,
                    self.muxer_runtime,
                    item,
                    self.state,
                    self.audio_pacer,
                )
                self._adjust_pending_frames(-(len(item) // 4))
                snapshot = self.state.snapshot()
                self.state.update(
                    audio_writer_state="wrote_chunk",
                    cleaned_audio_chunks_written=int(snapshot.get("cleaned_audio_chunks_written") or 0) + 1,
                )
        except BaseException as exc:  # noqa: BLE001 - relay worker failure to pipeline.
            self.error = exc
        finally:
            self.muxer_runtime.close_audio()
            self.state.update(audio_pipe_queue_depth=0, audio_writer_state="closed")

    def _raise_if_failed(self) -> None:
        if self.error is not None:
            raise RuntimeError(f"Processed audio writer failed: {self.error}") from self.error


def write_audio_to_muxer(
    args: argparse.Namespace,
    muxer_runtime: MuxerRuntime,
    audio_bytes: bytes,
    state: TransportStreamState,
    audio_pacer: RealtimeAudioPacer,
) -> None:
    if not audio_bytes:
        return
    try:
        audio_pacer.wait_before_write(audio_bytes)
        muxer_runtime.audio_sink.write(audio_bytes)
    except OSError as exc:
        if not is_muxer_pipe_error(exc):
            raise
        muxer = muxer_runtime.process
        stderr = read_muxer_stderr_if_exited(muxer).strip()
        return_code = muxer.poll()
        detail = stderr or str(exc)
        if return_code is not None:
            detail = f"muxer exited {return_code}: {detail}"
        state.update(error=detail, muxer_state="error")
        raise


def is_muxer_pipe_error(exc: OSError) -> bool:
    return isinstance(exc, BrokenPipeError) or exc.errno in {errno.EINVAL, errno.EPIPE}


def read_muxer_stderr_if_exited(muxer: subprocess.Popen[bytes]) -> str:
    if muxer.poll() is None or muxer.stderr is None:
        return ""
    return muxer.stderr.read().decode("utf-8", errors="replace")


def produce_audio_chunks(
    args: argparse.Namespace,
    resolved: ResolvedAvMediaSource,
    chunk_queue: queue.Queue[PcmChunk | ProducerStats],
    stop_event: threading.Event,
    started_at: float,
    producer_stats_holder: dict[str, ProducerStats],
    shared_audio_source: SharedYtDlpAudioSource | None = None,
) -> None:
    chunks = 0
    frames = 0
    first_chunk_ms: float | None = None
    error: str | None = None
    try:
        if args.media_input_mode == "ytdlp-pipe":
            if shared_audio_source is None:
                raise RuntimeError("Shared yt-dlp audio source was not available to the PCM producer.")
            chunk_iter = shared_audio_source.iter_pcm_chunks()
        else:
            chunk_iter = stream_audio_pcm_chunks(
                source=resolved.audio.stream_url,
                sample_rate=args.sample_rate,
                channel_count=2,
                chunk_frames=args.chunk_frames,
                ffmpeg_path=args.ffmpeg,
                http_headers=resolved.audio.http_headers,
            )

        for chunk in chunk_iter:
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


def stream_ytdlp_audio_pcm_chunks(args: argparse.Namespace, resolved: ResolvedAvMediaSource):
    if not resolved.audio.format_id:
        raise RuntimeError("No audio format id was available for yt-dlp pipe decoding.")

    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")

    ytdlp_command = build_ytdlp_stdout_command(
        resolved.original_url,
        resolved.audio.format_id,
        yt_dlp_path=args.yt_dlp,
        use_ffmpeg_downloader=args.ytdlp_downloader_ffmpeg,
    )
    media_fetcher = subprocess.Popen(ytdlp_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if media_fetcher.stdout is None:
        raise RuntimeError("yt-dlp audio stdout was not available.")

    bytes_per_sample = np.dtype(np.float32).itemsize
    channel_count = 2
    bytes_per_frame = channel_count * bytes_per_sample
    bytes_per_chunk = args.chunk_frames * bytes_per_frame
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        "-vn",
        "-ac",
        str(channel_count),
        "-ar",
        str(args.sample_rate),
        "-f",
        "f32le",
        "pipe:1",
    ]
    decoder = subprocess.Popen(
        command,
        stdin=media_fetcher.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    safe_close_stream(media_fetcher.stdout)
    if decoder.stdout is None:
        raise RuntimeError("FFmpeg audio decoder stdout was not available.")

    chunk_index = 0
    next_frame = 0
    try:
        while True:
            data = decoder.stdout.read(bytes_per_chunk)
            if not data:
                break
            usable = (len(data) // bytes_per_frame) * bytes_per_frame
            if usable == 0:
                continue
            if usable != len(data):
                data = data[:usable]
            flat = np.frombuffer(data, dtype=np.float32)
            samples = flat.reshape((-1, channel_count)).copy()
            yield PcmChunk(index=chunk_index, start_frame=next_frame, samples=samples)
            chunk_index += 1
            next_frame += samples.shape[0]

        decoder_return = decoder.wait()
        media_return = media_fetcher.wait()
        if decoder_return != 0:
            stderr = decoder.stderr.read() if decoder.stderr is not None else b""
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ffmpeg pipe audio decode failed: {message}")
        if media_return not in (0, 120):
            stderr = media_fetcher.stderr.read() if media_fetcher.stderr is not None else b""
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"yt-dlp audio fetch failed: {message}")
    finally:
        if decoder.poll() is None:
            decoder.kill()
        if media_fetcher.poll() is None:
            media_fetcher.kill()
        safe_close_stream(decoder.stdout)
        safe_close_stream(decoder.stderr)
        safe_close_stream(media_fetcher.stderr)


def safe_close_stream(stream: BinaryIO | None) -> None:
    if stream is None:
        return
    try:
        stream.close()
    except OSError as exc:
        # Windows can report EINVAL when a child process has already closed an
        # inherited pipe handle. The subprocess is already being torn down.
        if exc.errno not in {errno.EINVAL, errno.EPIPE}:
            raise


def providers_for_mode(mode: str, coreml_cache_dir: Path | None = None) -> list[Any] | None:
    if mode == "cpu":
        return ["CPUExecutionProvider"]
    if mode == "dml":
        return ["DmlExecutionProvider", "CPUExecutionProvider"]
    if mode == "coreml":
        options = {
            "ModelFormat": "MLProgram",
            "MLComputeUnits": "ALL",
            "RequireStaticInputShapes": "0",
            "EnableOnSubgraphs": "0",
        }
        if coreml_cache_dir is not None:
            cache_path = coreml_cache_dir.expanduser().resolve()
            # ORT 1.23.2 constructs an NSURL with URLWithString from its
            # generated CoreML model path. Whitespace makes that return nil.
            if not any(character.isspace() for character in str(cache_path)):
                cache_path.mkdir(parents=True, exist_ok=True)
                options["ModelCacheDirectory"] = str(cache_path)
        return [("CoreMLExecutionProvider", options), "CPUExecutionProvider"]
    if mode == "auto":
        import onnxruntime as ort  # type: ignore[import-not-found]

        available = set(ort.get_available_providers())
        if "CoreMLExecutionProvider" in available:
            return providers_for_mode("coreml", coreml_cache_dir)
        if "DmlExecutionProvider" in available:
            return providers_for_mode("dml", coreml_cache_dir)
        if "CPUExecutionProvider" in available:
            return providers_for_mode("cpu", coreml_cache_dir)
    return None


def launch_vlc(stream_url: str, vlc_path: str | None, fullscreen: bool = True) -> subprocess.Popen[Any]:
    executable = vlc_path or r"C:\Program Files\VideoLAN\VLC\vlc.exe"
    command = [executable]
    if fullscreen:
        command.append("--fullscreen")
    command.append(stream_url)
    return subprocess.Popen(command)


def print_status(status: dict[str, Any]) -> None:
    print(
        "Status: "
        f"{status['state']} | "
        f"mux={status['muxer_state']} | "
        f"windows={status['processed_windows']} | "
        f"lastInference={status['last_inference_latency_ms']:.1f}ms | "
        f"avgInference={status['average_inference_latency_ms']:.1f}ms | "
        f"frames={status['output_frames']} | "
        f"bytes={status['output_bytes']} | "
        f"outQ={status['outputQueueDepth']} | "
        f"underruns={status['underrun_count']} | "
        f"error={status.get('error') or '-'}"
    )


def parse_args() -> argparse.Namespace:
    return create_arg_parser().parse_args()


def validate_inference_window_config(args: argparse.Namespace) -> None:
    if args.window_seconds < args.hop_seconds * 2.0:
        raise ValueError("--window-seconds must be at least twice --hop-seconds.")
    if args.adaptive_max_context_seconds < args.window_seconds:
        raise ValueError("--adaptive-max-context-seconds must be at least --window-seconds.")


def create_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Serve video passthrough plus processed karaoke audio.")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47810)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--inference-provider", choices=("auto", "dml", "coreml", "cpu"), default="auto")
    parser.add_argument("--coreml-cache-dir", type=Path, default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--chunk-frames", type=int, default=4_800)
    parser.add_argument("--window-seconds", type=float, default=2.0)
    parser.add_argument("--hop-seconds", type=float, default=1.0)
    parser.add_argument(
        "--adaptive-inference",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Adapt inference context to measured buffer gain (enabled by default).",
    )
    parser.add_argument(
        "--adaptive-max-context-seconds",
        type=float,
        default=20.0,
        help="Maximum adaptive inference context in seconds (default: 20).",
    )
    parser.add_argument("--input-queue-chunks", type=int, default=4_096)
    parser.add_argument("--output-queue-chunks", type=int, default=64)
    parser.add_argument("--consumer-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--muxer-shutdown-timeout-seconds", type=float, default=15.0)
    parser.add_argument("--audio-bitrate", default="192k")
    parser.add_argument("--original-audio-bitrate", default="192k")
    parser.add_argument("--audio-mode", choices=("cleaned", "original"), default="cleaned")
    parser.add_argument("--media-input-mode", choices=("ytdlp-pipe", "direct"), default="ytdlp-pipe")
    parser.add_argument("--max-video-height", type=int, default=1080)
    parser.add_argument("--ytdlp-downloader-ffmpeg", action="store_true")
    parser.add_argument("--realtime-video", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--media-start-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--stop-on-client-disconnect", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--audio-pipe-lead-seconds", type=float, default=1.0)
    parser.add_argument("--audio-pipe-queue-chunks", type=int, default=8)
    parser.add_argument("--audio-source-queue-chunks", type=int, default=512)
    parser.add_argument("--ffmpeg-input-queue-packets", type=int, default=4096)
    parser.add_argument("--max-windows", type=int, default=None)
    parser.add_argument("--status-interval-seconds", type=float, default=2.0)
    parser.add_argument("--drain-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--access-token", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--launch-vlc", action="store_true")
    parser.add_argument("--vlc-fullscreen", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--vlc", default=None)
    parser.add_argument("--stop-vlc-on-exit", action="store_true")
    return parser


if __name__ == "__main__":
    main()
