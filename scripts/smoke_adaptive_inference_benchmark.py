"""Deterministic smoke coverage for adaptive-inference feasibility primitives."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke_app.adaptive_benchmark import (
    FeedbackWindowController,
    MemorySnapshot,
    TimestampedOverlapAccumulator,
    build_window_schedule,
    classify_feasibility,
    compare_audio,
    run_feedback_pass,
    run_scheduled_pass,
    validate_committed_timeline,
)
from karaoke_app.benchmark_adaptive_inference import write_audio_artifacts


class IdentityProcessor:
    def process_window(self, window_samples: np.ndarray) -> np.ndarray:
        return window_samples.copy()


class DeterministicMonitor:
    def sample_during(self, action):
        snapshot = MemorySnapshot(
            resident_bytes=128 * 1024 * 1024,
            private_bytes=96 * 1024 * 1024,
            gpu_local_usage_bytes=64 * 1024 * 1024,
            gpu_local_budget_bytes=1024 * 1024 * 1024,
        )
        return action(), 100.0, [snapshot]


def main() -> None:
    sample_rate = 10
    total_frames = 120
    overlap_seconds = 1.0
    t = np.arange(total_frames, dtype=np.float32) / np.float32(sample_rate)
    source = np.stack((np.sin(t), np.cos(t)), axis=1).astype(np.float32)

    adaptive_schedule = build_window_schedule(total_frames, sample_rate, [2.0, 4.0, 8.0], overlap_seconds)
    assert_spans(adaptive_schedule, [(0, 20), (10, 50), (40, 120)])
    baseline_schedule = build_window_schedule(total_frames, sample_rate, [2.0], overlap_seconds)
    assert_spans(baseline_schedule, [(index * 10, index * 10 + 20) for index in range(11)])

    accumulator = TimestampedOverlapAccumulator(10)
    chunks = [
        accumulator.push(span, source[span.start_frame : span.end_frame]) for span in adaptive_schedule
    ]
    chunks.append(accumulator.finish())
    committed_spans = [(chunk.start_frame, chunk.end_frame) for chunk in chunks]
    if committed_spans != [(0, 10), (10, 40), (40, 110), (110, 120)]:
        raise RuntimeError(f"Unexpected committed spans: {committed_spans}")
    if not validate_committed_timeline(committed_spans, total_frames):
        raise RuntimeError("Adaptive committed spans did not cover the timeline exactly.")
    reconstructed = np.concatenate([chunk.samples for chunk in chunks], axis=0)
    if reconstructed.shape != source.shape:
        raise RuntimeError(f"EOF flush changed output duration: {reconstructed.shape}")

    monitor = DeterministicMonitor()
    baseline = run_scheduled_pass(
        "baseline", source, sample_rate, IdentityProcessor(), baseline_schedule, overlap_seconds, monitor
    )
    adaptive = run_scheduled_pass(
        "adaptive", source, sample_rate, IdentityProcessor(), adaptive_schedule, overlap_seconds, monitor
    )
    if not any(metric.newly_committed_seconds > 1.0 for metric in adaptive.metrics[1:]):
        raise RuntimeError("Growing windows did not commit a variable trusted interior.")
    if adaptive.metrics[-1].estimated_buffer_gain_seconds <= 0:
        raise RuntimeError("Deterministic adaptive window should have positive buffer gain.")
    if adaptive.metrics[-1].gpu_budget_fraction_peak != 0.0625:
        raise RuntimeError("GPU budget fraction was not propagated into inference metrics.")

    controller = FeedbackWindowController(minimum_seconds=2.0, maximum_seconds=5.0)
    if controller.next_window_seconds(4.0, 2.0) != 5.0:
        raise RuntimeError("Positive gain should reinvest half and respect the context cap.")
    if controller.next_window_seconds(4.0, -1.25) != 2.75:
        raise RuntimeError("Negative gain should apply the full decrease.")
    if controller.next_window_seconds(2.0, -3.0) != 2.0:
        raise RuntimeError("Negative gain should not cross the 2-second baseline.")
    feedback = run_feedback_pass(
        "feedback",
        source,
        sample_rate,
        IdentityProcessor(),
        overlap_seconds,
        monitor,
        controller,
    )
    if feedback.schedule[0].frame_count != 20 or not feedback.exact_timeline:
        raise RuntimeError("Feedback scheduling must preserve the 2-second startup and exact timeline.")
    selected_windows = [decision["nextWindowSeconds"] for decision in feedback.controller_decisions[:-1]]
    if not selected_windows or max(float(value) for value in selected_windows) > 5.0:
        raise RuntimeError(f"Feedback windows exceeded their configured cap: {selected_windows}")
    if not any(float(value) > 2.0 for value in selected_windows):
        raise RuntimeError(f"Positive gain did not grow the feedback window: {selected_windows}")

    clean = source
    noisy = source + np.float32(0.15) * np.stack((np.sin(t * 3.1), np.cos(t * 2.7)), axis=1)
    clean_score = compare_audio(clean, clean)
    noisy_score = compare_audio(noisy, clean)
    if not clean_score["scaleInvariantSdrDb"] > noisy_score["scaleInvariantSdrDb"]:
        raise RuntimeError("Quality metrics do not rank aligned identical PCM above distorted PCM.")
    if not math.isclose(float(clean_score["correlation"]), 1.0, rel_tol=1e-6):
        raise RuntimeError(f"Identical PCM correlation should be one: {clean_score}")

    decision = classify_feasibility(
        baseline=baseline,
        adaptive=adaptive,
        reference_scores={
            "baseline": {"scaleInvariantSdrDb": 5.0},
            "adaptive": {"scaleInvariantSdrDb": 6.0},
        },
        ground_truth_scores=None,
        minimum_quality_improvement_db=0.25,
        maximum_realtime_factor=1.0,
        maximum_gpu_budget_fraction=0.85,
        maximum_resident_bytes=256 * 1024 * 1024,
    )
    if decision["status"] != "provisional-go" or not all(decision["checks"].values()):
        raise RuntimeError(f"Expected all deterministic gates to pass: {decision}")

    failed_decision = classify_feasibility(
        baseline=baseline,
        adaptive=adaptive,
        reference_scores={
            "baseline": {"scaleInvariantSdrDb": 6.0},
            "adaptive": {"scaleInvariantSdrDb": 5.0},
        },
        ground_truth_scores=None,
        minimum_quality_improvement_db=0.25,
        maximum_realtime_factor=1.0,
        maximum_gpu_budget_fraction=0.85,
        maximum_resident_bytes=256 * 1024 * 1024,
    )
    if failed_decision["status"] != "no-go" or failed_decision["checks"]["qualityImprovementMeetsThreshold"]:
        raise RuntimeError(f"Quality regression should produce a no-go result: {failed_decision}")

    if write_audio_artifacts(None, sample_rate, {"test": source}) != {}:
        raise RuntimeError("Audio artifacts must remain disabled unless an output directory is specified.")
    with tempfile.TemporaryDirectory() as temp_dir:
        written = write_audio_artifacts(Path(temp_dir), sample_rate, {"test": source})
        artifact = Path(written["test"])
        with wave.open(str(artifact), "rb") as audio:
            if (
                audio.getnchannels() != 2
                or audio.getsampwidth() != 2
                or audio.getframerate() != sample_rate
                or audio.getnframes() != total_frames
            ):
                raise RuntimeError("WAV artifact metadata does not preserve the aligned benchmark PCM contract.")

    print("Adaptive-inference feasibility smoke passed.")


def assert_spans(schedule, expected: list[tuple[int, int]]) -> None:
    actual = [(span.start_frame, span.end_frame) for span in schedule]
    if actual != expected:
        raise RuntimeError(f"Unexpected schedule. Expected {expected}, got {actual}")


if __name__ == "__main__":
    main()
