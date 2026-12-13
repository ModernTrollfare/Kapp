"""Generate deterministic PCM for dataflow/timing tests, not vocal-removal quality."""
from pathlib import Path
import math
import struct
import wave


def main():
    target = Path(__file__).resolve().parents[1] / "testAsset" / "generated_test.wav"
    target.parent.mkdir(parents=True, exist_ok=True)
    sample_rate, duration = 48000, 12
    with wave.open(str(target), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        for second in range(duration):
            frames = bytearray()
            for offset in range(sample_rate):
                t = second + offset / sample_rate
                envelope = min(1.0, t / 0.05, (duration - t) / 0.05)
                left = int(6000 * envelope * math.sin(2 * math.pi * 220 * t))
                right = int(6000 * envelope * math.sin(2 * math.pi * 330 * t))
                frames.extend(struct.pack("<hh", left, right))
            output.writeframes(frames)
    print(f"Generated {duration}s stereo PCM: {target.name}")


if __name__ == "__main__":
    main()
