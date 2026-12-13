"""PCM windowing, local ML inference, and overlap reconstruction."""

from __future__ import annotations

import math
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np


VOCAL_REMOVAL_MODELS = {
    "standard": "UVR_MDXNET_KARA_2.onnx",
    "strong": "UVR-MDX-NET-Inst_HQ_3.onnx",
}
DEFAULT_VOCAL_REMOVAL_MODEL = "strong"
DEFAULT_MODEL_PRIORITY = (
    VOCAL_REMOVAL_MODELS[DEFAULT_VOCAL_REMOVAL_MODEL],
    VOCAL_REMOVAL_MODELS["standard"],
)
TARGET_STEM = "Instrumental"
ProviderSpec = str | tuple[str, dict[str, str]]


def model_name_for_vocal_removal(value: str) -> str:
    try:
        return VOCAL_REMOVAL_MODELS[value]
    except KeyError as exc:
        choices = ", ".join(sorted(VOCAL_REMOVAL_MODELS))
        raise ValueError(f"Unsupported vocal removal model: {value}. Choose one of: {choices}.") from exc


@dataclass(frozen=True)
class PcmWindow:
    index: int
    start_frame: int
    end_frame: int
    samples: np.ndarray

    @property
    def frame_count(self) -> int:
        return int(self.samples.shape[0])


@dataclass(frozen=True)
class WindowMetrics:
    index: int
    input_start_seconds: float
    input_end_seconds: float
    output_start_seconds: float
    output_end_seconds: float
    inference_latency_ms: float
    queue_depth_windows: int
    underrun: bool


@dataclass(frozen=True)
class BoundaryMetric:
    previous_window_index: int
    next_window_index: int
    discontinuity_rms: float
    discontinuity_peak: float


@dataclass
class ProcessingStats:
    model_name: str
    provider_names: list[str]
    sample_rate: int
    window_seconds: float
    hop_seconds: float
    processed_windows: int = 0
    underrun_count: int = 0
    warning_count: int = 0
    hard_failure_count: int = 0
    warmup_latency_ms: float = 0.0
    latency_ms: list[float] = field(default_factory=list)
    boundary_metrics: list[BoundaryMetric] = field(default_factory=list)

    def summarize(self) -> dict[str, Any]:
        latencies = self.latency_ms
        boundary_rms = [metric.discontinuity_rms for metric in self.boundary_metrics]
        boundary_peak = [metric.discontinuity_peak for metric in self.boundary_metrics]
        return {
            "modelName": self.model_name,
            "providers": self.provider_names,
            "sampleRate": self.sample_rate,
            "windowSeconds": self.window_seconds,
            "hopSeconds": self.hop_seconds,
            "processedWindows": self.processed_windows,
            "underrunCount": self.underrun_count,
            "warningCount": self.warning_count,
            "hardFailureCount": self.hard_failure_count,
            "warmupLatencyMs": self.warmup_latency_ms,
            "latencyMs": describe_series(latencies),
            "boundaryDiscontinuityRms": describe_series(boundary_rms),
            "boundaryDiscontinuityPeak": describe_series(boundary_peak),
        }


