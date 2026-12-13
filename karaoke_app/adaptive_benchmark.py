"""Offline feasibility primitives for timestamp-aware variable inference windows."""

from __future__ import annotations

import ctypes
import math
import os
import platform
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Protocol

import numpy as np

from karaoke_app.processing import fit_frame_count, seconds_to_frames


class WindowProcessor(Protocol):
    def process_window(self, window_samples: np.ndarray) -> np.ndarray: ...


@dataclass(frozen=True)
class ScheduledWindow:
    index: int
    start_frame: int
    end_frame: int

    @property
    def frame_count(self) -> int:
        return self.end_frame - self.start_frame


@dataclass(frozen=True)
class CommittedChunk:
    start_frame: int
    end_frame: int
    samples: np.ndarray


@dataclass(frozen=True)
class MemorySnapshot:
    resident_bytes: int | None
    private_bytes: int | None
    gpu_local_usage_bytes: int | None
    gpu_local_budget_bytes: int | None


@dataclass(frozen=True)
class InferenceMetric:
    index: int
    input_start_seconds: float
    input_end_seconds: float
    window_seconds: float
    committed_start_seconds: float
    committed_end_seconds: float
    newly_committed_seconds: float
    inference_latency_ms: float
    decoded_input_wait_seconds: float
    decoded_input_available_seconds: float
    realtime_factor: float
    estimated_buffer_gain_seconds: float
    resident_peak_bytes: int | None
    private_peak_bytes: int | None
    gpu_local_peak_bytes: int | None
    gpu_local_budget_bytes: int | None
    gpu_budget_fraction_peak: float | None


@dataclass(frozen=True)
class PassResult:
    name: str
    samples: np.ndarray
    schedule: list[ScheduledWindow]
    metrics: list[InferenceMetric]
    committed_spans: list[tuple[int, int]]
    exact_timeline: bool
    controller_decisions: list[dict[str, float | int | str]]


@dataclass(frozen=True)
class FeedbackWindowController:
    """Reinvest measured buffer gain into the next inference-window duration."""

    minimum_seconds: float = 2.0
    maximum_seconds: float = 20.0
    positive_gain_fraction: float = 0.5

    def next_window_seconds(self, current_seconds: float, buffer_gain_seconds: float) -> float:
        if buffer_gain_seconds >= 0:
            proposed = current_seconds + buffer_gain_seconds * self.positive_gain_fraction
        else:
            proposed = current_seconds + buffer_gain_seconds
        return min(self.maximum_seconds, max(self.minimum_seconds, proposed))


def build_window_schedule(
    total_frames: int,
    sample_rate: int,
    window_seconds: list[float],
    overlap_seconds: float,
) -> list[ScheduledWindow]:
    """Build contiguous inference spans whose retained overlap becomes the next start."""

    if total_frames <= 0:
        raise ValueError("The benchmark span must contain decoded PCM frames.")
    if sample_rate <= 0:
        raise ValueError("Sample rate must be positive.")
    if not window_seconds:
        raise ValueError("At least one inference-window duration is required.")

    overlap_frames = seconds_to_frames(overlap_seconds, sample_rate)
    if overlap_frames <= 0:
        raise ValueError("Overlap must be positive.")
    window_frames = [seconds_to_frames(value, sample_rate) for value in window_seconds]
    if any(value < overlap_frames * 2 for value in window_frames):
        raise ValueError("Every inference window must be at least two overlaps long.")
    if total_frames < overlap_frames * 2:
        raise ValueError("The benchmark span must be at least two overlaps long.")

    windows: list[ScheduledWindow] = []
    start_frame = 0
    index = 0
    while True:
        requested_frames = window_frames[min(index, len(window_frames) - 1)]
        end_frame = min(total_frames, start_frame + requested_frames)
        if end_frame < total_frames:
            next_start = end_frame - overlap_frames
            # Avoid leaving an EOF window too short to contain a leading and
            # trailing overlap. Extend this window to EOF instead.
            if total_frames - next_start < overlap_frames * 2:
                end_frame = total_frames
        if end_frame - start_frame < overlap_frames * 2:
            raise RuntimeError("Window schedule produced an invalid terminal span.")

        windows.append(ScheduledWindow(index=index, start_frame=start_frame, end_frame=end_frame))
        if end_frame == total_frames:
            break
        start_frame = end_frame - overlap_frames
        index += 1

    return windows


