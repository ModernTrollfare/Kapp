"""Model-free regression coverage for portable Kapp user configuration."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke_app.app_config import (
    config_to_argparse_defaults,
    load_app_config,
    persist_vocal_removal_model,
)
from karaoke_app.control_server import SessionManager, build_video_args, parse_args


ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "packaging" / "default-config.json"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="kapp-config-smoke-") as directory:
        config_path = Path(directory) / "config.json"
        shutil.copyfile(TEMPLATE, config_path)
        config = load_app_config(config_path)
        defaults = config_to_argparse_defaults(config)
        if defaults["adaptive_inference"] is not True or defaults["adaptive_max_context_seconds"] != 20.0:
            raise RuntimeError("Adaptive defaults were not loaded from the user configuration.")
        if defaults["vocal_removal_model"] != "strong":
            raise RuntimeError("Strong vocal removal should be the default configuration.")

        with patch.object(sys, "argv", ["control_server", "--config", str(config_path)]):
            args = parse_args()
        if args.hop_seconds != 1.0 or args.default_audio_mode != "cleaned" or args.ytdlp_channel != "nightly":
            raise RuntimeError("Inference or playback configuration did not reach control arguments.")
        if args.vocal_removal_model != "strong" or args.model != "UVR-MDX-NET-Inst_HQ_3.onnx":
            raise RuntimeError("Strong vocal removal did not resolve to Inst HQ 3.")
        video_args = build_video_args({}, args)
        if video_args.adaptive_max_context_seconds != 20.0 or video_args.max_video_height != 1080:
            raise RuntimeError("User configuration did not propagate to the video session.")

        with patch.object(
            sys,
            "argv",
            ["control_server", "--config", str(config_path), "--no-adaptive-inference"],
        ):
            overridden = parse_args()
        if overridden.adaptive_inference is not False:
            raise RuntimeError("Explicit command-line/environment override did not beat config defaults.")

        manager = SessionManager(base_video_args=args)
        manager.set_preferences(
            {
                "audioMode": "original",
                "vlcFullscreen": False,
                "randomPlayback": True,
                "lyricsEnabled": False,
            }
        )
        persisted = load_app_config(config_path)["playback"]
        if persisted["audioMode"] != "original" or persisted["vlcFullscreen"] is not False:
            raise RuntimeError("Playback preferences were not persisted into the portable config.")
        if persisted["randomPlayback"] is not True or persisted["lyricsEnabled"] is not False:
            raise RuntimeError("Boolean playback preferences were not persisted into the portable config.")

        persist_vocal_removal_model(config_path, "standard")
        persisted_audio = load_app_config(config_path)["audio"]
        if persisted_audio["vocalRemovalModel"] != "standard":
            raise RuntimeError("Vocal removal model was not persisted into the portable config.")
        with patch.object(sys, "argv", ["control_server", "--config", str(config_path)]):
            standard_args = parse_args()
        if standard_args.model != "UVR_MDXNET_KARA_2.onnx":
            raise RuntimeError("Standard vocal removal did not resolve to KARA 2.")

        migrated = json.loads(config_path.read_text(encoding="utf-8"))
        migrated["audio"].pop("vocalRemovalModel")
        config_path.write_text(json.dumps(migrated), encoding="utf-8")
        if load_app_config(config_path)["audio"]["vocalRemovalModel"] != "strong":
            raise RuntimeError("Existing configurations should migrate to strong vocal removal.")

        invalid = json.loads(config_path.read_text(encoding="utf-8"))
        invalid["inference"]["misspelledSetting"] = True
        config_path.write_text(json.dumps(invalid), encoding="utf-8")
        try:
            load_app_config(config_path)
        except ValueError as exc:
            if "misspelledSetting" not in str(exc):
                raise
        else:
            raise RuntimeError("Unknown configuration setting was silently accepted.")

    print("Portable app configuration smoke passed.")


if __name__ == "__main__":
    main()