class AudioSeparatorProcessor:
    """Hot in-memory wrapper around audio-separator's MDX model instance."""

    def __init__(
        self,
        models_dir: Path,
        model_name: str | None = None,
        sample_rate: int = 48_000,
        providers: list[ProviderSpec] | None = None,
    ) -> None:
        self.models_dir = models_dir.resolve()
        self.model_name = model_name or choose_default_model(self.models_dir)
        self.sample_rate = sample_rate
        self.provider_specs = providers or choose_onnx_providers()
        self.providers = [provider_name(provider) for provider in self.provider_specs]
        self.provider_options: dict[str, dict[str, str]] = {}
        self.separator: Any | None = None
        self.warmup_latency_ms = 0.0

    def warm_up(self, seconds: float = 2.0) -> None:
        self._ensure_loaded()
        warmup_samples = create_warmup_samples(self.sample_rate, seconds)
        started = time.perf_counter()
        self.process_window(warmup_samples)
        self.warmup_latency_ms = (time.perf_counter() - started) * 1000.0

    def reset_session(self) -> None:
        self.separator = None
        self.providers = [provider_name(provider) for provider in self.provider_specs]
        self.provider_options = {}
        self.warmup_latency_ms = 0.0

    def get_stats(self) -> dict[str, Any]:
        return {
            "modelName": self.model_name,
            "providers": self.providers,
            "providerOptions": self.provider_options,
            "sampleRate": self.sample_rate,
            "loaded": self.separator is not None,
            "warmupLatencyMs": self.warmup_latency_ms,
        }

    def process_window(self, window_samples: np.ndarray) -> np.ndarray:
        separator = self._ensure_loaded()
        return run_memory_bridge(separator, window_samples)

    def _ensure_loaded(self) -> Any:
        if self.separator is not None:
            return self.separator

        from audio_separator.separator import Separator  # type: ignore[import-not-found]

        self.separator = Separator(
            log_level=30,
            model_file_dir=str(self.models_dir),
            output_format="WAV",
            output_single_stem=TARGET_STEM,
            sample_rate=self.sample_rate,
            mdx_params={
                "hop_length": 1024,
                "segment_size": 256,
                "overlap": 0.25,
                "batch_size": 1,
                "enable_denoise": False,
            },
        )
        self.separator.onnx_execution_provider = self.provider_specs
        self.separator.load_model(self.model_name)
        session = find_onnx_session(self.separator)
        if session is not None:
            self.providers = list(session.get_providers())
            self.provider_options = dict(session.get_provider_options())
        return self.separator


class OnlineOverlapEmitter:
    """Emit processed PCM one hop at a time with equal-power crossfade."""

    def __init__(self, hop_frames: int) -> None:
        self.hop_frames = hop_frames
        self.previous_tail: np.ndarray | None = None
        self.fade_in = np.sin(np.linspace(0.0, math.pi / 2.0, hop_frames, endpoint=False, dtype=np.float32))
        self.fade_out = np.cos(np.linspace(0.0, math.pi / 2.0, hop_frames, endpoint=False, dtype=np.float32))

    def push(self, window: np.ndarray) -> list[np.ndarray]:
        window = np.asarray(window, dtype=np.float32)
        if window.shape[0] < self.hop_frames * 2:
            raise ValueError("Online overlap requires a window at least two hops long.")

        head = window[: self.hop_frames]
        tail = window[-self.hop_frames :]
        if self.previous_tail is None:
            self.previous_tail = tail.copy()
            return [head.copy()]

        overlap = self.previous_tail * self.fade_out[:, None] + head * self.fade_in[:, None]
        self.previous_tail = tail.copy()
        return [overlap.astype(np.float32, copy=False)]

    def finish(self) -> list[np.ndarray]:
        if self.previous_tail is None:
            return []
        tail = self.previous_tail
        self.previous_tail = None
        return [tail]


@dataclass(frozen=True)
class AdaptiveWindowDecision:
    window_seconds: float
    committed_seconds: float
    inference_seconds: float
    input_wait_seconds: float
    buffer_gain_seconds: float
    next_window_seconds: float
    reason: str


@dataclass(frozen=True)
class AdaptivePcmWindow:
    index: int
    start_frame: int
    end_frame: int
    samples: np.ndarray
    input_wait_seconds: float
    final: bool = False

    @property
    def frame_count(self) -> int:
        """Decoded source frames represented by this window (excluding EOF padding)."""
        return self.end_frame - self.start_frame

    @property
    def inference_frame_count(self) -> int:
        return int(self.samples.shape[0])