class TimestampedOverlapAccumulator:
    """Offline variable-span reconstruction with a fixed equal-power overlap."""

    def __init__(self, overlap_frames: int) -> None:
        if overlap_frames <= 0:
            raise ValueError("Overlap frames must be positive.")
        self.overlap_frames = overlap_frames
        self.retained_start_frame: int | None = None
        self.retained_tail: np.ndarray | None = None
        self.next_output_frame = 0
        self.fade_in = np.sin(
            np.linspace(0.0, math.pi / 2.0, overlap_frames, endpoint=False, dtype=np.float32)
        )
        self.fade_out = np.cos(
            np.linspace(0.0, math.pi / 2.0, overlap_frames, endpoint=False, dtype=np.float32)
        )

    def push(self, span: ScheduledWindow, processed: np.ndarray) -> CommittedChunk:
        processed = fit_frame_count(processed, span.frame_count)
        if processed.shape[0] < self.overlap_frames * 2:
            raise ValueError("Processed window is too short for the configured overlap.")

        retained_start = span.end_frame - self.overlap_frames
        next_tail = processed[-self.overlap_frames :].copy()
        if self.retained_tail is None:
            if span.start_frame != 0:
                raise ValueError("The first inference span must start at frame zero.")
            committed = processed[: -self.overlap_frames].copy()
            start_frame = span.start_frame
        else:
            if span.start_frame != self.retained_start_frame:
                raise ValueError(
                    "Inference span does not begin at the timestamp of the retained overlap: "
                    f"expected {self.retained_start_frame}, got {span.start_frame}."
                )
            head = processed[: self.overlap_frames]
            crossfade = self.retained_tail * self.fade_out[:, None] + head * self.fade_in[:, None]
            interior = processed[self.overlap_frames : -self.overlap_frames]
            committed = np.concatenate((crossfade, interior), axis=0).astype(np.float32, copy=False)
            start_frame = span.start_frame

        end_frame = retained_start
        if start_frame != self.next_output_frame or committed.shape[0] != end_frame - start_frame:
            raise RuntimeError("Timestamped reconstruction produced a gap, overlap, or frame-count mismatch.")
        self.retained_start_frame = retained_start
        self.retained_tail = next_tail
        self.next_output_frame = end_frame
        return CommittedChunk(start_frame=start_frame, end_frame=end_frame, samples=committed)

    def finish(self) -> CommittedChunk:
        if self.retained_tail is None or self.retained_start_frame is None:
            raise RuntimeError("Cannot finish before at least one inference window is committed.")
        start_frame = self.retained_start_frame
        end_frame = start_frame + self.retained_tail.shape[0]
        if start_frame != self.next_output_frame:
            raise RuntimeError("Retained EOF tail does not follow the committed timeline.")
        samples = self.retained_tail
        self.retained_tail = None
        self.retained_start_frame = None
        self.next_output_frame = end_frame
        return CommittedChunk(start_frame=start_frame, end_frame=end_frame, samples=samples)


class MemoryMonitor:
    """Sample process and optional DXGI memory while a blocking inference runs."""

    def __init__(self, interval_seconds: float = 0.02) -> None:
        self.interval_seconds = interval_seconds
        self.dxgi = DxgiMemoryReader.create()

    @property
    def dxgi_status(self) -> dict[str, Any]:
        return self.dxgi.status()

    def sample_during(self, action: Callable[[], np.ndarray]) -> tuple[np.ndarray, float, list[MemorySnapshot]]:
        samples: list[MemorySnapshot] = []
        stop_event = threading.Event()

        def sample_loop() -> None:
            while not stop_event.is_set():
                samples.append(self.snapshot())
                stop_event.wait(self.interval_seconds)

        thread = threading.Thread(target=sample_loop, name="adaptive-benchmark-memory", daemon=True)
        thread.start()
        started = time.perf_counter()
        try:
            result = action()
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            stop_event.set()
            thread.join(timeout=max(1.0, self.interval_seconds * 4.0))
            samples.append(self.snapshot())
        return result, elapsed_ms, samples

    def snapshot(self) -> MemorySnapshot:
        resident, private = process_memory_bytes()
        gpu_usage, gpu_budget = self.dxgi.read()
        return MemorySnapshot(
            resident_bytes=resident,
            private_bytes=private,
            gpu_local_usage_bytes=gpu_usage,
            gpu_local_budget_bytes=gpu_budget,
        )

    def close(self) -> None:
        self.dxgi.close()


