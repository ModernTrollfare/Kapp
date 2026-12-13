"""Local web control UI for starting and monitoring karaoke playback."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import multiprocessing
import os
from pathlib import Path
import random
import threading
import time
import sys
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from typing import Any

from karaoke_app import __version__
from karaoke_app.app_config import (
    config_to_argparse_defaults,
    load_app_config,
    persist_playback_preferences,
    persist_vocal_removal_model,
    persist_ytdlp_channel,
)
from karaoke_app.components import YtDlpComponentManager
from karaoke_app.lyrics import LyricsResult, fetch_ytdlp_caption_lyrics
from karaoke_app.processing import (
    DEFAULT_VOCAL_REMOVAL_MODEL,
    VOCAL_REMOVAL_MODELS,
    AudioSeparatorProcessor,
    model_name_for_vocal_removal,
)
from karaoke_app.process_guard import activate_process_containment
from karaoke_app.source_resolver import (
    canonicalize_media_url,
    extract_performer,
    extract_thumbnail_url,
    load_ytdlp_json,
    string_or_none,
)
from karaoke_app.video_stream_cli import DEFAULT_URL, VideoStreamSession, create_arg_parser, providers_for_mode


PREVIEW_METADATA_TIMEOUT_SECONDS = 20.0
MODEL_WORKER_STOP = "stop"
PIPELINE_RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0)
PIPELINE_SUPERVISOR_INTERVAL_SECONDS = 0.25


def run_model_worker(connection: Any, config: dict[str, Any]) -> None:
    """Own the ONNX session in a process isolated from FFmpeg and HTTP threads."""
    ffmpeg_path = config.get("ffmpeg_path")
    if ffmpeg_path:
        ffmpeg_dir = str(Path(ffmpeg_path).resolve().parent)
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")
    # audio-separator emits per-window progress bars. A desktop launcher may
    # capture stdio, so never let diagnostic output backpressure inference.
    null_output = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = null_output
    sys.stderr = null_output
    try:
        import onnxruntime as ort  # type: ignore[import-not-found]

        available_providers = list(ort.get_available_providers())
        provider_fallback_error = None
        try:
            processor = AudioSeparatorProcessor(
                models_dir=Path(config["models_dir"]),
                model_name=config["model_name"],
                sample_rate=config["sample_rate"],
                providers=config["providers"],
            )
            processor.warm_up(config["window_seconds"])
        except BaseException as exc:  # noqa: BLE001 - CoreML startup falls back transparently.
            requested = config.get("providers") or []
            requested_names = [item[0] if isinstance(item, (list, tuple)) else item for item in requested]
            if "CoreMLExecutionProvider" not in requested_names:
                raise
            provider_fallback_error = f"{type(exc).__name__}: {exc}"
            processor = AudioSeparatorProcessor(
                models_dir=Path(config["models_dir"]),
                model_name=config["model_name"],
                sample_rate=config["sample_rate"],
                providers=["CPUExecutionProvider"],
            )
            processor.warm_up(config["window_seconds"])
        connection.send(
            {
                "type": "ready",
                "model_name": processor.model_name,
                "providers": processor.providers,
                "available_providers": available_providers,
                "provider_options": processor.provider_options,
                "provider_fallback_error": provider_fallback_error,
                "warmup_latency_ms": processor.warmup_latency_ms,
            }
        )
        while True:
            message = connection.recv()
            if message == MODEL_WORKER_STOP:
                return
            request_id, samples = message
            try:
                connection.send((request_id, processor.process_window(samples), None))
            except BaseException as exc:  # noqa: BLE001 - report worker errors to the server.
                connection.send((request_id, None, f"{type(exc).__name__}: {exc}"))
    except BaseException as exc:  # noqa: BLE001 - startup failure crosses a process boundary.
        try:
            connection.send(
                {
                    "type": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                }
            )
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()
        null_output.close()


class ModelWarmupManager:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.lock = threading.RLock()
        self.processor: ModelWarmupManager | None = None
        self.state = "starting"
        self.error: str | None = None
        self.started_at = time.time()
        self.ready_at: float | None = None
        self.thread: threading.Thread | None = None
        self.process: multiprocessing.Process | None = None
        self.connection: Any | None = None
        self.inference_lock = threading.Lock()
        self.next_request_id = 0
        self.model_name_value = str(args.model or "")
        self.providers_value: list[str] = []
        self.available_providers_value: list[str] = []
        self.provider_options_value: dict[str, dict[str, str]] = {}
        self.provider_fallback_error: str | None = None
        self.warmup_latency_value = 0.0
        self.worker_state = "starting"
        self.worker_started_requests = 0
        self.worker_completed_requests = 0
        self.startup_warmup_latency_ms = 0.0

    def start(self) -> None:
        with self.lock:
            if self.thread is not None:
                return
            self.thread = threading.Thread(target=self._warm, name="karaoke-model-warmup", daemon=True)
            self.thread.start()

    def _warm(self) -> None:
        try:
            self.update(state="warming_model", error=None)
            context = multiprocessing.get_context("spawn")
            parent_connection, child_connection = context.Pipe()
            process = context.Process(
                target=run_model_worker,
                args=(
                    child_connection,
                    {
                        "models_dir": str(self.args.models_dir),
                        "model_name": self.args.model,
                        "sample_rate": self.args.sample_rate,
                        "providers": providers_for_mode(
                            self.args.inference_provider,
                            self.args.coreml_cache_dir,
                        ),
                        "window_seconds": self.args.window_seconds,
                        "ffmpeg_path": self.args.ffmpeg,
                    },
                ),
                name="karaoke-inference",
            )
            process.start()
            child_connection.close()
            warmup_timeout_seconds = 600.0 if self.args.inference_provider == "coreml" else 180.0
            if not parent_connection.poll(warmup_timeout_seconds):
                process.terminate()
                raise RuntimeError(
                    f"Timed out warming the inference worker after {warmup_timeout_seconds:.0f} seconds."
                )
            response = parent_connection.recv()
            if response.get("type") != "ready":
                if response.get("traceback"):
                    print(response["traceback"], file=sys.stderr)
                raise RuntimeError(response.get("error") or "Inference worker failed during startup.")
            with self.lock:
                self.process = process
                self.connection = parent_connection
                self.processor = self
                self.model_name_value = response["model_name"]
                self.providers_value = list(response["providers"])
                self.available_providers_value = list(response.get("available_providers") or [])
                self.provider_options_value = dict(response.get("provider_options") or {})
                self.provider_fallback_error = response.get("provider_fallback_error")
                self.warmup_latency_value = float(response["warmup_latency_ms"])
                self.startup_warmup_latency_ms = self.warmup_latency_value
                self.worker_state = "ready"
                self.ready_at = time.time()
                self.state = "ready"
        except Exception as exc:  # noqa: BLE001 - surfaced through app status.
            traceback.print_exc(file=sys.stderr)
            self.update(state="error", error=str(exc))

    def update(self, **updates: Any) -> None:
        with self.lock:
            for key, value in updates.items():
                setattr(self, key, value)

    def is_ready(self) -> bool:
        with self.lock:
            return self.state == "ready" and self.processor is not None

    def require_processor(self) -> Any:
        with self.lock:
            if self.state != "ready" or self.processor is None:
                raise BackendNotReadyError(f"Backend is not ready; current state is {self.state}.")
            return self

    @property
    def model_name(self) -> str:
        return self.model_name_value

    @property
    def providers(self) -> list[str]:
        return list(self.providers_value)

    @property
    def warmup_latency_ms(self) -> float:
        return self.warmup_latency_value

    def process_window(self, samples: Any) -> Any:
        with self.inference_lock:
            with self.lock:
                if self.state != "ready" or self.connection is None or self.process is None:
                    raise BackendNotReadyError(f"Backend is not ready; current state is {self.state}.")
                connection = self.connection
                process = self.process
                self.next_request_id += 1
                request_id = self.next_request_id
                self.worker_state = "inference"
                self.worker_started_requests += 1
            connection.send((request_id, samples))
            if not connection.poll(120.0):
                raise RuntimeError(
                    f"Inference worker timed out on request {request_id}; alive={process.is_alive()}."
                )
            response_id, result, error = connection.recv()
            if response_id != request_id:
                raise RuntimeError(f"Inference response mismatch: expected {request_id}, got {response_id}.")
            if error is not None:
                raise RuntimeError(f"Inference worker failed: {error}")
            self.update(
                worker_state="ready",
                worker_completed_requests=self.worker_completed_requests + 1,
            )
            return result

    def get_stats(self) -> dict[str, Any]:
        return {
            "modelName": self.model_name,
            "providers": self.providers,
            "availableProviders": list(self.available_providers_value),
            "providerOptions": dict(self.provider_options_value),
            "providerFallbackError": self.provider_fallback_error,
            "sampleRate": self.args.sample_rate,
            "loaded": self.is_ready(),
            "warmupLatencyMs": self.warmup_latency_ms,
        }

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            processor_stats = self.get_stats() if self.processor is not None else {}
            return {
                "state": self.state,
                "ready": self.state == "ready",
                "error": self.error,
                "startedAt": self.started_at,
                "readyAt": self.ready_at,
                "uptimeSeconds": time.time() - self.started_at,
                "modelName": processor_stats.get("modelName") or self.args.model,
                "providers": processor_stats.get("providers") or [],
                "availableProviders": processor_stats.get("availableProviders") or [],
                "providerOptions": processor_stats.get("providerOptions") or {},
                "providerFallbackError": processor_stats.get("providerFallbackError"),
                "sampleRate": self.args.sample_rate,
                "windowSeconds": self.args.window_seconds,
                "adaptiveInferenceEnabled": self.args.adaptive_inference,
                "adaptiveMaxContextSeconds": self.args.adaptive_max_context_seconds,
                "configPath": str(self.args.config) if getattr(self.args, "config", None) is not None else None,
                "warmupLatencyMs": self.startup_warmup_latency_ms,
                "workerState": self.worker_state,
                "workerStartedRequests": self.worker_started_requests,
                "workerCompletedRequests": self.worker_completed_requests,
                "workerAlive": self.process.is_alive() if self.process is not None else False,
            }

    def shutdown(self) -> None:
        self.update(state="shutting_down")
        connection = self.connection
        process = self.process
        if connection is not None:
            try:
                connection.send(MODEL_WORKER_STOP)
            except (BrokenPipeError, EOFError, OSError):
                pass
            connection.close()
        if process is not None:
            process.join(timeout=10.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5.0)
        if self.thread is not None:
            self.thread.join(timeout=10.0)


class BackendNotReadyError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreviewMetadata:
    title: str | None = None
    performer: str | None = None
    thumbnail_url: str | None = None
    duration: float | None = None
    lyrics: LyricsResult | None = None
    error: str | None = None

    def summary(self, fallback_url: str) -> dict[str, Any]:
        return {
            "title": self.title or fallback_url,
            "performer": self.performer,
            "thumbnailUrl": self.thumbnail_url,
            "duration": self.duration,
            "lyrics": self.lyrics.summary(include_text=False) if self.lyrics is not None else {"status": "idle"},
            "metadataError": self.error,
        }


@dataclass
class QueueItem:
    id: int
    payload: dict[str, Any]
    added_at: float
    metadata: PreviewMetadata

    def summary(self) -> dict[str, Any]:
        url = str(self.payload.get("url") or DEFAULT_URL)
        return {
            "id": self.id,
            "url": url,
            "addedAt": self.added_at,
            "maxWindows": self.payload.get("maxWindows"),
        } | self.metadata.summary(url)


class SessionManager:
    def __init__(
        self,
        model_manager: ModelWarmupManager | None = None,
        base_video_args: argparse.Namespace | None = None,
        component_manager: YtDlpComponentManager | None = None,
        retry_delays_seconds: tuple[float, ...] = PIPELINE_RETRY_DELAYS_SECONDS,
    ) -> None:
        self.lock = threading.RLock()
        self.model_manager = model_manager
        self.base_video_args = base_video_args
        self.config_path = getattr(base_video_args, "config", None) if base_video_args is not None else None
        self.component_manager = component_manager
        self.session: VideoStreamSession | None = None
        self.current_item: QueueItem | None = None
        self.queue: list[QueueItem] = []
        self.next_item_id = 1
        self.audio_mode = getattr(base_video_args, "default_audio_mode", "cleaned")
        self.vlc_fullscreen = getattr(base_video_args, "default_vlc_fullscreen", True)
        self.random_playback = getattr(base_video_args, "default_random_playback", False)
        self.lyrics_enabled = getattr(base_video_args, "default_lyrics_enabled", True)
        self.last_status: dict[str, Any] = {"state": "idle"}
        self.last_metadata_error: str | None = None
        self.last_metadata_latency_ms: float | None = None
        self.retry_delays_seconds = retry_delays_seconds
        self.retry_attempt = 0
        self.retry_due_at: float | None = None
        self.retry_error: str | None = None
        self.retry_state = "idle"
        self.lifecycle_generation = 0
        self.notice_sequence = 0
        self.notice: dict[str, Any] | None = None
        self.supervisor_stop_event = threading.Event()
        self.supervisor_thread: threading.Thread | None = None

    def start_supervisor(self) -> None:
        with self.lock:
            if self.supervisor_thread is not None and self.supervisor_thread.is_alive():
                return
            self.supervisor_stop_event.clear()
            self.supervisor_thread = threading.Thread(
                target=self.supervisor_loop,
                name="karaoke-pipeline-supervisor",
                daemon=True,
            )
            self.supervisor_thread.start()

    def shutdown_supervisor(self) -> None:
        self.supervisor_stop_event.set()
        thread = self.supervisor_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self.supervisor_thread = None

    def supervisor_loop(self) -> None:
        while not self.supervisor_stop_event.wait(PIPELINE_SUPERVISOR_INTERVAL_SECONDS):
            try:
                self.supervise_once()
            except Exception as exc:  # noqa: BLE001 - the recovery monitor must remain alive.
                with self.lock:
                    self.retry_error = f"Pipeline supervisor error: {exc}"

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.model_manager is not None and not self.model_manager.is_ready():
                raise BackendNotReadyError("Backend model warmup has not completed yet.")
            self.update_preferences_from_payload_locked(payload)
            item = self.make_item(payload, resolve_preview=True)
            if self.current_item is not None or (self.session is not None and self.session.is_running):
                self.queue.append(item)
                return self.status_locked(message="Added to queue.")
            self.close_session_locked()
            self.start_item_locked(item)
            return self.status_locked()

    def add_to_queue(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if self.model_manager is not None and not self.model_manager.is_ready():
                raise BackendNotReadyError("Backend model warmup has not completed yet.")
            self.update_preferences_from_payload_locked(payload)
            item = self.make_item(payload, resolve_preview=True)
            if self.current_item is not None or (self.session is not None and self.session.is_running):
                self.queue.append(item)
                return self.status_locked(message="Added to queue.")
            self.close_session_locked()
            self.start_item_locked(item)
            return self.status_locked(message="Started playback.")

    def skip(self) -> dict[str, Any]:
        with self.lock:
            self.cancel_recovery_locked()
            self.close_session_locked()
            if self.queue:
                self.start_item_locked(self.pop_next_queue_item_locked())
            return self.status_locked(message="Skipped to next queued item." if self.current_item else "Stopped.")

    def reload_current(self) -> dict[str, Any]:
        with self.lock:
            if self.current_item is None:
                raise ConflictError("There is no active track to reload.")
            item = self.current_item
            self.notice = None
            self.cancel_recovery_locked()
            self.close_session_locked()
            try:
                self.start_item_locked(item)
            except Exception as exc:  # noqa: BLE001 - retain the item and recover asynchronously.
                self.schedule_start_failure_locked(item, str(exc))
                return self.status_locked(message="Track restart failed; automatic recovery is under way.")
            return self.status_locked(message="Current track reloaded.")

    def clear_queue(self) -> dict[str, Any]:
        with self.lock:
            self.queue.clear()
            return self.status_locked(message="Queue cleared.")

    def remove_from_queue(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            item_id = int(payload.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValueError("A valid queued track ID is required.") from exc
        if item_id <= 0:
            raise ValueError("A valid queued track ID is required.")

        with self.lock:
            for index, item in enumerate(self.queue):
                if item.id == item_id:
                    self.queue.pop(index)
                    return self.status_locked(message="Track removed from queue.")
            raise ValueError("That track is no longer in the queue.")

    def set_preferences(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if payload.get("audioMode") is not None:
                self.audio_mode = normalize_audio_mode(payload.get("audioMode"))
            if payload.get("vlcFullscreen") is not None:
                self.vlc_fullscreen = bool(payload.get("vlcFullscreen"))
            if payload.get("randomPlayback") is not None:
                self.random_playback = bool(payload.get("randomPlayback"))
            if payload.get("lyricsEnabled") is not None:
                self.lyrics_enabled = bool(payload.get("lyricsEnabled"))
            self.persist_preferences_locked()
            return self.status_locked(message="Preferences updated.")

    def persist_preferences_locked(self) -> None:
        if self.config_path is None:
            return
        persist_playback_preferences(
            Path(self.config_path),
            {
                "audioMode": self.audio_mode,
                "vlcFullscreen": self.vlc_fullscreen,
                "randomPlayback": self.random_playback,
                "lyricsEnabled": self.lyrics_enabled,
            },
        )

    def stop(self) -> dict[str, Any]:
        with self.lock:
            self.cancel_recovery_locked()
            self.close_session_locked()
            self.last_status = {"state": "idle"}
            self.notice = None
            return self.status_locked()

    def status(self) -> dict[str, Any]:
        with self.lock:
            return self.status_locked()

    def complete_playback(self) -> dict[str, Any]:
        with self.lock:
            if self.session is None:
                return self.status_locked(message="Playback was already complete.") | {"completionAccepted": True}
            snapshot = self.session.snapshot()
            if not snapshot.get("media_completed") or not snapshot.get("stream_drained"):
                return self.status_locked(message="Playback completion ignored until the completed stream is drained.") | {
                    "completionAccepted": False
                }
            self.close_session_locked()
            self.reset_recovery_locked()
            if self.queue:
                self.start_item_locked(self.pop_next_queue_item_locked())
            return self.status_locked(message="Playback completed.") | {"completionAccepted": True}

    def status_locked(self, message: str | None = None) -> dict[str, Any]:
        base = {
            "queue": [item.summary() for item in self.queue],
            "current": self.current_summary_locked(),
            "preferences": {
                "audioMode": self.audio_mode,
                "vlcFullscreen": self.vlc_fullscreen,
                "randomPlayback": self.random_playback,
                "lyricsEnabled": self.lyrics_enabled,
            },
            "metadataResolutionError": self.last_metadata_error,
            "metadataResolutionLatencyMs": self.last_metadata_latency_ms,
            "recovery": self.recovery_summary_locked(),
            "notice": self.notice,
            "updatedAt": time.time(),
        }
        if self.model_manager is not None:
            base["app"] = self.model_manager.snapshot()
        if message:
            base["message"] = message
        if self.session is None:
            return base | {
                "active": self.current_item is not None,
                "session": public_session_status(self.last_status),
            }
        snapshot = self.session.snapshot()
        self.last_status = snapshot
        return base | {
            "active": True,
            "session": public_session_status(snapshot),
        }

    def supervise_once(self) -> None:
        failed_session: VideoStreamSession | None = None
        failed_item: QueueItem | None = None
        failed_generation = 0
        exhausted = False

        with self.lock:
            if self.supervisor_stop_event.is_set():
                return
            if self.session is not None:
                snapshot = self.session.snapshot()
                error = str(snapshot.get("error") or "").strip()
                if error:
                    failed_session = self.session
                    failed_item = self.current_item
                    failed_generation = self.lifecycle_generation
                    self.session = None
                    self.last_status = snapshot
                    self.retry_error = error
                    self.retry_attempt += 1
                    exhausted = self.retry_attempt > len(self.retry_delays_seconds)
                    if exhausted:
                        self.retry_state = "exhausted"
                        self.retry_due_at = None
                        self.last_status = snapshot | {
                            "state": "error",
                            "stream_url": "",
                            "statusUrl": "",
                        }
                    else:
                        delay = self.retry_delays_seconds[self.retry_attempt - 1]
                        self.retry_state = "retry_waiting"
                        self.retry_due_at = time.monotonic() + delay
                        self.last_status = snapshot | {
                            "state": "retry_waiting",
                            "stream_url": "",
                            "statusUrl": "",
                        }

        if failed_session is not None:
            try:
                failed_session.stop(stop_vlc=True)
            except Exception as exc:  # noqa: BLE001 - continue recovery after best-effort cleanup.
                with self.lock:
                    self.retry_error = f"{self.retry_error}; cleanup failed: {exc}"
            if failed_item is None:
                return
            if self.component_manager is not None and is_ytdlp_failure(self.retry_error):
                try:
                    fallback = self.component_manager.rollback(self.retry_error or "Pipeline failure")
                    if fallback:
                        failed_item.payload["ytDlp"] = fallback
                except Exception as exc:  # noqa: BLE001 - rollback failure must not stop recovery.
                    with self.lock:
                        self.retry_error = f"{self.retry_error}; yt-dlp rollback failed: {exc}"
            if exhausted:
                self.finish_exhausted_recovery(failed_item, failed_generation)
            return

        with self.lock:
            if (
                self.retry_state != "retry_waiting"
                or self.retry_due_at is None
                or time.monotonic() < self.retry_due_at
                or self.current_item is None
                or self.session is not None
            ):
                return
            item = self.current_item
            generation = self.lifecycle_generation
            self.retry_state = "restarting"
            self.retry_due_at = None
            self.last_status = self.last_status | {
                "state": "restarting",
                "stream_url": "",
                "statusUrl": "",
            }
            try:
                self.start_item_locked(item)
            except Exception as exc:  # noqa: BLE001 - a failed restart consumes another retry.
                self.retry_error = str(exc)
                self.last_status = {
                    "state": "error",
                    "error": self.retry_error,
                    "eof": True,
                    "stream_url": "",
                    "statusUrl": "",
                }
                self.retry_state = "restart_failed"
                self.session = None
                if generation != self.lifecycle_generation:
                    return
                self.schedule_restart_failure_locked(item, generation)
            else:
                self.retry_state = "running"

    def schedule_restart_failure_locked(self, item: QueueItem, generation: int) -> None:
        self.retry_attempt += 1
        if self.retry_attempt > len(self.retry_delays_seconds):
            self.retry_state = "exhausted"
            self.retry_due_at = None
            self.finish_exhausted_recovery_locked(item, generation)
            return
        delay = self.retry_delays_seconds[self.retry_attempt - 1]
        self.retry_state = "retry_waiting"
        self.retry_due_at = time.monotonic() + delay
        self.last_status = self.last_status | {"state": "retry_waiting"}

    def finish_exhausted_recovery(self, item: QueueItem, generation: int) -> None:
        with self.lock:
            self.finish_exhausted_recovery_locked(item, generation)

    def finish_exhausted_recovery_locked(self, item: QueueItem, generation: int) -> None:
        if generation != self.lifecycle_generation or self.current_item is None or self.current_item.id != item.id:
            return
        self.session = None
        self.retry_state = "exhausted"
        self.retry_attempt = len(self.retry_delays_seconds)
        self.retry_due_at = None
        self.last_status = self.failure_status_locked(self.retry_error or "Playback pipeline failed.", "error")
        self.notice_sequence += 1
        if self.queue:
            self.notice = {
                "id": self.notice_sequence,
                "level": "error",
                "message": "Playback failed after automatic retries. Moving to the next track.",
            }
            self.current_item = None
            self.reset_recovery_locked()
            next_item = self.pop_next_queue_item_locked()
            try:
                self.start_item_locked(next_item)
            except Exception as exc:  # noqa: BLE001 - recover the next queued item independently.
                self.schedule_start_failure_locked(next_item, str(exc))
            return
        self.notice = {
            "id": self.notice_sequence,
            "level": "error",
            "message": "Playback failed after automatic retries. Use Reload to try this track again.",
        }

    def schedule_start_failure_locked(self, item: QueueItem, error: str) -> None:
        self.current_item = item
        self.session = None
        self.retry_error = error
        self.retry_attempt = 1
        if not self.retry_delays_seconds:
            self.retry_state = "exhausted"
            self.retry_attempt = 0
            self.retry_due_at = None
            self.last_status = self.failure_status_locked(error, "error")
            return
        self.retry_state = "retry_waiting"
        self.retry_due_at = time.monotonic() + self.retry_delays_seconds[0]
        self.last_status = self.failure_status_locked(error, "retry_waiting")

    def failure_status_locked(self, error: str, state: str) -> dict[str, Any]:
        return self.last_status | {
            "state": state,
            "error": error,
            "eof": True,
            "stream_url": "",
            "statusUrl": "",
            "sessionRunning": False,
            "sessionStopped": True,
            "client_connected": False,
            "stream_drained": True,
        }

    def close_session_locked(self) -> None:
        if self.session is not None:
            self.session.stop(stop_vlc=True)
            self.last_status = self.session.snapshot()
            self.session = None
        self.current_item = None

    def cancel_recovery_locked(self) -> None:
        self.lifecycle_generation += 1
        self.reset_recovery_locked()

    def reset_recovery_locked(self) -> None:
        self.retry_attempt = 0
        self.retry_due_at = None
        self.retry_error = None
        self.retry_state = "idle"

    def recovery_summary_locked(self) -> dict[str, Any]:
        delay_seconds = None
        if self.retry_due_at is not None:
            delay_seconds = max(0.0, self.retry_due_at - time.monotonic())
        return {
            "state": self.retry_state,
            "attempt": self.retry_attempt,
            "maxAttempts": len(self.retry_delays_seconds),
            "retryInSeconds": round(delay_seconds, 2) if delay_seconds is not None else None,
            "lastError": self.retry_error,
        }

    def make_item(self, payload: dict[str, Any], resolve_preview: bool = True) -> QueueItem:
        payload_copy = dict(payload)
        payload_copy["url"] = canonicalize_media_url(str(payload_copy.get("url") or DEFAULT_URL))
        active_ytdlp = self.component_manager.executable() if self.component_manager is not None else None
        if active_ytdlp:
            payload_copy["ytDlp"] = active_ytdlp
        preview_started = time.perf_counter()
        metadata = preview_metadata_for_payload(payload_copy) if resolve_preview else PreviewMetadata()
        if resolve_preview and metadata.error and self.component_manager is not None:
            fallback_ytdlp = self.component_manager.rollback(metadata.error)
            if fallback_ytdlp:
                payload_copy["ytDlp"] = fallback_ytdlp
                metadata = preview_metadata_for_payload(payload_copy)
        self.last_metadata_latency_ms = round((time.perf_counter() - preview_started) * 1000.0, 1) if resolve_preview else None
        if resolve_preview and metadata.error:
            self.last_metadata_error = metadata.error
            raise MetadataResolutionError("Track not added: Unable to resolve this media URL.")
        self.last_metadata_error = None
        item = QueueItem(
            id=self.next_item_id,
            payload=payload_copy,
            added_at=time.time(),
            metadata=metadata,
        )
        self.next_item_id += 1
        return item

    def current_summary_locked(self) -> dict[str, Any] | None:
        if self.current_item is None:
            return None
        summary = self.current_item.summary()
        snapshot = self.last_status
        if self.session is not None:
            snapshot = self.session.snapshot()
        title = snapshot.get("source_title")
        performer = snapshot.get("source_performer")
        thumbnail_url = snapshot.get("source_thumbnail_url")
        duration = snapshot.get("source_duration_seconds")
        lyrics = lyrics_summary_from_status(snapshot)
        if title:
            summary["title"] = title
        if performer:
            summary["performer"] = performer
        if thumbnail_url:
            summary["thumbnailUrl"] = thumbnail_url
        if duration:
            summary["duration"] = duration
        if lyrics:
            summary["lyrics"] = lyrics
        return summary

    def update_preferences_from_payload_locked(self, payload: dict[str, Any]) -> None:
        changed = False
        if payload.get("audioMode") is not None:
            self.audio_mode = normalize_audio_mode(payload.get("audioMode"))
            changed = True
        if payload.get("vlcFullscreen") is not None:
            self.vlc_fullscreen = bool(payload.get("vlcFullscreen"))
            changed = True
        if payload.get("randomPlayback") is not None:
            self.random_playback = bool(payload.get("randomPlayback"))
            changed = True
        if payload.get("lyricsEnabled") is not None:
            self.lyrics_enabled = bool(payload.get("lyricsEnabled"))
            changed = True
        if changed:
            self.persist_preferences_locked()

    def pop_next_queue_item_locked(self) -> QueueItem:
        if not self.queue:
            raise IndexError("Cannot pop from an empty queue.")
        if not self.random_playback or len(self.queue) == 1:
            return self.queue.pop(0)
        return self.queue.pop(random.randrange(len(self.queue)))

    def start_item_locked(self, item: QueueItem) -> None:
        payload = dict(item.payload)
        payload["audioMode"] = self.audio_mode
        payload["vlcFullscreen"] = self.vlc_fullscreen
        payload["lyricsEnabled"] = self.lyrics_enabled
        active_ytdlp = self.component_manager.executable() if self.component_manager is not None else None
        if active_ytdlp:
            payload["ytDlp"] = active_ytdlp
        args = build_video_args(payload, self.base_video_args)
        session = VideoStreamSession(args, processor=self.model_manager.require_processor())
        try:
            session.start()
        except Exception:
            try:
                session.stop(stop_vlc=True)
            except Exception:
                pass
            raise
        self.session = session
        self.current_item = item
        self.last_status = session.snapshot()

    def current_lyrics(self) -> dict[str, Any]:
        with self.lock:
            snapshot = self.session.snapshot() if self.session is not None else self.last_status
            lyrics = full_lyrics_from_status(snapshot)
            if lyrics:
                return lyrics
            if self.current_item is not None and self.current_item.metadata.lyrics is not None:
                return self.current_item.metadata.lyrics.summary(include_text=True)
            return {"status": "idle", "source": None, "synced_lyrics": None, "plain_lyrics": None}


def preview_metadata_for_payload(payload: dict[str, Any]) -> PreviewMetadata:
    url = canonicalize_media_url(str(payload.get("url") or DEFAULT_URL))
    try:
        data = load_ytdlp_json(
            url,
            yt_dlp_path=string_or_none(payload.get("ytDlp")),
            timeout_seconds=PREVIEW_METADATA_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - queue previews are best-effort.
        return PreviewMetadata(error=str(exc))
    metadata = PreviewMetadata(
        title=string_or_none(data.get("title")),
        performer=extract_performer(data),
        thumbnail_url=extract_thumbnail_url(data),
        duration=float_or_none(data.get("duration")),
    )
    return PreviewMetadata(
        title=metadata.title,
        performer=metadata.performer,
        thumbnail_url=metadata.thumbnail_url,
        duration=metadata.duration,
        lyrics=lyrics_for_ytdlp_data(data),
    )


def lyrics_for_ytdlp_data(data: dict[str, Any]) -> LyricsResult:
    return fetch_ytdlp_caption_lyrics(
        subtitles=data.get("subtitles"),
        automatic_captions=data.get("automatic_captions"),
    )


def lyrics_summary_from_status(status: dict[str, Any]) -> dict[str, Any] | None:
    if not status.get("lyrics_status"):
        return None
    return {
        "status": status.get("lyrics_status"),
        "source": status.get("lyrics_source"),
        "hasSyncedLyrics": bool(status.get("lyrics_synced")),
        "hasPlainLyrics": bool(status.get("lyrics_plain")),
        "lookupLatencyMs": status.get("lyrics_lookup_latency_ms"),
        "cachedLatencyMs": status.get("lyrics_cached_latency_ms"),
        "searchLatencyMs": status.get("lyrics_search_latency_ms"),
        "error": status.get("lyrics_error"),
    }


def full_lyrics_from_status(status: dict[str, Any]) -> dict[str, Any] | None:
    if not status.get("lyrics_status"):
        return None
    return {
        "status": status.get("lyrics_status"),
        "source": status.get("lyrics_source"),
        "synced_lyrics": status.get("lyrics_synced"),
        "plain_lyrics": status.get("lyrics_plain"),
        "has_synced_lyrics": bool(status.get("lyrics_synced")),
        "has_plain_lyrics": bool(status.get("lyrics_plain")),
        "lookup_latency_ms": status.get("lyrics_lookup_latency_ms"),
        "cached_latency_ms": status.get("lyrics_cached_latency_ms"),
        "search_latency_ms": status.get("lyrics_search_latency_ms"),
        "error": status.get("lyrics_error"),
    }


def public_session_status(status: dict[str, Any]) -> dict[str, Any]:
    public = dict(status)
    public.pop("lyrics_synced", None)
    public.pop("lyrics_plain", None)
    if status.get("lyrics_status"):
        public["lyrics"] = lyrics_summary_from_status(status)
    return public


class ConflictError(RuntimeError):
    pass


class MetadataResolutionError(ValueError):
    pass


def build_video_args(payload: dict[str, Any], base_args: argparse.Namespace | None = None) -> argparse.Namespace:
    parser = create_arg_parser()
    args = parser.parse_args([])
    args.stop_on_client_disconnect = False
    if base_args is not None:
        args.models_dir = base_args.models_dir
        args.model = base_args.model
        args.sample_rate = base_args.sample_rate
        args.window_seconds = base_args.window_seconds
        args.hop_seconds = getattr(base_args, "hop_seconds", 1.0)
        args.adaptive_inference = getattr(base_args, "adaptive_inference", True)
        args.adaptive_max_context_seconds = getattr(base_args, "adaptive_max_context_seconds", 20.0)
        args.inference_provider = base_args.inference_provider
        for setting in (
            "warning_threshold_ms",
            "failure_threshold_ms",
            "max_video_height",
            "realtime_video",
            "media_input_mode",
            "audio_bitrate",
            "original_audio_bitrate",
            "audio_pipe_lead_seconds",
            "input_queue_chunks",
            "output_queue_chunks",
            "audio_pipe_queue_chunks",
            "audio_source_queue_chunks",
            "ffmpeg_input_queue_packets",
            "consumer_timeout_seconds",
            "media_start_timeout_seconds",
            "muxer_shutdown_timeout_seconds",
        ):
            if hasattr(base_args, setting):
                setattr(args, setting, getattr(base_args, setting))
        args.ffmpeg = base_args.ffmpeg
        args.yt_dlp = base_args.yt_dlp
        args.access_token = base_args.access_token
    args.url = canonicalize_media_url(str(payload.get("url") or DEFAULT_URL))
    args.host = str(payload.get("host") or "127.0.0.1")
    args.port = int(payload.get("streamPort") or 0)
    args.stop_on_client_disconnect = bool(payload.get("stopOnClientDisconnect", args.stop_on_client_disconnect))
    args.launch_vlc = bool(payload.get("launchVlc", False))
    args.vlc_fullscreen = bool(payload.get("vlcFullscreen", True))
    args.audio_mode = normalize_audio_mode(payload.get("audioMode"))
    if payload.get("ytDlp") is not None:
        args.yt_dlp = str(payload["ytDlp"])
    if payload.get("realtimeVideo") is not None:
        args.realtime_video = bool(payload.get("realtimeVideo"))
    args.stop_vlc_on_exit = True
    if payload.get("maxWindows") is not None:
        args.max_windows = int(payload["maxWindows"])
    if payload.get("vlc") is not None:
        args.vlc = str(payload["vlc"])
    return args


def normalize_audio_mode(value: Any) -> str:
    mode = str(value or "cleaned").strip().lower()
    if mode not in {"cleaned", "original"}:
        raise ValueError("audioMode must be 'cleaned' or 'original'.")
    return mode


def is_ytdlp_failure(error: str | None) -> bool:
    normalized = str(error or "").lower()
    return any(
        marker in normalized
        for marker in (
            "yt-dlp",
            "media fetcher",
            "http error 403",
            "unable to download",
            "requested format is not available",
        )
    )


def float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class ControlHttpServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address: tuple[str, int],
        manager: SessionManager,
        args: argparse.Namespace,
        component_manager: YtDlpComponentManager,
    ) -> None:
        super().__init__(server_address, ControlRequestHandler)
        self.manager = manager
        self.args = args
        self.component_manager = component_manager
        self.access_token = str(os.environ.get("KARAOKE_CONTROL_TOKEN") or "")


class ControlRequestHandler(BaseHTTPRequestHandler):
    server: ControlHttpServer

    def do_OPTIONS(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        if not self.is_authorized():
            self.send_json({"error": "Authentication required"}, status=HTTPStatus.UNAUTHORIZED)
            return
        parsed_path = urlparse(self.path).path
        if parsed_path == "/api/session/status":
            self.send_json(self.server.manager.status())
            return
        if parsed_path == "/api/lyrics/current":
            self.send_json(self.server.manager.current_lyrics())
            return
        if parsed_path == "/api/app/status":
            self.send_json(self.app_status())
            return
        if parsed_path == "/api/diagnostics/snapshot":
            self.send_json(self.diagnostics_snapshot())
            return
        if parsed_path == "/api/components/yt-dlp/status":
            self.send_json(self.server.component_manager.snapshot())
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API.
        if not self.is_authorized():
            self.send_json({"error": "Authentication required"}, status=HTTPStatus.UNAUTHORIZED)
            return
        if self.path == "/api/session/start":
            self.handle_start()
            return
        if self.path == "/api/session/stop":
            self.send_json(self.server.manager.stop())
            return
        if self.path == "/api/session/complete":
            self.send_json(self.server.manager.complete_playback())
            return
        if self.path == "/api/session/reload":
            self.handle_reload()
            return
        if self.path == "/api/queue/add":
            self.handle_queue_add()
            return
        if self.path == "/api/queue/skip":
            self.send_json(self.server.manager.skip())
            return
        if self.path == "/api/queue/clear":
            self.send_json(self.server.manager.clear_queue())
            return
        if self.path == "/api/queue/remove":
            self.handle_queue_remove()
            return
        if self.path == "/api/preferences":
            self.handle_preferences()
            return
        if self.path == "/api/app/shutdown":
            self.handle_app_shutdown()
            return
        if self.path == "/api/components/yt-dlp/check":
            threading.Thread(target=self.server.component_manager.check_now, daemon=True).start()
            self.send_json(self.server.component_manager.snapshot())
            return
        if self.path == "/api/components/yt-dlp/channel":
            try:
                payload = self.read_json()
                channel = str(payload.get("channel") or "")
                snapshot = self.server.component_manager.set_channel(channel)
                config_path = getattr(self.server.args, "config", None)
                if config_path is not None:
                    persist_ytdlp_channel(Path(config_path), channel)
                if self.server.component_manager.updates_enabled:
                    threading.Thread(target=self.server.component_manager.check_now, daemon=True).start()
                self.send_json(snapshot)
            except (ValueError, RuntimeError) as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if self.path == "/api/config/vocal-removal-model":
            try:
                payload = self.read_json()
                model = str(payload.get("model") or "")
                model_name_for_vocal_removal(model)
                config_path = getattr(self.server.args, "config", None)
                if config_path is None:
                    raise RuntimeError("Vocal removal model cannot be persisted without an active configuration file.")
                persist_vocal_removal_model(Path(config_path), model)
                self.server.args.vocal_removal_model = model
                self.send_json(self.vocal_removal_status())
            except (ValueError, RuntimeError) as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def log_message(self, format: str, *args: Any) -> None:
        return

    def handle_start(self) -> None:
        try:
            payload = self.read_json()
            self.send_json(self.server.manager.start(payload))
        except ConflictError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except BackendNotReadyError as exc:
            self.send_json({"error": str(exc), "app": self.app_status()}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        except Exception as exc:  # noqa: BLE001 - API should surface startup failures.
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def handle_reload(self) -> None:
        try:
            self.send_json(self.server.manager.reload_current())
        except ConflictError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except Exception as exc:  # noqa: BLE001 - API should surface reload failures.
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def handle_queue_add(self) -> None:
        try:
            payload = self.read_json()
            self.send_json(self.server.manager.add_to_queue(payload))
        except BackendNotReadyError as exc:
            self.send_json({"error": str(exc), "app": self.app_status()}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        except Exception as exc:  # noqa: BLE001 - API should surface queue failures.
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def handle_queue_remove(self) -> None:
        try:
            payload = self.read_json()
            self.send_json(self.server.manager.remove_from_queue(payload))
        except Exception as exc:  # noqa: BLE001 - API should surface queue failures.
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def handle_preferences(self) -> None:
        try:
            payload = self.read_json()
            self.send_json(self.server.manager.set_preferences(payload))
        except Exception as exc:  # noqa: BLE001 - API should surface preference failures.
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def handle_app_shutdown(self) -> None:
        self.send_json({"state": "shutting_down", "ready": False})

        def shutdown_server() -> None:
            self.server.manager.shutdown_supervisor()
            self.server.manager.stop()
            if self.server.manager.model_manager is not None:
                self.server.manager.model_manager.shutdown()
            self.server.shutdown()

        threading.Thread(target=shutdown_server, name="karaoke-app-shutdown", daemon=True).start()

    def app_status(self) -> dict[str, Any]:
        if self.server.manager.model_manager is None:
            status = {
                "state": "ready",
                "ready": True,
                "error": None,
            }
        else:
            status = self.server.manager.model_manager.snapshot()
        status.update(
            {
                "appName": "Kapp",
                "version": __version__,
                "packaged": bool(self.server.args.packaged),
                "ffmpegPath": self.server.args.ffmpeg,
                "ffprobePath": self.server.args.ffprobe,
                "modelPath": str(Path(self.server.args.models_dir) / str(self.server.args.model or "")),
                **self.vocal_removal_status(),
                "ytDlp": self.server.component_manager.snapshot(),
            }
        )
        return status

    def vocal_removal_status(self) -> dict[str, Any]:
        configured = str(
            getattr(self.server.args, "vocal_removal_model", DEFAULT_VOCAL_REMOVAL_MODEL)
        )
        configured_model_name = model_name_for_vocal_removal(configured)
        active_model_name = str(getattr(self.server.args, "model", "") or "")
        return {
            "vocalRemovalModel": configured,
            "configuredModelName": configured_model_name,
            "activeModelName": active_model_name,
            "restartRequired": configured_model_name != active_model_name,
        }

    def diagnostics_snapshot(self) -> dict[str, Any]:
        return {
            "app": self.app_status(),
            "session": self.server.manager.status(),
            "components": {"ytDlp": self.server.component_manager.snapshot()},
            "process": {"pid": os.getpid(), "python": sys.version, "executable": sys.executable},
            "generatedAt": time.time(),
        }

    def read_json(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length") or "0")
        if content_length <= 0:
            return {}
        body = self.rfile.read(content_length)
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Request JSON must be an object.")
        return payload

    def send_json(self, data: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        payload = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)

    def is_authorized(self) -> bool:
        expected = self.server.access_token
        return not expected or self.headers.get("X-Kapp-Token") == expected

    def send_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin == "app://kapp":
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Kapp-Token")


def main() -> None:
    multiprocessing.freeze_support()
    activate_process_containment()
    args = parse_args()
    component_manager = YtDlpComponentManager(
        Path(args.yt_dlp) if args.yt_dlp else None,
        args.user_data_dir,
        updates_enabled=not args.disable_ytdlp_updates,
        default_channel=args.ytdlp_channel,
    )
    component_manager.set_channel(args.ytdlp_channel)
    active_ytdlp = component_manager.executable()
    if active_ytdlp:
        args.yt_dlp = active_ytdlp
    model_manager = ModelWarmupManager(args)
    model_manager.start()
    manager = SessionManager(model_manager=model_manager, base_video_args=args, component_manager=component_manager)
    manager.start_supervisor()
    server = ControlHttpServer((args.host, args.port), manager, args, component_manager)
    host, port = server.server_address
    print(json.dumps({"event": "listening", "host": host, "port": port, "version": __version__}), flush=True)
    component_manager.start_startup_check()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping control server...")
    finally:
        manager.shutdown_supervisor()
        manager.stop()
        model_manager.shutdown()
        server.server_close()


def parse_args() -> argparse.Namespace:
    config_probe = argparse.ArgumentParser(add_help=False)
    config_probe.add_argument("--config", type=Path, default=None)
    config_args, _ = config_probe.parse_known_args()

    parser = argparse.ArgumentParser(description="Serve the local Kapp control API.")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47900)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument(
        "--vocal-removal-model",
        choices=tuple(VOCAL_REMOVAL_MODELS),
        default=DEFAULT_VOCAL_REMOVAL_MODEL,
    )
    parser.add_argument("--inference-provider", choices=("auto", "dml", "coreml", "cpu"), default="auto")
    parser.add_argument("--coreml-cache-dir", type=Path, default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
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
    parser.add_argument("--warning-threshold-ms", type=float, default=750.0)
    parser.add_argument("--failure-threshold-ms", type=float, default=1_000.0)
    parser.add_argument("--default-audio-mode", choices=("cleaned", "original"), default="cleaned")
    parser.add_argument("--default-vlc-fullscreen", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--default-random-playback", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--default-lyrics-enabled", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--max-video-height", type=int, default=1080)
    parser.add_argument("--realtime-video", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--media-input-mode", choices=("ytdlp-pipe", "direct"), default="ytdlp-pipe")
    parser.add_argument("--audio-bitrate", default="192k")
    parser.add_argument("--original-audio-bitrate", default="192k")
    parser.add_argument("--audio-pipe-lead-seconds", type=float, default=1.0)
    parser.add_argument("--input-queue-chunks", type=int, default=4_096)
    parser.add_argument("--output-queue-chunks", type=int, default=64)
    parser.add_argument("--audio-pipe-queue-chunks", type=int, default=8)
    parser.add_argument("--audio-source-queue-chunks", type=int, default=512)
    parser.add_argument("--ffmpeg-input-queue-packets", type=int, default=4096)
    parser.add_argument("--consumer-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--media-start-timeout-seconds", type=float, default=45.0)
    parser.add_argument("--muxer-shutdown-timeout-seconds", type=float, default=15.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--ffprobe", default=None)
    parser.add_argument("--yt-dlp", default=None)
    parser.add_argument("--user-data-dir", type=Path, default=Path.home() / ".kapp")
    parser.add_argument("--packaged", action="store_true")
    parser.add_argument("--disable-ytdlp-updates", action="store_true")
    parser.add_argument("--ytdlp-channel", choices=("nightly", "stable"), default="nightly")
    configured_defaults: dict[str, Any] = {}
    if config_args.config is not None:
        configured_defaults = config_to_argparse_defaults(load_app_config(config_args.config))
    parser.set_defaults(**configured_defaults, access_token=os.environ.get("KARAOKE_CONTROL_TOKEN") or None)
    args = parser.parse_args()
    if args.model is None:
        args.model = model_name_for_vocal_removal(args.vocal_removal_model)
    return args


if __name__ == "__main__":
    main()