class AdaptiveInferenceScheduler:
    """Feedback controller for inference context using measured buffer gain."""

    def __init__(
        self,
        baseline_seconds: float,
        overlap_seconds: float,
        max_context_seconds: float = 20.0,
    ) -> None:
        if baseline_seconds < overlap_seconds * 2.0:
            raise ValueError("Adaptive baseline must be at least two overlaps long.")
        if max_context_seconds < baseline_seconds:
            raise ValueError("Adaptive maximum context must be at least the baseline window.")
        self.baseline_seconds = baseline_seconds
        self.overlap_seconds = overlap_seconds
        self.max_context_seconds = max_context_seconds
        self.current_window_seconds = baseline_seconds

    def record(
        self,
        inference_seconds: float,
        input_wait_seconds: float,
    ) -> AdaptiveWindowDecision:
        current = self.current_window_seconds
        committed = current - self.overlap_seconds
        gain = committed - inference_seconds - input_wait_seconds
        if gain > 0.0:
            proposed = current + gain / 2.0
            reason = "positive_buffer_gain"
        elif gain < 0.0:
            proposed = current + gain
            reason = "negative_buffer_gain"
        else:
            proposed = current
            reason = "neutral_buffer_gain"

        next_window = min(self.max_context_seconds, max(self.baseline_seconds, proposed))
        if next_window == self.baseline_seconds and proposed < self.baseline_seconds:
            reason = "baseline_fallback"
        elif next_window == self.max_context_seconds and proposed > self.max_context_seconds:
            reason = "maximum_context_cap"
        self.current_window_seconds = next_window
        return AdaptiveWindowDecision(
            window_seconds=current,
            committed_seconds=committed,
            inference_seconds=inference_seconds,
            input_wait_seconds=input_wait_seconds,
            buffer_gain_seconds=gain,
            next_window_seconds=next_window,
            reason=reason,
        )