def run_scheduled_pass(
    name: str,
    samples: np.ndarray,
    sample_rate: int,
    processor: WindowProcessor,
    schedule: list[ScheduledWindow],
    overlap_seconds: float,
    monitor: MemoryMonitor,
) -> PassResult:
    overlap_frames = seconds_to_frames(overlap_seconds, sample_rate)
    accumulator = TimestampedOverlapAccumulator(overlap_frames)
    chunks: list[CommittedChunk] = []
    metrics: list[InferenceMetric] = []

    for span in schedule:
        window = samples[span.start_frame : span.end_frame].copy()
        processed, latency_ms, memory_samples = monitor.sample_during(lambda window=window: processor.process_window(window))
        chunk = accumulator.push(span, processed)
        chunks.append(chunk)
        committed_seconds = (chunk.end_frame - chunk.start_frame) / sample_rate
        latency_seconds = latency_ms / 1000.0
        metrics.append(
            make_inference_metric(
                span=span,
                chunk=chunk,
                sample_rate=sample_rate,
                latency_ms=latency_ms,
                memory_samples=memory_samples,
                committed_seconds=committed_seconds,
                latency_seconds=latency_seconds,
                decoded_input_available_seconds=samples.shape[0] / sample_rate,
            )
        )

    chunks.append(accumulator.finish())
    output = np.concatenate([chunk.samples for chunk in chunks], axis=0)
    committed_spans = [(chunk.start_frame, chunk.end_frame) for chunk in chunks]
    exact_timeline = validate_committed_timeline(committed_spans, samples.shape[0])
    if not exact_timeline or output.shape[0] != samples.shape[0]:
        raise RuntimeError(f"{name} reconstruction did not cover the requested PCM span exactly.")
    return PassResult(
        name=name,
        samples=output,
        schedule=schedule,
        metrics=metrics,
        committed_spans=committed_spans,
        exact_timeline=exact_timeline,
        controller_decisions=[],
    )


def run_feedback_pass(
    name: str,
    samples: np.ndarray,
    sample_rate: int,
    processor: WindowProcessor,
    overlap_seconds: float,
    monitor: MemoryMonitor,
    controller: FeedbackWindowController,
) -> PassResult:
    """Choose each next window from the gain measured on the preceding inference."""

    overlap_frames = seconds_to_frames(overlap_seconds, sample_rate)
    if controller.minimum_seconds < overlap_seconds * 2:
        raise ValueError("Feedback minimum window must be at least two overlaps long.")
    if controller.maximum_seconds < controller.minimum_seconds:
        raise ValueError("Feedback maximum window must not be below its minimum.")

    accumulator = TimestampedOverlapAccumulator(overlap_frames)
    chunks: list[CommittedChunk] = []
    schedule: list[ScheduledWindow] = []
    metrics: list[InferenceMetric] = []
    decisions: list[dict[str, float | int | str]] = []
    requested_seconds = controller.minimum_seconds
    start_frame = 0
    index = 0

    while True:
        requested_frames = seconds_to_frames(requested_seconds, sample_rate)
        end_frame = min(samples.shape[0], start_frame + requested_frames)
        if end_frame < samples.shape[0]:
            next_start = end_frame - overlap_frames
            if samples.shape[0] - next_start < overlap_frames * 2:
                end_frame = samples.shape[0]
        span = ScheduledWindow(index=index, start_frame=start_frame, end_frame=end_frame)
        if span.frame_count < overlap_frames * 2:
            raise RuntimeError("Feedback scheduler produced an invalid terminal span.")

        window = samples[span.start_frame : span.end_frame].copy()
        processed, latency_ms, memory_samples = monitor.sample_during(lambda window=window: processor.process_window(window))
        chunk = accumulator.push(span, processed)
        chunks.append(chunk)
        schedule.append(span)
        committed_seconds = (chunk.end_frame - chunk.start_frame) / sample_rate
        latency_seconds = latency_ms / 1000.0
        metric = make_inference_metric(
            span=span,
            chunk=chunk,
            sample_rate=sample_rate,
            latency_ms=latency_ms,
            memory_samples=memory_samples,
            committed_seconds=committed_seconds,
            latency_seconds=latency_seconds,
            decoded_input_available_seconds=samples.shape[0] / sample_rate,
        )
        metrics.append(metric)

        if end_frame == samples.shape[0]:
            decisions.append(
                {
                    "index": index,
                    "currentWindowSeconds": span.frame_count / sample_rate,
                    "bufferGainSeconds": metric.estimated_buffer_gain_seconds,
                    "nextWindowSeconds": span.frame_count / sample_rate,
                    "reason": "eof",
                }
            )
            break

        current_seconds = span.frame_count / sample_rate
        next_seconds = controller.next_window_seconds(current_seconds, metric.estimated_buffer_gain_seconds)
        decisions.append(
            {
                "index": index,
                "currentWindowSeconds": current_seconds,
                "bufferGainSeconds": metric.estimated_buffer_gain_seconds,
                "nextWindowSeconds": next_seconds,
                "reason": "positive-gain-half" if metric.estimated_buffer_gain_seconds >= 0 else "negative-gain-full",
            }
        )
        requested_seconds = next_seconds
        start_frame = end_frame - overlap_frames
        index += 1

    chunks.append(accumulator.finish())
    output = np.concatenate([chunk.samples for chunk in chunks], axis=0)
    committed_spans = [(chunk.start_frame, chunk.end_frame) for chunk in chunks]
    exact_timeline = validate_committed_timeline(committed_spans, samples.shape[0])
    if not exact_timeline or output.shape[0] != samples.shape[0]:
        raise RuntimeError(f"{name} reconstruction did not cover the requested PCM span exactly.")
    return PassResult(
        name=name,
        samples=output,
        schedule=schedule,
        metrics=metrics,
        committed_spans=committed_spans,
        exact_timeline=exact_timeline,
        controller_decisions=decisions,
    )


