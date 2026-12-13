"""CLI for the offline adaptive-inference feasibility benchmark."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from karaoke_app.adaptive_benchmark import (
    FeedbackWindowController,
    MemoryMonitor,
    build_window_schedule,
    classify_feasibility,
    compare_audio,
    pass_to_dict,
    run_reference_pass,
    run_feedback_pass,
    run_scheduled_pass,
)
from karaoke_app.ingestion import decode_audio_to_pcm
from karaoke_app.processing import AudioSeparatorProcessor, seconds_to_frames


def main() -> None:
    args = parse_args()
    started = time.perf_counter()
    decoded = decode_audio_to_pcm(
        source=args.input,
        sample_rate=args.sample_rate,
        channel_count=2,
        ffmpeg_path=args.ffmpeg,
    )
    analysis_samples = select_analysis_span(
        decoded.samples,
        decoded.sample_rate,
        args.analysis_offset_seconds,
        args.analysis_seconds,
    )
    ground_truth = decode_ground_truth(args, analysis_samples.shape[0])

    schedule_seconds = None
    if args.adaptive_mode == "fixed":
        schedule_seconds = parse_window_schedule(args.window_schedule)
        if abs(schedule_seconds[0] - 2.0) > 1e-6:
            raise ValueError("The fixed adaptive schedule must start with a 2-second window.")
    baseline_schedule = build_window_schedule(
        analysis_samples.shape[0],
        decoded.sample_rate,
        [2.0],
        args.overlap_seconds,
    )
    adaptive_schedule = None
    if args.adaptive_mode == "fixed":
        assert schedule_seconds is not None
        adaptive_schedule = build_window_schedule(
            analysis_samples.shape[0],
            decoded.sample_rate,
            schedule_seconds,
            args.overlap_seconds,
        )

    processor = AudioSeparatorProcessor(
        models_dir=args.models_dir,
        model_name=args.model,
        sample_rate=decoded.sample_rate,
        providers=providers_for_mode(args.inference_provider, args.coreml_cache_dir),
    )
    processor.warm_up(2.0)
    monitor = MemoryMonitor(interval_seconds=args.memory_sample_interval_ms / 1000.0)
    try:
        baseline = run_scheduled_pass(
            "fixed-2s-1s",
            analysis_samples,
            decoded.sample_rate,
            processor,
            baseline_schedule,
            args.overlap_seconds,
            monitor,
        )
        if args.adaptive_mode == "feedback":
            adaptive = run_feedback_pass(
                "adaptive-feedback",
                analysis_samples,
                decoded.sample_rate,
                processor,
                args.overlap_seconds,
                monitor,
                FeedbackWindowController(
                    minimum_seconds=2.0,
                    maximum_seconds=args.maximum_context_seconds,
                    positive_gain_fraction=0.5,
                ),
            )
        else:
            assert adaptive_schedule is not None
            adaptive = run_scheduled_pass(
                "adaptive-fixed-schedule",
                analysis_samples,
                decoded.sample_rate,
                processor,
                adaptive_schedule,
                args.overlap_seconds,
                monitor,
            )
        reference = run_reference_pass(analysis_samples, decoded.sample_rate, processor, monitor)

        reference_scores = {
            "baseline": compare_audio(baseline.samples, reference.samples),
            "adaptive": compare_audio(adaptive.samples, reference.samples),
        }
        ground_truth_scores = None
        if ground_truth is not None:
            ground_truth_scores = {
                "baseline": compare_audio(baseline.samples, ground_truth),
                "adaptive": compare_audio(adaptive.samples, ground_truth),
                "wholeSpanReference": compare_audio(reference.samples, ground_truth),
            }
        decision = classify_feasibility(
            baseline=baseline,
            adaptive=adaptive,
            reference_scores=reference_scores,
            ground_truth_scores=ground_truth_scores,
            minimum_quality_improvement_db=args.minimum_quality_improvement_db,
            maximum_realtime_factor=args.maximum_realtime_factor,
            maximum_gpu_budget_fraction=args.maximum_gpu_budget_fraction,
            maximum_resident_bytes=(
                int(args.maximum_resident_mb * 1024 * 1024) if args.maximum_resident_mb is not None else None
            ),
        )
        audio_artifacts = write_audio_artifacts(
            args.audio_artifacts_dir,
            decoded.sample_rate,
            {
                "input-span": analysis_samples,
                "fixed-2s-1s": baseline.samples,
                adaptive.name: adaptive.samples,
                "whole-span-reference": reference.samples,
            },
        )
        result = {
            "schemaVersion": 1,
            "benchmark": "adaptive-inference-feasibility",
            "system": {
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "requestedProvider": args.inference_provider,
                "activeProviders": processor.providers,
                "providerOptions": processor.provider_options,
            },
            "input": {
                "path": str(decoded.source),
                "sampleRate": decoded.sample_rate,
                "channelCount": decoded.channel_count,
                "sourceDurationSeconds": decoded.duration_seconds,
                "analysisOffsetSeconds": args.analysis_offset_seconds,
                "analysisDurationSeconds": analysis_samples.shape[0] / decoded.sample_rate,
                "analysisFrameCount": int(analysis_samples.shape[0]),
                "groundTruthPath": str(args.ground_truth.resolve()) if args.ground_truth is not None else None,
            },
            "configuration": {
                "overlapSeconds": args.overlap_seconds,
                "adaptiveMode": args.adaptive_mode,
                "adaptiveWindowScheduleSeconds": schedule_seconds,
                "minimumContextSeconds": 2.0,
                "maximumContextSeconds": args.maximum_context_seconds,
                "positiveGainFraction": 0.5,
                "minimumQualityImprovementDb": args.minimum_quality_improvement_db,
                "maximumRealtimeFactor": args.maximum_realtime_factor,
                "maximumGpuBudgetFraction": args.maximum_gpu_budget_fraction,
                "maximumResidentMb": args.maximum_resident_mb,
                "memorySampleIntervalMs": args.memory_sample_interval_ms,
            },
            "model": {
                "name": processor.model_name,
                "warmupLatencyMs": processor.warmup_latency_ms,
            },
            "memory": {"dxgi": monitor.dxgi_status},
            "passes": {
                "baseline": pass_to_dict(baseline, decoded.sample_rate),
                "adaptive": pass_to_dict(adaptive, decoded.sample_rate),
                "wholeSpanReference": pass_to_dict(reference, decoded.sample_rate),
            },
            "quality": {
                "againstWholeSpanReference": reference_scores,
                "againstLicensedGroundTruth": ground_truth_scores,
            },
            "decision": decision,
            "output": {
                "persistentMediaWritten": bool(audio_artifacts),
                "audioArtifacts": audio_artifacts,
                "metricsJson": str(args.metrics_json.resolve()),
            },
            "totalElapsedMs": (time.perf_counter() - started) * 1000.0,
        }
    finally:
        monitor.close()

    args.metrics_json.parent.mkdir(parents=True, exist_ok=True)
    args.metrics_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print_summary(result)
    print(f"Metrics JSON: {args.metrics_json.resolve()}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate adaptive inference without changing production playback.")
    parser.add_argument("--input", type=Path, default=Path("testAsset/generated_test.wav"))
    parser.add_argument("--ground-truth", type=Path, default=None)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--sample-rate", type=int, default=48_000)
    parser.add_argument("--analysis-offset-seconds", type=float, default=0.0)
    parser.add_argument("--analysis-seconds", type=float, default=12.0)
    parser.add_argument("--window-schedule", default="2,4,8")
    parser.add_argument("--adaptive-mode", choices=("feedback", "fixed"), default="feedback")
    parser.add_argument("--maximum-context-seconds", type=float, default=20.0)
    parser.add_argument("--overlap-seconds", type=float, default=1.0)
    parser.add_argument("--inference-provider", choices=("auto", "dml", "coreml", "cpu"), default="auto")
    parser.add_argument("--coreml-cache-dir", type=Path, default=None)
    parser.add_argument("--minimum-quality-improvement-db", type=float, default=0.25)
    parser.add_argument("--maximum-realtime-factor", type=float, default=1.0)
    parser.add_argument("--maximum-gpu-budget-fraction", type=float, default=0.85)
    parser.add_argument("--maximum-resident-mb", type=float, default=None)
    parser.add_argument("--memory-sample-interval-ms", type=float, default=20.0)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument(
        "--metrics-json",
        type=Path,
        default=Path("artifacts/adaptive-inference-feasibility.json"),
    )
    parser.add_argument(
        "--audio-artifacts-dir",
        type=Path,
        default=None,
        help="Opt in to aligned PCM WAV output for listening comparisons.",
    )
    args = parser.parse_args()
    if args.analysis_offset_seconds < 0 or args.analysis_seconds <= 0:
        parser.error("Analysis offset must be non-negative and duration must be positive.")
    if args.memory_sample_interval_ms <= 0:
        parser.error("Memory sampling interval must be positive.")
    if args.maximum_context_seconds < 2.0:
        parser.error("Maximum context duration must be at least the 2-second baseline.")
    return args


def select_analysis_span(
    samples: np.ndarray,
    sample_rate: int,
    offset_seconds: float,
    duration_seconds: float,
) -> np.ndarray:
    start = seconds_to_frames(offset_seconds, sample_rate)
    end = start + seconds_to_frames(duration_seconds, sample_rate)
    if start >= samples.shape[0]:
        raise ValueError("Analysis offset is beyond the decoded source duration.")
    if end > samples.shape[0]:
        raise ValueError("Requested analysis span extends beyond the decoded source duration.")
    return samples[start:end].copy()


def decode_ground_truth(args: argparse.Namespace, expected_frames: int) -> np.ndarray | None:
    if args.ground_truth is None:
        return None
    decoded = decode_audio_to_pcm(
        source=args.ground_truth,
        sample_rate=args.sample_rate,
        channel_count=2,
        ffmpeg_path=args.ffmpeg,
    )
    selected = select_analysis_span(
        decoded.samples,
        decoded.sample_rate,
        args.analysis_offset_seconds,
        args.analysis_seconds,
    )
    if selected.shape[0] != expected_frames:
        raise ValueError("Ground-truth PCM does not align with the selected source span.")
    return selected


def parse_window_schedule(value: str) -> list[float]:
    try:
        durations = [float(part.strip()) for part in value.split(",") if part.strip()]
    except ValueError as exc:
        raise ValueError("Window schedule must be a comma-separated list of seconds.") from exc
    if not durations or any(duration <= 0 for duration in durations):
        raise ValueError("Window schedule must contain positive durations.")
    return durations


def providers_for_mode(mode: str, coreml_cache_dir: Path | None) -> list[Any] | None:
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
            if not any(character.isspace() for character in str(cache_path)):
                cache_path.mkdir(parents=True, exist_ok=True)
                options["ModelCacheDirectory"] = str(cache_path)
        return [("CoreMLExecutionProvider", options), "CPUExecutionProvider"]
    return None


def write_audio_artifacts(
    output_dir: Path | None,
    sample_rate: int,
    outputs: dict[str, np.ndarray],
) -> dict[str, str]:
    if output_dir is None:
        return {}
    resolved_dir = output_dir.expanduser().resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    for name, samples in outputs.items():
        path = resolved_dir / f"{name}.wav"
        write_pcm16_wav(path, samples, sample_rate)
        written[name] = str(path)
    return written


def write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim != 2 or samples.shape[1] != 2:
        raise ValueError(f"Audio artifact must be stereo PCM shaped (frames, 2), got {samples.shape}.")
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = np.rint(clipped * np.float32(32767.0)).astype("<i2", copy=False)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(pcm.tobytes(order="C"))


def print_summary(result: dict[str, Any]) -> None:
    decision = result["decision"]
    baseline = result["passes"]["baseline"]["summary"]
    adaptive = result["passes"]["adaptive"]["summary"]
    quality = result["quality"]["againstWholeSpanReference"]
    print("Adaptive-inference feasibility benchmark")
    print(f"Provider: {', '.join(result['system']['activeProviders'])}")
    print(
        "Span: "
        f"{result['input']['analysisDurationSeconds']:.2f}s; "
        f"mode={result['configuration']['adaptiveMode']}; "
        f"maxContext={result['configuration']['maximumContextSeconds']:.2f}s; "
        f"overlap={result['configuration']['overlapSeconds']:.2f}s"
    )
    print(
        "Inference latency max: "
        f"baseline={baseline['latencyMs']['max']:.1f}ms; "
        f"adaptive={adaptive['latencyMs']['max']:.1f}ms"
    )
    print(
        "Reference SI-SDR: "
        f"baseline={quality['baseline']['scaleInvariantSdrDb']:.3f}dB; "
        f"adaptive={quality['adaptive']['scaleInvariantSdrDb']:.3f}dB; "
        f"delta={decision['qualityImprovementDb']:.3f}dB"
    )
    print(f"Decision: {decision['status']}")
    failed = [name for name, passed in decision["checks"].items() if not passed]
    if failed:
        print(f"Failed gates: {', '.join(failed)}")
    print(f"Persistent media written: {str(result['output']['persistentMediaWritten']).lower()}")
    for name, path in result["output"]["audioArtifacts"].items():
        print(f"Audio artifact ({name}): {path}")


if __name__ == "__main__":
    main()