class AdaptiveStreamingWindowAssembler:
    """Buffer decoded PCM and release one feedback-sized window at a time."""

    def __init__(
        self,
        sample_rate: int,
        baseline_seconds: float,
        overlap_seconds: float,
        max_context_seconds: float = 20.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.overlap_frames = seconds_to_frames(overlap_seconds, sample_rate)
        self.scheduler = AdaptiveInferenceScheduler(
            baseline_seconds=baseline_seconds,
            overlap_seconds=overlap_seconds,
            max_context_seconds=max_context_seconds,
        )
        self.buffer = np.zeros((0, 2), dtype=np.float32)
        self.buffer_start_frame = 0
        self.next_window_start_frame = 0
        self.next_window_index = 0
        self.pending_window: AdaptivePcmWindow | None = None
        self.request_started_at = time.perf_counter()

    @property
    def buffered_frames(self) -> int:
        return int(self.buffer.shape[0])

    @property
    def current_window_seconds(self) -> float:
        return self.scheduler.current_window_seconds

    def append(self, chunk: Any) -> list[AdaptivePcmWindow]:
        if chunk.frame_count == 0:
            return []
        expected_start = self.buffer_start_frame + self.buffered_frames
        if not self.buffer.size:
            self.buffer_start_frame = chunk.start_frame
            self.buffer = chunk.samples.copy()
        else:
            if chunk.start_frame != expected_start:
                raise RuntimeError(
                    f"Non-contiguous PCM input: expected frame {expected_start}, got {chunk.start_frame}."
                )
            self.buffer = np.concatenate((self.buffer, chunk.samples), axis=0)
        return self.pop_ready_windows()

    def pop_ready_windows(self) -> list[AdaptivePcmWindow]:
        if self.pending_window is not None:
            return []
        window_frames = seconds_to_frames(self.current_window_seconds, self.sample_rate)
        decoded_end = self.buffer_start_frame + self.buffered_frames
        if self.next_window_start_frame + window_frames > decoded_end:
            return []
        offset = self.next_window_start_frame - self.buffer_start_frame
        if offset < 0:
            raise RuntimeError("Adaptive window assembler dropped frames needed for the next window.")
        start = self.next_window_start_frame
        window = AdaptivePcmWindow(
            index=self.next_window_index,
            start_frame=start,
            end_frame=start + window_frames,
            samples=self.buffer[offset : offset + window_frames].copy(),
            input_wait_seconds=time.perf_counter() - self.request_started_at,
        )
        self.pending_window = window
        return [window]

    def complete_window(self, inference_seconds: float) -> AdaptiveWindowDecision:
        window = self.pending_window
        if window is None:
            raise RuntimeError("No adaptive inference window is pending completion.")
        decision = self.scheduler.record(inference_seconds, window.input_wait_seconds)
        self.next_window_index += 1
        self.next_window_start_frame = window.end_frame - self.overlap_frames
        self._drop_before(self.next_window_start_frame)
        self.pending_window = None
        self.request_started_at = time.perf_counter()
        return decision

    def finish_window(self) -> AdaptivePcmWindow | None:
        """Return a padded final window when decoded EOF extends past the retained overlap."""
        if self.pending_window is not None:
            raise RuntimeError("Cannot finish while an adaptive inference window is pending.")
        decoded_end = self.buffer_start_frame + self.buffered_frames
        available_frames = decoded_end - self.next_window_start_frame
        if self.next_window_index == 0 or available_frames <= self.overlap_frames:
            return None
        offset = self.next_window_start_frame - self.buffer_start_frame
        inference_frames = max(available_frames, self.overlap_frames * 2)
        samples = np.zeros((inference_frames, 2), dtype=np.float32)
        samples[:available_frames] = self.buffer[offset : offset + available_frames]
        return AdaptivePcmWindow(
            index=self.next_window_index,
            start_frame=self.next_window_start_frame,
            end_frame=decoded_end,
            samples=samples,
            input_wait_seconds=time.perf_counter() - self.request_started_at,
            final=True,
        )

    def _drop_before(self, frame: int) -> None:
        drop_count = min(max(0, frame - self.buffer_start_frame), self.buffered_frames)
        if drop_count <= 0:
            return
        self.buffer = self.buffer[drop_count:].copy()
        self.buffer_start_frame += drop_count


class AdaptiveOverlapEmitter:
    """Timestamp-aware overlap emitter supporting variable inference window lengths."""

    def __init__(self, overlap_frames: int) -> None:
        self.overlap_frames = overlap_frames
        self.previous_tail: np.ndarray | None = None
        self.previous_tail_start_frame: int | None = None
        self.fade_in = np.sin(
            np.linspace(0.0, math.pi / 2.0, overlap_frames, endpoint=False, dtype=np.float32)
        )
        self.fade_out = np.cos(
            np.linspace(0.0, math.pi / 2.0, overlap_frames, endpoint=False, dtype=np.float32)
        )

    def push(self, processed: np.ndarray, window: AdaptivePcmWindow) -> list[np.ndarray]:
        processed = fit_frame_count(processed, window.inference_frame_count)[: window.frame_count]
        if processed.shape[0] < self.overlap_frames:
            raise ValueError("Adaptive overlap window is shorter than the fixed overlap.")

        if self.previous_tail is None:
            if window.final:
                return [processed.copy()]
            if processed.shape[0] < self.overlap_frames * 2:
                raise ValueError("Adaptive overlap requires a window at least two overlaps long.")
            self.previous_tail = processed[-self.overlap_frames :].copy()
            self.previous_tail_start_frame = window.end_frame - self.overlap_frames
            return [processed[: -self.overlap_frames].copy()]

        if window.start_frame != self.previous_tail_start_frame:
            raise RuntimeError(
                f"Adaptive overlap discontinuity: expected frame {self.previous_tail_start_frame}, "
                f"got {window.start_frame}."
            )
        head = processed[: self.overlap_frames]
        overlap = self.previous_tail * self.fade_out[:, None] + head * self.fade_in[:, None]
        if window.final:
            self.previous_tail = None
            self.previous_tail_start_frame = None
            remainder = processed[self.overlap_frames :]
            output = np.concatenate((overlap, remainder), axis=0)
            return [output.astype(np.float32, copy=False)]

        if processed.shape[0] < self.overlap_frames * 2:
            raise ValueError("Adaptive overlap requires a window at least two overlaps long.")
        interior = processed[self.overlap_frames : -self.overlap_frames]
        self.previous_tail = processed[-self.overlap_frames :].copy()
        self.previous_tail_start_frame = window.end_frame - self.overlap_frames
        output = np.concatenate((overlap, interior), axis=0)
        return [output.astype(np.float32, copy=False)]

    def finish(self) -> list[np.ndarray]:
        if self.previous_tail is None:
            return []
        tail = self.previous_tail
        self.previous_tail = None
        self.previous_tail_start_frame = None
        return [tail]


def iter_windows(
    samples: np.ndarray,
    sample_rate: int,
    window_seconds: float = 2.0,
    hop_seconds: float = 1.0,
    max_windows: int | None = None,
) -> Iterable[PcmWindow]:
    window_frames = seconds_to_frames(window_seconds, sample_rate)
    hop_frames = seconds_to_frames(hop_seconds, sample_rate)
    if samples.ndim != 2 or samples.shape[1] != 2:
        raise ValueError(f"Expected stereo samples shaped (frames, 2), got {samples.shape}.")

    limit = max(0, samples.shape[0] - window_frames)
    index = 0
    for start_frame in range(0, limit + 1, hop_frames):
        if max_windows is not None and index >= max_windows:
            break
        end_frame = start_frame + window_frames
        yield PcmWindow(
            index=index,
            start_frame=start_frame,
            end_frame=end_frame,
            samples=samples[start_frame:end_frame].copy(),
        )
        index += 1


def run_inference_benchmark(
    samples: np.ndarray,
    sample_rate: int,
    processor: AudioSeparatorProcessor,
    window_seconds: float = 2.0,
    hop_seconds: float = 1.0,
    max_windows: int | None = None,
    warning_threshold_ms: float = 750.0,
    failure_threshold_ms: float = 1_000.0,
) -> tuple[np.ndarray, ProcessingStats, list[WindowMetrics]]:
    window_frames = seconds_to_frames(window_seconds, sample_rate)
    hop_frames = seconds_to_frames(hop_seconds, sample_rate)
    windows = list(iter_windows(samples, sample_rate, window_seconds, hop_seconds, max_windows))
    if not windows:
        raise ValueError("Not enough decoded PCM to fill one inference window.")

    processor.warm_up()
    stats = ProcessingStats(
        model_name=processor.model_name,
        provider_names=processor.providers,
        sample_rate=sample_rate,
        window_seconds=window_seconds,
        hop_seconds=hop_seconds,
        warmup_latency_ms=processor.warmup_latency_ms,
    )
    metrics: list[WindowMetrics] = []
    processed: list[np.ndarray] = []

    for window in windows:
        started = time.perf_counter()
        processed_window = processor.process_window(window.samples)
        latency_ms = (time.perf_counter() - started) * 1000.0
        processed_window = fit_frame_count(processed_window, window_frames)
        processed.append(processed_window)

        underrun = latency_ms >= failure_threshold_ms
        stats.processed_windows += 1
        stats.underrun_count += int(underrun)
        stats.warning_count += int(latency_ms >= warning_threshold_ms)
        stats.hard_failure_count += int(underrun)
        stats.latency_ms.append(latency_ms)

        remaining = max(0, len(windows) - window.index - 1)
        metrics.append(
            WindowMetrics(
                index=window.index,
                input_start_seconds=window.start_frame / sample_rate,
                input_end_seconds=window.end_frame / sample_rate,
                output_start_seconds=window.start_frame / sample_rate,
                output_end_seconds=window.end_frame / sample_rate,
                inference_latency_ms=latency_ms,
                queue_depth_windows=remaining,
                underrun=underrun,
            )
        )

    output = equal_power_overlap_add(processed, hop_frames)
    stats.boundary_metrics = measure_boundaries(processed, hop_frames)
    return output, stats, metrics


def run_memory_bridge(separator: Any, window_samples: np.ndarray) -> np.ndarray:
    from audio_separator.separator.uvr_lib_v5 import spec_utils  # type: ignore[import-not-found]

    model = separator.model_instance
    if model is None:
        raise RuntimeError("audio-separator model is not loaded.")

    input_frames = np.asarray(window_samples, dtype=np.float32)
    if input_frames.ndim != 2 or input_frames.shape[1] != 2:
        raise ValueError(f"Expected stereo window shaped (frames, 2), got {input_frames.shape}.")

    mix = model.prepare_mix(input_frames)
    mix = spec_utils.normalize(
        wave=mix,
        max_peak=model.normalization_threshold,
        min_peak=model.amplification_threshold,
    )
    source = model.demix(mix)

    primary_stem = str(getattr(model, "primary_stem_name", "")).lower()
    if primary_stem == TARGET_STEM.lower():
        stem = source.T
    else:
        stem = mix.T - source.T

    stem = spec_utils.normalize(
        wave=stem,
        max_peak=model.normalization_threshold,
        min_peak=model.amplification_threshold,
    )
    stem = np.asarray(stem, dtype=np.float32)
    if stem.ndim == 3:
        stem = stem.reshape((stem.shape[0], stem.shape[1]))
    if stem.shape[1] != 2:
        raise RuntimeError(f"Expected stereo model output, got shape {stem.shape}.")
    return stem


def equal_power_overlap_add(windows: list[np.ndarray], hop_frames: int) -> np.ndarray:
    if not windows:
        return np.zeros((0, 2), dtype=np.float32)

    window_frames = int(windows[0].shape[0])
    output_frames = hop_frames * (len(windows) - 1) + window_frames
    output = np.zeros((output_frames, 2), dtype=np.float32)

    fade_in = np.sin(np.linspace(0.0, math.pi / 2.0, hop_frames, endpoint=False, dtype=np.float32))
    fade_out = np.cos(np.linspace(0.0, math.pi / 2.0, hop_frames, endpoint=False, dtype=np.float32))

    for index, window in enumerate(windows):
        weighted = window.copy()
        if index > 0:
            weighted[:hop_frames] *= fade_in[:, None]
        if index < len(windows) - 1:
            weighted[-hop_frames:] *= fade_out[:, None]

        start = index * hop_frames
        output[start : start + window_frames] += weighted

    return output


def measure_boundaries(windows: list[np.ndarray], hop_frames: int) -> list[BoundaryMetric]:
    metrics: list[BoundaryMetric] = []
    if len(windows) < 2:
        return metrics

    for index in range(1, len(windows)):
        previous_tail = windows[index - 1][-hop_frames:]
        next_head = windows[index][:hop_frames]
        diff = next_head - previous_tail
        metrics.append(
            BoundaryMetric(
                previous_window_index=index - 1,
                next_window_index=index,
                discontinuity_rms=float(np.sqrt(np.mean(np.square(diff)))),
                discontinuity_peak=float(np.max(np.abs(diff))),
            )
        )
    return metrics


def fit_frame_count(samples: np.ndarray, target_frames: int) -> np.ndarray:
    samples = np.asarray(samples, dtype=np.float32)
    if samples.shape[0] == target_frames:
        return samples
    if samples.shape[0] > target_frames:
        return samples[:target_frames].copy()

    padded = np.zeros((target_frames, 2), dtype=np.float32)
    padded[: samples.shape[0]] = samples
    return padded


def create_warmup_samples(sample_rate: int, seconds: float) -> np.ndarray:
    frame_count = seconds_to_frames(seconds, sample_rate)
    t = np.arange(frame_count, dtype=np.float32) / np.float32(sample_rate)
    centered = np.float32(0.12) * np.sin(np.float32(2.0 * math.pi * 220.0) * t)
    side = np.float32(0.04) * np.sin(np.float32(2.0 * math.pi * 440.0) * t)
    return np.stack((centered + side, centered - side), axis=1).astype(np.float32)


def choose_default_model(models_dir: Path) -> str:
    for candidate in DEFAULT_MODEL_PRIORITY:
        if (models_dir / candidate).exists():
            return candidate
    models = sorted(models_dir.glob("*.onnx"))
    if not models:
        raise FileNotFoundError(f"No ONNX models found in {models_dir}.")
    return models[0].name


def choose_onnx_providers() -> list[ProviderSpec]:
    import onnxruntime as ort  # type: ignore[import-not-found]

    available = list(ort.get_available_providers())
    providers: list[ProviderSpec] = []
    if "CoreMLExecutionProvider" in available:
        providers.append("CoreMLExecutionProvider")
    if "DmlExecutionProvider" in available:
        providers.append("DmlExecutionProvider")
    if "CPUExecutionProvider" in available:
        providers.append("CPUExecutionProvider")
    return providers or available


def provider_name(provider: ProviderSpec) -> str:
    return provider[0] if isinstance(provider, tuple) else provider


def find_onnx_session(separator: Any) -> Any | None:
    model = getattr(separator, "model_instance", None)
    model_run = getattr(model, "model_run", None)
    for cell in getattr(model_run, "__closure__", None) or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if hasattr(value, "get_providers") and hasattr(value, "get_provider_options"):
            return value
    return None


def describe_series(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "min": None, "median": None, "max": None, "mean": None}
    return {
        "count": len(values),
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
        "mean": statistics.fmean(values),
    }


def seconds_to_frames(seconds: float, sample_rate: int) -> int:
    return int(round(seconds * sample_rate))


def metrics_to_dict(metrics: list[WindowMetrics]) -> list[dict[str, Any]]:
    return [asdict(metric) for metric in metrics]