def run_reference_pass(
    samples: np.ndarray,
    sample_rate: int,
    processor: WindowProcessor,
    monitor: MemoryMonitor,
) -> PassResult:
    span = ScheduledWindow(index=0, start_frame=0, end_frame=samples.shape[0])
    copied = samples.copy()
    processed, latency_ms, memory_samples = monitor.sample_during(lambda: processor.process_window(copied))
    processed = fit_frame_count(processed, samples.shape[0])
    chunk = CommittedChunk(start_frame=0, end_frame=samples.shape[0], samples=processed)
    duration = samples.shape[0] / sample_rate
    metric = make_inference_metric(
        span=span,
        chunk=chunk,
        sample_rate=sample_rate,
        latency_ms=latency_ms,
        memory_samples=memory_samples,
        committed_seconds=duration,
        latency_seconds=latency_ms / 1000.0,
        decoded_input_available_seconds=duration,
    )
    return PassResult(
        name="whole-span-reference",
        samples=processed,
        schedule=[span],
        metrics=[metric],
        committed_spans=[(0, samples.shape[0])],
        exact_timeline=True,
        controller_decisions=[],
    )


def make_inference_metric(
    span: ScheduledWindow,
    chunk: CommittedChunk,
    sample_rate: int,
    latency_ms: float,
    memory_samples: list[MemorySnapshot],
    committed_seconds: float,
    latency_seconds: float,
    decoded_input_available_seconds: float,
) -> InferenceMetric:
    resident_peak = optional_max(snapshot.resident_bytes for snapshot in memory_samples)
    private_peak = optional_max(snapshot.private_bytes for snapshot in memory_samples)
    gpu_peak = optional_max(snapshot.gpu_local_usage_bytes for snapshot in memory_samples)
    gpu_budget = optional_min(snapshot.gpu_local_budget_bytes for snapshot in memory_samples)
    gpu_fraction = gpu_peak / gpu_budget if gpu_peak is not None and gpu_budget else None
    return InferenceMetric(
        index=span.index,
        input_start_seconds=span.start_frame / sample_rate,
        input_end_seconds=span.end_frame / sample_rate,
        window_seconds=span.frame_count / sample_rate,
        committed_start_seconds=chunk.start_frame / sample_rate,
        committed_end_seconds=chunk.end_frame / sample_rate,
        newly_committed_seconds=committed_seconds,
        inference_latency_ms=latency_ms,
        decoded_input_wait_seconds=0.0,
        decoded_input_available_seconds=decoded_input_available_seconds,
        realtime_factor=latency_seconds / committed_seconds if committed_seconds > 0 else math.inf,
        estimated_buffer_gain_seconds=committed_seconds - latency_seconds,
        resident_peak_bytes=resident_peak,
        private_peak_bytes=private_peak,
        gpu_local_peak_bytes=gpu_peak,
        gpu_local_budget_bytes=gpu_budget,
        gpu_budget_fraction_peak=gpu_fraction,
    )


