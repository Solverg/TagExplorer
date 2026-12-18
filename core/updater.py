"""Update helpers for TagExplorer GitHub Releases."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

logger = logging.getLogger(__name__)

GITHUB_REPO = "Solverg/TagExplorer"
ASSET_NAME = "TagExplorer.exe"
NEW_ASSET_NAME = "TagExplorer_new.exe"
MIN_EXE_SIZE_BYTES = 1024 * 1024
USER_AGENT = f"{ASSET_NAME}/updater"

_VERSION_RE = re.compile(r"v?([0-9]{1,10})\.([0-9]{1,10})\.([0-9]{1,10})")


class UpdateError(RuntimeError):
    """Raised when an update check or update install step fails."""


@dataclass(frozen=True)
class Update:
    tag: str
    size: int
    sha256: str
    notes: str = ""

    @property
    def url(self) -> str:
        return f"https://github.com/{GITHUB_REPO}/releases/download/{self.tag}/{ASSET_NAME}"


def is_frozen() -> bool:
    """Return True when TagExplorer is running as a bundled executable."""
    return bool(getattr(sys, "frozen", False))


def parse_version(version: str) -> tuple[int, int, int] | None:
    """Parse a release tag like v1.2.3 or 1.2.3 for version comparison."""
    match = _VERSION_RE.fullmatch(version.strip()) if isinstance(version, str) else None
    if not match:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def _release_asset(data: dict[str, Any], name: str) -> dict[str, Any] | None:
    assets = data.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and asset.get("name") == name:
                return asset
    return None


def find_release_asset_url(
    release_data: dict[str, Any],
    asset_name: str = ASSET_NAME,
) -> str | None:
    """Return the browser download URL for the named release asset."""
    url = (_release_asset(release_data, asset_name) or {}).get("browser_download_url")
    return url if isinstance(url, str) and url else None


def select_update(data: dict[str, Any], current_version: str) -> Update | None:
    """Accept only a newer stable release with a verifiable compatibility bridge."""
    if data.get("draft") or data.get("prerelease"):
        return None
    current = parse_version(current_version)
    if current is None:
        raise UpdateError("Invalid application version.")
    tag = data.get("tag_name")
    latest = parse_version(tag)
    if latest is None:
        raise UpdateError("GitHub returned an invalid release tag.")
    if latest <= current:
        return None

    asset = _release_asset(data, ASSET_NAME)
    if not asset or asset.get("state") != "uploaded":
        raise UpdateError("The release is missing the TagExplorer update file.")
    size, digest = asset.get("size"), asset.get("digest")
    if not isinstance(size, int) or size < MIN_EXE_SIZE_BYTES:
        raise UpdateError("Invalid update file size.")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        raise UpdateError("The release has no valid SHA-256 checksum.")
    notes = data.get("body")
    update = Update(tag.strip(), size, digest[7:].lower(), notes.strip() if isinstance(notes, str) else "")
    if asset.get("browser_download_url") != update.url:
        raise UpdateError("Unexpected update download address.")
    return update


def fetch_latest_release() -> dict[str, Any]:
    """Fetch the latest GitHub release metadata."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not reach GitHub: {exc.reason}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise UpdateError(f"Could not reach GitHub: {exc}") from exc

    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise UpdateError("GitHub returned an invalid release response.") from exc

    if not isinstance(data, dict):
        raise UpdateError("GitHub returned an unexpected release response.")
    return data


def validate_downloaded_exe(file_path: str | Path) -> None:
    """Perform a small sanity check that the downloaded file is a Windows EXE."""
    path = Path(file_path)
    if not path.exists():
        raise UpdateError("The update file was not found after download.")

    file_size = path.stat().st_size
    if file_size < MIN_EXE_SIZE_BYTES:
        raise UpdateError(
            "The downloaded update is too small. The download may be incomplete or corrupted."
        )

    with path.open("rb") as file_obj:
        magic = file_obj.read(2)

    if magic != b"MZ":
        raise UpdateError(
            "The downloaded update is not a Windows executable. The release asset may be invalid."
        )


