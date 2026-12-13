"""Managed native components that may be updated independently of Kapp."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib.request import Request, urlopen
import zipfile


YTDLP_CHANNEL_APIS = {
    "stable": "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
    "nightly": "https://api.github.com/repos/yt-dlp/yt-dlp-nightly-builds/releases/latest",
}
YTDLP_DEFAULT_CHANNEL = "nightly"
YTDLP_BINARY_NAME = "yt-dlp.exe" if os.name == "nt" else "yt-dlp_macos"
YTDLP_RELEASE_ASSET_NAME = YTDLP_BINARY_NAME if os.name == "nt" else "yt-dlp_macos.zip"
YTDLP_CHECKSUM_NAME = "SHA2-256SUMS"


class YtDlpComponentManager:
    """Keep a bundled yt-dlp fallback and one validated downloaded version."""

    def __init__(
        self,
        bundled_path: Path | None,
        user_data_dir: Path,
        *,
        updates_enabled: bool = True,
        default_channel: str = YTDLP_DEFAULT_CHANNEL,
    ) -> None:
        self.bundled_path = bundled_path.resolve() if bundled_path else None
        self.root = user_data_dir.resolve() / "components" / "yt-dlp"
        self.registry_path = self.root / "active.json"
        self.updates_enabled = updates_enabled
        self.channel = self._normalize_channel(default_channel)
        self.lock = threading.RLock()
        self.state = "idle"
        self.error: str | None = None
        self.checked_at: float | None = None
        self.available_version: str | None = None
        self.active_version: str | None = None
        self.active_channel: str | None = None
        self.fallback_path: Path | None = None
        self.fallback_version: str | None = None
        self.fallback_channel: str | None = None
        self.active_path = self._load_active_path()
        self.thread: threading.Thread | None = None

    def executable(self) -> str | None:
        with self.lock:
            path = self.active_path
            if self._is_usable_executable(path):
                return str(path)
            if self._is_usable_executable(self.bundled_path):
                return str(self.bundled_path)
            return None

    def start_startup_check(self) -> None:
        if not self.updates_enabled:
            return
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self.check_now, name="kapp-ytdlp-update", daemon=True)
            self.thread.start()

    def check_now(self) -> dict[str, Any]:
        with self.lock:
            if self.state in {"checking", "downloading"}:
                return self.snapshot()
            self.state = "checking"
            self.error = None
            channel = self.channel
        try:
            release = self._get_json(YTDLP_CHANNEL_APIS[channel])
            version = str(release.get("tag_name") or "").strip()
            assets = {str(item.get("name")): item for item in release.get("assets") or []}
            binary_asset = assets.get(YTDLP_RELEASE_ASSET_NAME)
            checksum_asset = assets.get(YTDLP_CHECKSUM_NAME)
            if not version or not binary_asset or not checksum_asset:
                raise RuntimeError("Official yt-dlp release assets were incomplete.")
            with self.lock:
                self.available_version = version
            if (
                version == self.active_version
                and channel == self.active_channel
                and self._is_usable_executable(self.active_path)
            ):
                self._finish("up_to_date")
                return self.snapshot()

            self._set_state("downloading")
            checksum_text = self._download_bytes(str(checksum_asset["browser_download_url"])).decode("utf-8")
            expected_hash = self._checksum_for(checksum_text, YTDLP_RELEASE_ASSET_NAME)
            payload = self._download_bytes(str(binary_asset["browser_download_url"]))
            actual_hash = hashlib.sha256(payload).hexdigest()
            if actual_hash.lower() != expected_hash.lower():
                raise RuntimeError("Downloaded yt-dlp checksum did not match the official release checksum.")
            self._install(version, payload, channel)
            self._finish("updated")
        except Exception as exc:  # noqa: BLE001 - component failures are diagnostic, not fatal startup errors.
            with self.lock:
                self.state = "error"
                self.error = f"{type(exc).__name__}: {exc}"
                self.checked_at = time.time()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "state": self.state,
                "error": self.error,
                "checkedAt": self.checked_at,
                "availableVersion": self.available_version,
                "activeVersion": self.active_version,
                "channel": self.channel,
                "channels": list(YTDLP_CHANNEL_APIS),
                "activeChannel": self.active_channel,
                "activePath": str(self.active_path) if self.active_path else None,
                "bundledPath": str(self.bundled_path) if self.bundled_path else None,
                "fallbackPath": str(self.fallback_path) if self.fallback_path else None,
                "fallbackVersion": self.fallback_version,
                "fallbackChannel": self.fallback_channel,
                "updatesEnabled": self.updates_enabled,
            }

    def set_channel(self, channel: str) -> dict[str, Any]:
        normalized = self._normalize_channel(channel)
        with self.lock:
            if self.state in {"checking", "downloading"}:
                raise RuntimeError("yt-dlp is currently updating. Try changing the channel again shortly.")
            if normalized == self.channel:
                return self.snapshot()
            self.channel = normalized
            self.state = "idle"
            self.error = None
            self.available_version = None
            registry = self._read_registry()
            registry["updateChannel"] = normalized
            self._write_registry(registry)
            return self.snapshot()

    def _load_active_path(self) -> Path | None:
        if self.registry_path.is_file():
            try:
                registry = self._read_registry()
                self.channel = self._normalize_channel(str(registry.get("updateChannel") or self.channel))
                candidate = Path(str(registry.get("activePath") or ""))
                if self._is_usable_executable(candidate) and candidate.resolve().is_relative_to(self.root):
                    self.active_version = str(registry.get("activeVersion") or "") or None
                    self.active_channel = self._optional_channel(registry.get("activeChannel"))
                    fallback = Path(str(registry.get("lastGoodPath") or ""))
                    if self._is_usable_executable(fallback):
                        self.fallback_path = fallback.resolve()
                        self.fallback_version = str(registry.get("lastGoodVersion") or "") or None
                        self.fallback_channel = self._optional_channel(registry.get("lastGoodChannel"))
                    return candidate.resolve()
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        return self.bundled_path if self._is_usable_executable(self.bundled_path) else None

    def rollback(self, failed_error: str) -> str | None:
        """Activate the last known-good executable after a resolver failure."""
        with self.lock:
            fallback = self.fallback_path
            fallback_version = self.fallback_version
            fallback_channel = self.fallback_channel
            if not self._is_usable_executable(fallback):
                fallback = self.bundled_path
                fallback_version = "bundled"
                fallback_channel = None
            if not self._is_usable_executable(fallback) or fallback == self.active_path:
                return None
            failed_path = self.active_path
            failed_version = self.active_version
            failed_channel = self.active_channel
            self.active_path = fallback.resolve()
            self.active_version = fallback_version
            self.active_channel = fallback_channel
            self.fallback_path = self.bundled_path if self.bundled_path != self.active_path else None
            self.fallback_version = "bundled" if self.fallback_path else None
            self.fallback_channel = None
            self.state = "rolled_back"
            self.error = failed_error
            registry = {
                "activePath": str(self.active_path),
                "activeVersion": self.active_version,
                "activeChannel": self.active_channel,
                "lastGoodPath": str(self.fallback_path) if self.fallback_path else None,
                "lastGoodVersion": self.fallback_version,
                "lastGoodChannel": self.fallback_channel,
                "failedPath": str(failed_path) if failed_path else None,
                "failedVersion": failed_version,
                "failedChannel": failed_channel,
                "updateChannel": self.channel,
            }
            self.root.mkdir(parents=True, exist_ok=True)
            self._write_registry(registry)
            return str(self.active_path)

    def _install(self, version: str, payload: bytes, channel: str) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        safe_version = "".join(char for char in version if char.isalnum() or char in ".-_")
        destination_dir = self.root / f"{channel}-{safe_version}"
        staging_dir = Path(tempfile.mkdtemp(dir=self.root, prefix=f".{safe_version}-"))
        try:
            if os.name == "nt":
                staged_executable = staging_dir / YTDLP_BINARY_NAME
                staged_executable.write_bytes(payload)
            else:
                self._extract_macos_onedir(payload, staging_dir)
                staged_executable = staging_dir / YTDLP_BINARY_NAME
                staged_executable.chmod(0o755)
            completed = subprocess.run(
                [str(staged_executable), "--version"],
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if completed.returncode != 0 or not completed.stdout.strip():
                raise RuntimeError("Downloaded yt-dlp failed its launch smoke test.")
            if destination_dir.exists():
                shutil.rmtree(destination_dir)
            os.replace(staging_dir, destination_dir)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

        destination = destination_dir / YTDLP_BINARY_NAME

        previous_path = self.active_path
        previous_version = self.active_version
        previous_channel = self.active_channel
        registry = {
            "activePath": str(destination.resolve()),
            "activeVersion": version,
            "activeChannel": channel,
            "lastGoodPath": str(previous_path) if previous_path else None,
            "lastGoodVersion": previous_version,
            "lastGoodChannel": previous_channel,
            "bundledPath": str(self.bundled_path) if self.bundled_path else None,
            "updateChannel": self.channel,
        }
        self._write_registry(registry)
        with self.lock:
            self.active_path = destination.resolve()
            self.active_version = version
            self.active_channel = channel
            self.fallback_path = previous_path
            self.fallback_version = previous_version or ("bundled" if previous_path == self.bundled_path else None)
            self.fallback_channel = previous_channel
        self._prune_downloads({destination_dir.resolve(), previous_path.parent.resolve() if previous_path else None})

    @staticmethod
    def _extract_macos_onedir(payload: bytes, destination: Path) -> None:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for member in archive.infolist():
                relative = Path(member.filename)
                if relative.is_absolute() or ".." in relative.parts:
                    raise RuntimeError("Downloaded yt-dlp archive contained an unsafe path.")
                file_type = (member.external_attr >> 16) & 0o170000
                if file_type == 0o120000:
                    raise RuntimeError("Downloaded yt-dlp archive contained an unsupported symbolic link.")
                target = destination / relative
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                mode = (member.external_attr >> 16) & 0o777
                target.chmod(mode or 0o644)
        executable = destination / YTDLP_BINARY_NAME
        if not executable.is_file() or not (destination / "_internal").is_dir():
            raise RuntimeError("Downloaded yt-dlp archive did not contain the expected onedir layout.")

    def _prune_downloads(self, keep: set[Path | None]) -> None:
        keep_paths = {path for path in keep if path is not None and path.is_relative_to(self.root)}
        for child in self.root.iterdir():
            if child.is_dir() and child.resolve() not in keep_paths:
                shutil.rmtree(child, ignore_errors=True)

    @staticmethod
    def _is_usable_executable(candidate: Path | None) -> bool:
        if candidate is None or not candidate.is_file():
            return False
        return os.name == "nt" or (candidate.parent / "_internal").is_dir()

    def _finish(self, state: str) -> None:
        with self.lock:
            self.state = state
            self.error = None
            self.checked_at = time.time()

    def _set_state(self, state: str) -> None:
        with self.lock:
            self.state = state

    @staticmethod
    def _normalize_channel(channel: str) -> str:
        normalized = str(channel).strip().lower()
        if normalized not in YTDLP_CHANNEL_APIS:
            raise ValueError(f"Unsupported yt-dlp update channel: {channel}")
        return normalized

    @classmethod
    def _optional_channel(cls, channel: Any) -> str | None:
        if not channel:
            return None
        try:
            return cls._normalize_channel(str(channel))
        except ValueError:
            return None

    def _read_registry(self) -> dict[str, Any]:
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, TypeError, json.JSONDecodeError):
            return {}

    def _write_registry(self, registry: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        registry_tmp = self.registry_path.with_suffix(".tmp")
        registry_tmp.write_text(json.dumps(registry, indent=2), encoding="utf-8")
        os.replace(registry_tmp, self.registry_path)

    @staticmethod
    def _checksum_for(checksum_text: str, filename: str) -> str:
        for line in checksum_text.splitlines():
            parts = line.strip().split(maxsplit=1)
            if len(parts) == 2 and parts[1].lstrip("*") == filename:
                return parts[0]
        raise RuntimeError(f"Official checksum list did not contain {filename}.")

    @staticmethod
    def _get_json(url: str) -> dict[str, Any]:
        payload = YtDlpComponentManager._download_bytes(url)
        data = json.loads(payload.decode("utf-8"))
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected yt-dlp release response.")
        return data

    @staticmethod
    def _download_bytes(url: str) -> bytes:
        request = Request(url, headers={"User-Agent": "Kapp/1.0.0", "Accept": "application/json"})
        with urlopen(request, timeout=20) as response:  # noqa: S310 - fixed HTTPS release service.
            return response.read()