def compare_audio(candidate: np.ndarray, reference: np.ndarray) -> dict[str, float | int]:
    candidate, reference = aligned_audio(candidate, reference)
    candidate64 = candidate.astype(np.float64, copy=False).reshape(-1)
    reference64 = reference.astype(np.float64, copy=False).reshape(-1)
    error = candidate64 - reference64
    epsilon = np.finfo(np.float64).eps
    signal_power = float(np.mean(np.square(reference64)))
    error_power = float(np.mean(np.square(error)))
    candidate_power = float(np.mean(np.square(candidate64)))
    dot = float(np.dot(candidate64, reference64))
    reference_energy = float(np.dot(reference64, reference64))
    scale = dot / max(reference_energy, epsilon)
    target = scale * reference64
    residual = candidate64 - target
    target_power = float(np.mean(np.square(target)))
    residual_power = float(np.mean(np.square(residual)))
    correlation_denominator = math.sqrt(max(candidate_power * signal_power, epsilon))
    return {
        "frameCount": int(candidate.shape[0]),
        "errorRms": math.sqrt(error_power),
        "referenceRms": math.sqrt(signal_power),
        "snrDb": 10.0 * math.log10(max(signal_power, epsilon) / max(error_power, epsilon)),
        "scaleInvariantSdrDb": 10.0 * math.log10(max(target_power, epsilon) / max(residual_power, epsilon)),
        "correlation": dot / (candidate64.size * correlation_denominator),
    }


def classify_feasibility(
    baseline: PassResult,
    adaptive: PassResult,
    reference_scores: dict[str, dict[str, float | int]],
    ground_truth_scores: dict[str, dict[str, float | int]] | None,
    minimum_quality_improvement_db: float,
    maximum_realtime_factor: float,
    maximum_gpu_budget_fraction: float,
    maximum_resident_bytes: int | None,
) -> dict[str, Any]:
    score_source = ground_truth_scores or reference_scores
    baseline_score = float(score_source["baseline"]["scaleInvariantSdrDb"])
    adaptive_score = float(score_source["adaptive"]["scaleInvariantSdrDb"])
    improvement = adaptive_score - baseline_score
    growing_commit = any(metric.newly_committed_seconds > 1.0 + 1e-6 for metric in adaptive.metrics[1:])
    realtime_ok = all(metric.realtime_factor <= maximum_realtime_factor for metric in adaptive.metrics[1:])
    resident_peaks = [metric.resident_peak_bytes for metric in adaptive.metrics if metric.resident_peak_bytes is not None]
    resident_ok = maximum_resident_bytes is None or (bool(resident_peaks) and max(resident_peaks) <= maximum_resident_bytes)
    gpu_fractions = [
        metric.gpu_budget_fraction_peak for metric in adaptive.metrics if metric.gpu_budget_fraction_peak is not None
    ]
    gpu_ok = not gpu_fractions or max(gpu_fractions) <= maximum_gpu_budget_fraction
    checks = {
        "baselineExactTimeline": baseline.exact_timeline,
        "adaptiveExactTimeline": adaptive.exact_timeline,
        "startupWindowIsTwoSeconds": abs(adaptive.metrics[0].window_seconds - 2.0) < 1e-6,
        "growingWindowCommitsMoreThanOneSecond": growing_commit,
        "adaptiveWithinRealtimeLimit": realtime_ok,
        "residentMemoryWithinLimit": resident_ok,
        "gpuMemoryWithinBudgetFraction": gpu_ok,
        "qualityImprovementMeetsThreshold": improvement >= minimum_quality_improvement_db,
    }
    passed = all(checks.values())
    if not passed:
        status = "no-go"
    elif ground_truth_scores is not None:
        status = "quality-backed-go"
    else:
        status = "provisional-go"
    return {
        "status": status,
        "scoreSource": "licensed-ground-truth" if ground_truth_scores is not None else "whole-span-model-reference",
        "qualityMetric": "scaleInvariantSdrDb",
        "baselineScoreDb": baseline_score,
        "adaptiveScoreDb": adaptive_score,
        "qualityImprovementDb": improvement,
        "minimumQualityImprovementDb": minimum_quality_improvement_db,
        "maximumRealtimeFactor": maximum_realtime_factor,
        "maximumGpuBudgetFraction": maximum_gpu_budget_fraction,
        "maximumResidentBytes": maximum_resident_bytes,
        "checks": checks,
        "limitations": [] if ground_truth_scores is not None else [
            "Whole-span MDX is a model reference, not instrumental ground truth.",
            "Provider evidence is complete only after separate DirectML, CoreML, and CPU runs.",
        ],
    }