def run_downloaded_exe_healthcheck(file_path: str | Path) -> None:
    """Run the downloaded executable in updater healthcheck mode."""
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        [str(file_path), "--healthcheck"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        creationflags=create_no_window,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        message = f"Update healthcheck failed with code {result.returncode}."
        if stderr:
            message = f"{message} {stderr}"
        raise UpdateError(message)


def update_target_dir() -> Path:
    """Return the directory where downloaded update files should be staged."""
    return Path(tempfile.mkdtemp(prefix="TagExplorer-update-"))


def discard_update(path: Path) -> None:
    """Remove only our staged file and its directory if empty."""
    if path.name != NEW_ASSET_NAME or not path.parent.name.startswith("TagExplorer-update-"):
        return
    try:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    except OSError:
        logger.debug("Could not remove staged update", exc_info=True)


def verify_staged_update(path: Path, update: Update) -> None:
    """Recheck the staged file after waiting for the user's install confirmation."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != update.sha256:
        raise UpdateError("Update checksum mismatch. Download the update again.")


class PartialDownload:
    """Let cancellation release the partial file even during a blocked HTTP read."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._file: BinaryIO | None = None
        self.cancelled = threading.Event()

    def open(self, directory: Path) -> BinaryIO:
        with self._lock:
            if self.cancelled.is_set():
                raise UpdateError("Download cancelled.")
            self._file = tempfile.NamedTemporaryFile(
                prefix="TagExplorer-", suffix=".part", dir=directory, delete=False,
            )
            return self._file

    def write(self, chunk: bytes) -> None:
        # Hold the lock for local writes only. A network read must never
        # prevent cancel() from closing the file before the worker exits.
        with self._lock:
            if self.cancelled.is_set() or self._file is None:
                raise UpdateError("Download cancelled.")
            self._file.write(chunk)

    def cancel(self) -> None:
        with self._lock:
            self.cancelled.set()
            if self._file is None or self._file.closed:
                return
            path = Path(self._file.name)
            try:
                self._file.close()
                path.unlink(missing_ok=True)
                path.parent.rmdir()
            except OSError:
                # The download's finally block retries when the read returns.
                logger.debug("Could not immediately discard partial update", exc_info=True)


def download_update(
    update: Update,
    progress_callback: Callable[[int], None] | None = None,
    *,
    partial: PartialDownload | None = None,
) -> Path:
    """Download, validate, healthcheck, and stage a new TagExplorer executable."""
    request = urllib.request.Request(update.url, headers={"User-Agent": USER_AGENT})
    partial = partial or PartialDownload()
    target_dir: Path | None = None
    temp_download_path: Path | None = None

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            length = response.headers.get("content-length")
            if length is not None and length.strip() != str(update.size):
                raise UpdateError("Update size does not match the release.")
            downloaded_size = 0
            digest = hashlib.sha256()

            target_dir = update_target_dir()
            with partial.open(target_dir) as file_obj:
                temp_download_path = Path(file_obj.name)
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    downloaded_size += len(chunk)
                    if downloaded_size > update.size:
                        raise UpdateError("Update size does not match the release.")
                    digest.update(chunk)
                    partial.write(chunk)
                    if progress_callback is not None:
                        progress_callback(min(98, downloaded_size * 100 // update.size))

        if downloaded_size != update.size:
            raise UpdateError("Update size does not match the release.")
        if progress_callback is not None:
            progress_callback(99)
        if digest.hexdigest() != update.sha256:
            raise UpdateError("Update checksum mismatch. Download the update again.")
        validate_downloaded_exe(temp_download_path)
        run_downloaded_exe_healthcheck(temp_download_path)
        if progress_callback is not None:
            progress_callback(100)

        staged_path = target_dir / NEW_ASSET_NAME
        os.replace(temp_download_path, staged_path)
        temp_download_path = None
        return staged_path
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub returned HTTP {exc.code} while downloading the update.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not download the update: {exc.reason}") from exc
    except (http.client.HTTPException, OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(f"Could not prepare the update: {exc}") from exc
    finally:
        if temp_download_path is not None and temp_download_path.exists():
            try:
                temp_download_path.unlink()
            except OSError:
                logger.debug("Could not remove temporary update file", exc_info=True)
        try:
            if target_dir is not None:
                target_dir.rmdir()  # Only succeeds when staging left the directory empty.
        except OSError:
            pass


def apply_update_and_relaunch(argv: Sequence[str] | None = None) -> int:
    """Replace the old executable with the running staged executable and relaunch."""
    args = list(sys.argv if argv is None else argv)
    try:
        update_arg_index = args.index("--apply-update")
        old_exe = Path(args[update_arg_index + 1]).resolve()
    except (ValueError, IndexError):
        print("--apply-update requires the target executable path.", file=sys.stderr)
        return 1

    new_exe = Path(sys.executable).resolve()
    exe_dir = old_exe.parent
    last_error: OSError | None = None

    for _attempt in range(30):
        try:
            os.replace(new_exe, old_exe)
            break
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)
    else:
        print(f"Could not replace the old executable: {last_error}", file=sys.stderr)
        return 1

    subprocess.Popen(
        [str(old_exe)],
        cwd=str(exe_dir),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )
    os._exit(0)

