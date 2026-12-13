"""Media ingestion helpers for decoding local fixtures into PCM."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import numpy as np


@dataclass(frozen=True)
class DecodedPcm:
    """Interleaved stereo PCM decoded into memory."""

    samples: np.ndarray
    sample_rate: int
    channel_count: int
    source: Path

    @property
    def frame_count(self) -> int:
        return int(self.samples.shape[0])

    @property
    def duration_seconds(self) -> float:
        return self.frame_count / self.sample_rate


@dataclass(frozen=True)
class PcmChunk:
    """A chunk of interleaved stereo PCM from a streaming FFmpeg pipe."""

    index: int
    start_frame: int
    samples: np.ndarray

    @property
    def frame_count(self) -> int:
        return int(self.samples.shape[0])

    @property
    def end_frame(self) -> int:
        return self.start_frame + self.frame_count


def decode_audio_to_pcm(
    source: Path,
    sample_rate: int = 48_000,
    channel_count: int = 2,
    ffmpeg_path: str | None = None,
) -> DecodedPcm:
    """Decode a local media file to float32 PCM without writing media output."""

    source = source.resolve()
    if not source.exists():
        raise FileNotFoundError(f"Input media does not exist: {source}")

    ffmpeg = ffmpeg_path or shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-vn",
        "-ac",
        str(channel_count),
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "pipe:1",
    ]
    process = subprocess.run(command, check=False, capture_output=True)
    if process.returncode != 0:
        stderr = process.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg decode failed for {source}: {stderr}")

    flat = np.frombuffer(process.stdout, dtype=np.float32)
    usable = (flat.size // channel_count) * channel_count
    if usable != flat.size:
        flat = flat[:usable]

    samples = flat.reshape((-1, channel_count)).copy()
    return DecodedPcm(
        samples=samples,
        sample_rate=sample_rate,
        channel_count=channel_count,
        source=source,
    )


def stream_audio_pcm_chunks(
    source: Path | str,
    sample_rate: int = 48_000,
    channel_count: int = 2,
    chunk_frames: int = 4_800,
    ffmpeg_path: str | None = None,
    http_headers: Mapping[str, str] | None = None,
):
    """Yield decoded PCM chunks from FFmpeg stdout without materializing the file."""

    source_arg = normalize_ffmpeg_source(source)

    ffmpeg = ffmpeg_path or shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg was not found on PATH. Run through the audio-separator conda env.")

    bytes_per_sample = np.dtype(np.float32).itemsize
    bytes_per_frame = channel_count * bytes_per_sample
    bytes_per_chunk = chunk_frames * bytes_per_frame
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    extend_ffmpeg_http_options(command, http_headers)
    command.extend(
        [
        "-i",
        source_arg,
        "-vn",
        "-ac",
        str(channel_count),
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "pipe:1",
        ]
    )

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if process.stdout is None:
        raise RuntimeError("Failed to open FFmpeg stdout pipe.")

    chunk_index = 0
    next_frame = 0
    try:
        while True:
            data = process.stdout.read(bytes_per_chunk)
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

        return_code = process.wait()
        if return_code != 0:
            stderr = b""
            if process.stderr is not None:
                stderr = process.stderr.read()
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ffmpeg streaming decode failed for {source_arg}: {message}")
    finally:
        if process.poll() is None:
            process.kill()
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()


def normalize_ffmpeg_source(source: Path | str) -> str:
    if isinstance(source, Path):
        resolved = source.resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"Input media does not exist: {resolved}")
        return str(resolved)
    return source


def format_ffmpeg_headers(headers: Mapping[str, str] | None) -> str:
    if not headers:
        return ""
    return "".join(f"{key}: {value}\r\n" for key, value in headers.items())


def extend_ffmpeg_http_options(command: list[str], headers: Mapping[str, str] | None) -> None:
    if not headers:
        return
    user_agent = find_header(headers, "User-Agent")
    referer = find_header(headers, "Referer")
    if user_agent:
        command.extend(["-user_agent", user_agent])
    if referer:
        command.extend(["-referer", referer])
    header_block = format_ffmpeg_headers(headers)
    if header_block:
        command.extend(["-headers", header_block])


def find_header(headers: Mapping[str, str], name: str) -> str | None:
    folded_name = name.lower()
    for key, value in headers.items():
        if key.lower() == folded_name:
            return value
    return None