def pass_to_dict(result: PassResult, sample_rate: int) -> dict[str, Any]:
    return {
        "name": result.name,
        "outputFrameCount": int(result.samples.shape[0]),
        "outputDurationSeconds": result.samples.shape[0] / sample_rate,
        "exactTimeline": result.exact_timeline,
        "schedule": [
            {
                "index": span.index,
                "startSeconds": span.start_frame / sample_rate,
                "endSeconds": span.end_frame / sample_rate,
                "windowSeconds": span.frame_count / sample_rate,
            }
            for span in result.schedule
        ],
        "committedSpans": [
            {"startSeconds": start / sample_rate, "endSeconds": end / sample_rate}
            for start, end in result.committed_spans
        ],
        "inferenceMetrics": [asdict(metric) for metric in result.metrics],
        "controllerDecisions": result.controller_decisions,
        "summary": summarize_pass(result),
    }


def summarize_pass(result: PassResult) -> dict[str, Any]:
    latencies = [metric.inference_latency_ms for metric in result.metrics]
    realtime_factors = [metric.realtime_factor for metric in result.metrics]
    buffer_gains = [metric.estimated_buffer_gain_seconds for metric in result.metrics]
    resident_peaks = [metric.resident_peak_bytes for metric in result.metrics if metric.resident_peak_bytes is not None]
    gpu_peaks = [metric.gpu_local_peak_bytes for metric in result.metrics if metric.gpu_local_peak_bytes is not None]
    gpu_fractions = [
        metric.gpu_budget_fraction_peak for metric in result.metrics if metric.gpu_budget_fraction_peak is not None
    ]
    return {
        "inferenceCount": len(result.metrics),
        "latencyMs": describe_numeric(latencies),
        "realtimeFactor": describe_numeric(realtime_factors),
        "estimatedBufferGainSeconds": describe_numeric(buffer_gains),
        "residentPeakBytes": max(resident_peaks) if resident_peaks else None,
        "gpuLocalPeakBytes": max(gpu_peaks) if gpu_peaks else None,
        "gpuBudgetFractionPeak": max(gpu_fractions) if gpu_fractions else None,
    }


def validate_committed_timeline(spans: list[tuple[int, int]], total_frames: int) -> bool:
    next_frame = 0
    for start_frame, end_frame in spans:
        if start_frame != next_frame or end_frame < start_frame:
            return False
        next_frame = end_frame
    return next_frame == total_frames


def aligned_audio(left: np.ndarray, right: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    left = np.asarray(left, dtype=np.float32)
    right = np.asarray(right, dtype=np.float32)
    if left.ndim != 2 or right.ndim != 2 or left.shape[1] != 2 or right.shape[1] != 2:
        raise ValueError("Quality comparison requires stereo PCM shaped (frames, 2).")
    frame_count = min(left.shape[0], right.shape[0])
    if frame_count <= 0:
        raise ValueError("Quality comparison requires non-empty PCM.")
    return left[:frame_count], right[:frame_count]


def describe_numeric(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "min": None, "mean": None, "max": None}
    return {
        "count": len(values),
        "min": min(values),
        "mean": sum(values) / len(values),
        "max": max(values),
    }


def optional_max(values: Any) -> int | None:
    present = [int(value) for value in values if value is not None]
    return max(present) if present else None


def optional_min(values: Any) -> int | None:
    present = [int(value) for value in values if value is not None and int(value) > 0]
    return min(present) if present else None


def process_memory_bytes() -> tuple[int | None, int | None]:
    if os.name == "nt":
        try:
            class ProcessMemoryCountersEx(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t),
                ]

            counters = ProcessMemoryCountersEx()
            counters.cb = ctypes.sizeof(counters)
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
            get_info.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            get_info.restype = ctypes.c_int
            if get_info(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize), int(counters.PrivateUsage)
        except (AttributeError, OSError, TypeError, ValueError):
            return None, None

    try:
        import resource

        maximum_rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if platform.system() != "Darwin":
            maximum_rss *= 1024
        return maximum_rss, None
    except (ImportError, OSError, ValueError):
        return None, None


