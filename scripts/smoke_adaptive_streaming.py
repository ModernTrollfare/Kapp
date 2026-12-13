"""Model-free regression coverage for production adaptive streaming primitives."""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke_app.benchmark_streaming_ingestion import StreamingWindowAssembler
from karaoke_app.ingestion import PcmChunk
from karaoke_app.processing import (
    AdaptiveInferenceScheduler,
    AdaptiveOverlapEmitter,
    AdaptiveStreamingWindowAssembler,
    OnlineOverlapEmitter,
)
from karaoke_app.video_stream_cli import create_arg_parser, validate_inference_window_config


def emit_fixed(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    assembler = StreamingWindowAssembler(sample_rate, 2.0, 1.0)
    emitter = OnlineOverlapEmitter(sample_rate)
    outputs: list[np.ndarray] = []
    for start in range(0, samples.shape[0], 7):
        chunk = PcmChunk(0, start, samples[start : start + 7])
        for window in assembler.append(chunk):
            outputs.extend(emitter.push(window.samples))
    outputs.extend(emitter.finish())
    return np.concatenate(outputs, axis=0)


def emit_adaptive_at_floor(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    assembler = AdaptiveStreamingWindowAssembler(sample_rate, 2.0, 1.0, 20.0)
    emitter = AdaptiveOverlapEmitter(sample_rate)
    outputs: list[np.ndarray] = []
    for start in range(0, samples.shape[0], 7):
        chunk = PcmChunk(0, start, samples[start : start + 7])
        ready = assembler.append(chunk)
        while ready:
            window = ready[0]
            outputs.extend(emitter.push(window.samples, window))
            decision = assembler.complete_window(inference_seconds=3.0)
            if decision.next_window_seconds != 2.0:
                raise RuntimeError("Slow inference did not fall back to the 2s baseline.")
            ready = assembler.pop_ready_windows()
    final_window = assembler.finish_window()
    if final_window is not None:
        outputs.extend(emitter.push(final_window.samples, final_window))
    outputs.extend(emitter.finish())
    return np.concatenate(outputs, axis=0)


def main() -> None:
    parser = create_arg_parser()
    defaults = parser.parse_args([])
    if not defaults.adaptive_inference or defaults.adaptive_max_context_seconds != 20.0:
        raise RuntimeError("Adaptive inference defaults are not enabled with a 20s cap.")
    if parser.parse_args(["--no-adaptive-inference"]).adaptive_inference:
        raise RuntimeError("Adaptive inference feature-disable flag was ignored.")
    validate_inference_window_config(defaults)

    growing = AdaptiveInferenceScheduler(2.0, 1.0, 20.0)
    decision = growing.record(inference_seconds=0.2, input_wait_seconds=0.0)
    if abs(decision.buffer_gain_seconds - 0.8) > 1e-9 or abs(decision.next_window_seconds - 2.4) > 1e-9:
        raise RuntimeError("Positive gain was not reinvested by one half.")
    floor = AdaptiveInferenceScheduler(2.0, 1.0, 20.0)
    decision = floor.record(inference_seconds=3.0, input_wait_seconds=0.0)
    if decision.next_window_seconds != 2.0 or decision.reason != "baseline_fallback":
        raise RuntimeError("Negative gain did not take the full decrease to the baseline.")
    capped = AdaptiveInferenceScheduler(19.5, 1.0, 20.0)
    if capped.record(inference_seconds=0.0, input_wait_seconds=0.0).next_window_seconds != 20.0:
        raise RuntimeError("Adaptive context exceeded or missed its configured cap.")

    rng = np.random.default_rng(7)
    aligned = rng.normal(0.0, 0.1, size=(80, 2)).astype(np.float32)
    fixed = emit_fixed(aligned, sample_rate=10)
    adaptive = emit_adaptive_at_floor(aligned, sample_rate=10)
    if not np.array_equal(fixed, adaptive):
        raise RuntimeError("2s adaptive floor is not byte-identical to fixed overlap output.")

    unaligned = rng.normal(0.0, 0.1, size=(83, 2)).astype(np.float32)
    adaptive_eof = emit_adaptive_at_floor(unaligned, sample_rate=10)
    if adaptive_eof.shape != unaligned.shape:
        raise RuntimeError("Adaptive EOF flush did not preserve exact source duration.")

    print("Adaptive production streaming smoke passed.")


if __name__ == "__main__":
    main()