class DxgiMemoryReader:
    """Best-effort IDXGIAdapter3 process-local video-memory reader."""

    def __init__(self, adapters: list[ctypes.c_void_p], error: str | None = None) -> None:
        self.adapters = adapters
        self.error = error

    @classmethod
    def create(cls) -> "DxgiMemoryReader":
        if os.name != "nt":
            return cls([], f"DXGI is unavailable on {platform.system()}.")
        try:
            factory = ctypes.c_void_p()
            iid_factory1 = Guid.from_string("770AAE78-F26F-4DBA-A829-253C83D1B387")
            create_factory = ctypes.windll.dxgi.CreateDXGIFactory1
            create_factory.argtypes = [ctypes.POINTER(Guid), ctypes.POINTER(ctypes.c_void_p)]
            create_factory.restype = ctypes.c_long
            result = create_factory(ctypes.byref(iid_factory1), ctypes.byref(factory))
            if result < 0:
                return cls([], f"CreateDXGIFactory1 failed with HRESULT 0x{result & 0xFFFFFFFF:08X}.")

            adapters: list[ctypes.c_void_p] = []
            try:
                index = 0
                while True:
                    adapter1 = ctypes.c_void_p()
                    result = com_call(factory, 12, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                        factory, index, ctypes.byref(adapter1)
                    )
                    if result & 0xFFFFFFFF == 0x887A0002:
                        break
                    if result < 0:
                        break
                    adapter3 = ctypes.c_void_p()
                    iid_adapter3 = Guid.from_string("645967A4-1392-4310-A798-8053CE3E93FD")
                    query_result = com_call(
                        adapter1,
                        0,
                        ctypes.c_long,
                        ctypes.POINTER(Guid),
                        ctypes.POINTER(ctypes.c_void_p),
                    )(adapter1, ctypes.byref(iid_adapter3), ctypes.byref(adapter3))
                    com_release(adapter1)
                    if query_result >= 0 and adapter3.value:
                        adapters.append(adapter3)
                    index += 1
            finally:
                com_release(factory)
            if not adapters:
                return cls([], "No IDXGIAdapter3-compatible adapters were found.")
            return cls(adapters)
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            return cls([], f"DXGI initialization failed: {exc}")

    def read(self) -> tuple[int | None, int | None]:
        readings: list[tuple[int, int]] = []
        for adapter in self.adapters:
            info = DxgiQueryVideoMemoryInfo()
            try:
                result = com_call(
                    adapter,
                    14,
                    ctypes.c_long,
                    ctypes.c_uint,
                    ctypes.c_int,
                    ctypes.POINTER(DxgiQueryVideoMemoryInfo),
                )(adapter, 0, 0, ctypes.byref(info))
            except (OSError, TypeError, ValueError):
                continue
            if result >= 0 and info.Budget > 0:
                readings.append((int(info.CurrentUsage), int(info.Budget)))
        if not readings:
            return None, None
        # The active inference adapter normally has the largest process-local
        # usage. Avoid summing budgets from unrelated GPUs.
        return max(readings, key=lambda value: value[0])

    def status(self) -> dict[str, Any]:
        return {"supported": bool(self.adapters), "adapterCount": len(self.adapters), "error": self.error}

    def close(self) -> None:
        for adapter in self.adapters:
            com_release(adapter)
        self.adapters.clear()


class Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, value: str) -> "Guid":
        import uuid

        parsed = uuid.UUID(value)
        data = parsed.bytes_le
        return cls.from_buffer_copy(data)


class DxgiQueryVideoMemoryInfo(ctypes.Structure):
    _fields_ = [
        ("Budget", ctypes.c_uint64),
        ("CurrentUsage", ctypes.c_uint64),
        ("AvailableForReservation", ctypes.c_uint64),
        ("CurrentReservation", ctypes.c_uint64),
    ]


def com_call(pointer: ctypes.c_void_p, index: int, result_type: Any, *argument_types: Any) -> Any:
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    address = vtable[index]
    return ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *argument_types)(address)


def com_release(pointer: ctypes.c_void_p) -> None:
    if pointer and pointer.value:
        com_call(pointer, 2, ctypes.c_ulong)(pointer)
