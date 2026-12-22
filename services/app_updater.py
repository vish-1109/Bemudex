"""Application self-updater service for Bemudex (AppImage & .deb).

Inspired by BitChord's GitHub Releases updater:
- Silent, non-blocking check against GitHub Releases latest API.
- Resumable `.part` downloads with HTTP Range and transient retry backoff.
- File size + SHA-256 verification (using GitHub's asset digest field).
- Atomic in-place swap for AppImage; PolicyKit (`pkexec dpkg -i`) handoff for .deb.
- Graceful fallback to opening the GitHub Releases page for source installs.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

import certifi

from core.constants import (
    APP_LATEST_RELEASE_URL,
    APP_RELEASES_PAGE_URL,
    APP_UPDATE_CACHE_DIR,
)
from core.logger import logger
from core.version import VERSION

PARTIAL_SUFFIX = ".part"
MAX_RETRIES = 4
RETRY_BASE_DELAY_S = 1.0
CHUNK_SIZE = 65536


def _create_ssl_context():
    return ssl.create_default_context(cafile=certifi.where())


def parse_semver(ver_str: str) -> tuple[int, ...]:
    """Parses a version string like 'v3.1.0' or '3.0.1' into an integer tuple."""
    cleaned = str(ver_str or "").strip().lstrip("vV")
    cleaned = re.split(r"[-+]", cleaned, maxsplit=1)[0]
    parts = []
    for piece in cleaned.split("."):
        m = re.match(r"^\d+", piece)
        if not m:
            break
        parts.append(int(m.group(0)))
    return tuple(parts) if parts else (0,)


def is_newer_version(candidate: str, current: str) -> bool:
    """Returns True if candidate semver is strictly newer than current."""
    cand = parse_semver(candidate)
    curr = parse_semver(current)
    max_len = max(len(cand), len(curr))
    cand += (0,) * (max_len - len(cand))
    curr += (0,) * (max_len - len(curr))
    return cand > curr


def _normalized_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return machine


def detect_install_mode() -> str:
    """Detects how Bemudex is currently installed: 'appimage', 'deb', or 'source'."""
    appimage_path = os.environ.get("APPIMAGE", "")
    if appimage_path and os.path.isfile(appimage_path):
        return "appimage"

    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        if exe_path == "/usr/bin/Bemudex":
            return "deb"

    return "source"


def format_bytes(num_bytes: int) -> str:
    """Formats a byte count into a short human-readable string."""
    if num_bytes <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024 or unit == "GB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{int(num_bytes)} B"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} GB"


def _is_transient_http(code: int) -> bool:
    return code in (408, 425, 429) or code >= 500


def _compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_download(
    file_path: str,
    expected_size: Optional[int] = None,
    expected_sha256: Optional[str] = None,
) -> Optional[str]:
    """Verifies downloaded file size and SHA-256 digest.

    Returns None on success, or a human-readable error message on failure.
    """
    if not os.path.isfile(file_path):
        return "Downloaded file is missing."

    actual_size = os.path.getsize(file_path)
    if actual_size <= 0:
        return "Downloaded file is empty."

    if expected_size and expected_size > 0 and actual_size != expected_size:
        return f"File size mismatch (expected {format_bytes(expected_size)}, got {format_bytes(actual_size)})."

    if expected_sha256:
        actual_hash = _compute_sha256(file_path)
        if actual_hash.lower() != expected_sha256.lower():
            return "Checksum verification failed (SHA-256 mismatch)."

    return None


def select_release_asset(release: dict, install_mode: str) -> Optional[dict]:
    """Selects the matching GitHub Release asset for the current install mode."""
    if install_mode not in ("appimage", "deb"):
        return None

    assets = release.get("assets") or []
    arch = _normalized_arch()
    appimage_tokens = ("x86_64", "amd64") if arch == "x86_64" else ("arm64", "aarch64")
    deb_tokens = ("amd64", "x86_64") if arch == "x86_64" else ("arm64", "aarch64")

    candidates = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        state = asset.get("state", "uploaded")
        if state and state != "uploaded":
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name or not url:
            continue

        lower_name = name.lower()
        if install_mode == "appimage" and lower_name.endswith(".appimage"):
            score = 2 if any(tok in lower_name for tok in appimage_tokens) else 1
            candidates.append((score, asset))
        elif install_mode == "deb" and lower_name.endswith(".deb"):
            score = 2 if any(tok in lower_name for tok in deb_tokens) else 1
            candidates.append((score, asset))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    chosen = candidates[0][1]

    raw_digest = str(chosen.get("digest") or "")
    sha256 = None
    if raw_digest.lower().startswith("sha256:"):
        hex_part = raw_digest.split(":", 1)[1].strip()
        if len(hex_part) == 64 and re.fullmatch(r"[0-9a-fA-F]{64}", hex_part):
            sha256 = hex_part.lower()

    size_val = chosen.get("size")
    size = int(size_val) if isinstance(size_val, int) and size_val > 0 else None

    return {
        "name": str(chosen.get("name")),
        "url": str(chosen.get("browser_download_url")),
        "size": size,
        "sha256": sha256,
    }


def _clean_env_for_relaunch() -> dict:
    """Builds a clean environment so a newly launched AppImage doesn't inherit old mount vars."""
    env = os.environ.copy()
    for var in ("APPDIR", "APPIMAGE", "ARGV0", "OWD"):
        env.pop(var, None)
    for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        orig = var + "_ORIG"
        if orig in env:
            env[var] = env.pop(orig)
        else:
            env.pop(var, None)
    return env


class AppUpdater:
    """Checks GitHub Releases, downloads with resume + checksum verification, and installs updates."""

    def __init__(
        self,
        api_url: str = APP_LATEST_RELEASE_URL,
        cache_dir: str = APP_UPDATE_CACHE_DIR,
        install_mode: Optional[str] = None,
        appimage_path: Optional[str] = None,
        current_version: str = VERSION,
        releases_page_url: str = APP_RELEASES_PAGE_URL,
        allow_insecure_http: bool = False,
    ):
        self.api_url = api_url
        self.cache_dir = cache_dir
        self.install_mode = install_mode or detect_install_mode()
        self.appimage_path = appimage_path if appimage_path is not None else os.environ.get("APPIMAGE", "")
        self.current_version = current_version
        self.releases_page_url = releases_page_url
        self.allow_insecure_http = allow_insecure_http

    def _open_url(self, req: urllib.request.Request, timeout: float = 15):
        if req.full_url.startswith("https://"):
            return urllib.request.urlopen(req, timeout=timeout, context=_create_ssl_context())
        if self.allow_insecure_http and req.full_url.startswith("http://"):
            return urllib.request.urlopen(req, timeout=timeout)
        raise ValueError(f"Refusing non-HTTPS update URL: {req.full_url}")

    def check_for_update(self, timeout: float = 6) -> dict:
        """Queries GitHub Releases latest endpoint and returns update status dict."""
        try:
            req = urllib.request.Request(
                self.api_url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"Bemudex/{self.current_version}",
                },
            )
            with self._open_url(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            release = json.loads(body)
        except Exception as e:
            logger.debug(f"App update check failed (likely offline): {e}")
            return {
                "status": "error",
                "message": f"Could not check for updates: {e}",
                "install_mode": self.install_mode,
                "current_version": self.current_version,
            }

        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            return {
                "status": "success",
                "update_available": False,
                "current_version": self.current_version,
                "latest_version": self.current_version,
                "install_mode": self.install_mode,
            }

        tag = str(release.get("tag_name") or "").strip()
        if not tag:
            return {
                "status": "error",
                "message": "Release metadata did not include a version tag.",
                "install_mode": self.install_mode,
                "current_version": self.current_version,
            }

        update_available = is_newer_version(tag, self.current_version)
        asset = select_release_asset(release, self.install_mode) if update_available else None

        return {
            "status": "success",
            "update_available": update_available,
            "current_version": self.current_version,
            "latest_version": tag,
            "release_url": str(release.get("html_url") or self.releases_page_url),
            "notes": str(release.get("body") or "").strip(),
            "install_mode": self.install_mode,
            "asset_name": asset["name"] if asset else None,
            "asset_url": asset["url"] if asset else None,
            "asset_size": asset["size"] if asset else None,
            "asset_sha256": asset["sha256"] if asset else None,
        }

    def _cleanup_stale_files(self, keep_partial_name: str):
        try:
            for entry in os.listdir(self.cache_dir):
                if entry == keep_partial_name:
                    continue
                full = os.path.join(self.cache_dir, entry)
                if os.path.isfile(full):
                    try:
                        os.remove(full)
                    except OSError:
                        pass
        except OSError:
            pass

    def download_update(
        self,
        info: dict,
        progress_cb: Optional[Callable[[int, int, float], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> dict:
        """Downloads update asset to cache with HTTP Range resume, retries, and SHA-256 verification."""
        url = info.get("asset_url")
        asset_name = info.get("asset_name")
        version = str(info.get("latest_version") or "update").strip()
        expected_size = info.get("asset_size")
        expected_sha256 = info.get("asset_sha256")

        if not url or not asset_name:
            return {"status": "error", "message": "No downloadable package found for this release."}

        try:
            os.makedirs(self.cache_dir, exist_ok=True)
        except OSError as e:
            return {"status": "error", "message": f"Cannot create update cache directory: {e}"}

        safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", version)
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", asset_name)
        target_path = os.path.join(self.cache_dir, f"{safe_ver}-{safe_name}")
        partial_path = target_path + PARTIAL_SUFFIX
        self._cleanup_stale_files(os.path.basename(partial_path))

        attempt = 0
        while True:
            if is_cancelled and is_cancelled():
                return {"status": "cancelled", "message": "Download cancelled."}
            try:
                completed = self._transfer_once(
                    url=url,
                    partial_path=partial_path,
                    expected_size=expected_size,
                    progress_cb=progress_cb,
                    is_cancelled=is_cancelled,
                )
                if not completed:
                    return {"status": "cancelled", "message": "Download cancelled."}

                err = verify_download(
                    partial_path,
                    expected_size=expected_size,
                    expected_sha256=expected_sha256,
                )
                if err:
                    try:
                        os.remove(partial_path)
                    except OSError:
                        pass
                    return {"status": "error", "message": err}

                os.replace(partial_path, target_path)
                if progress_cb:
                    final_size = os.path.getsize(target_path)
                    progress_cb(final_size, final_size, 1.0)
                return {
                    "status": "success",
                    "file_path": target_path,
                    "version": version,
                    "install_mode": self.install_mode,
                }
            except urllib.error.HTTPError as e:
                if is_cancelled and is_cancelled():
                    return {"status": "cancelled", "message": "Download cancelled."}
                if _is_transient_http(e.code) and attempt < MAX_RETRIES:
                    attempt += 1
                    time.sleep(RETRY_BASE_DELAY_S * (2 ** (attempt - 1)))
                    continue
                return {"status": "error", "message": f"Download failed (HTTP {e.code})."}
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if is_cancelled and is_cancelled():
                    return {"status": "cancelled", "message": "Download cancelled."}
                if attempt < MAX_RETRIES:
                    attempt += 1
                    time.sleep(RETRY_BASE_DELAY_S * (2 ** (attempt - 1)))
                    continue
                return {"status": "error", "message": f"Download failed: {e}"}
            except Exception as e:
                return {"status": "error", "message": f"Download failed: {e}"}

    def _transfer_once(
        self,
        url: str,
        partial_path: str,
        expected_size: Optional[int],
        progress_cb: Optional[Callable[[int, int, float], None]],
        is_cancelled: Optional[Callable[[], bool]],
    ) -> bool:
        """Performs one HTTP transfer pass, resuming from existing .part bytes if supported."""
        have = os.path.getsize(partial_path) if os.path.isfile(partial_path) else 0
        headers = {
            "Accept-Encoding": "identity",
            "User-Agent": f"Bemudex/{self.current_version}",
        }
        if have > 0:
            headers["Range"] = f"bytes={have}-"

        req = urllib.request.Request(url, headers=headers)
        try:
            resp = self._open_url(req, timeout=20)
        except urllib.error.HTTPError as e:
            if e.code == 416 and have > 0:
                content_range = e.headers.get("Content-Range", "")
                if "/" in content_range:
                    total_str = content_range.rsplit("/", 1)[-1].strip()
                    if total_str.isdigit() and int(total_str) == have:
                        return True
                try:
                    os.remove(partial_path)
                except OSError:
                    pass
                raise OSError("Partial download did not match server file; restarting.") from e
            raise

        with resp:
            status = getattr(resp, "status", 200)
            resumed = False
            if status == 206 and have > 0:
                cr = resp.headers.get("Content-Range", "")
                if cr.startswith("bytes "):
                    start_str = cr[6:].split("-", 1)[0].strip()
                    if start_str.isdigit() and int(start_str) == have:
                        resumed = True
                    else:
                        try:
                            os.remove(partial_path)
                        except OSError:
                            pass
                        raise OSError("Server resumed from unexpected byte offset.")

            offset = have if resumed else 0
            cl_header = resp.headers.get("Content-Length", "")
            remaining = int(cl_header) if cl_header.isdigit() and int(cl_header) > 0 else 0
            total = (offset + remaining) if remaining > 0 else (expected_size or 0)

            mode = "ab" if resumed else "wb"
            downloaded = offset
            last_emit = 0.0
            with open(partial_path, mode) as out:
                while True:
                    if is_cancelled and is_cancelled():
                        return False
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if progress_cb and (now - last_emit >= 0.05 or (total > 0 and downloaded >= total)):
                        last_emit = now
                        frac = min(1.0, downloaded / total) if total > 0 else 0.0
                        progress_cb(downloaded, total, frac)

        return True

    def install_appimage(self, downloaded_path: str) -> dict:
        """Atomically replaces the running AppImage with the verified downloaded file."""
        target = self.appimage_path
        if not target:
            return {"status": "error", "message": "Cannot determine running AppImage path."}
        if not os.path.isfile(downloaded_path):
            return {"status": "error", "message": "Downloaded AppImage file is missing."}

        target_dir = os.path.dirname(os.path.abspath(target))
        if not os.path.isdir(target_dir):
            return {"status": "error", "message": f"AppImage directory does not exist: {target_dir}"}

        tmp_path = None
        try:
            # Stage on the same filesystem as target so os.replace is strictly atomic.
            fd, tmp_path = tempfile.mkstemp(prefix=".bemudex_update_", dir=target_dir)
            os.close(fd)
            shutil.copyfile(downloaded_path, tmp_path)

            if os.path.exists(target):
                existing_mode = stat.S_IMODE(os.stat(target).st_mode)
                new_mode = existing_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
            else:
                new_mode = 0o755
            os.chmod(tmp_path, new_mode)

            os.replace(tmp_path, target)
            tmp_path = None

            try:
                os.remove(downloaded_path)
            except OSError:
                pass

            return {"status": "success", "target_path": target, "install_mode": "appimage"}
        except PermissionError:
            return {
                "status": "error",
                "message": f"No write permission to update {target}. Move the AppImage to a user-writable folder or download the release manually.",
            }
        except Exception as e:
            return {"status": "error", "message": f"Failed to replace AppImage: {e}"}
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def install_deb(self, downloaded_path: str) -> dict:
        """Installs the verified .deb package using PolicyKit (`pkexec dpkg -i`)."""
        if not os.path.isfile(downloaded_path):
            return {"status": "error", "message": "Downloaded .deb file is missing."}

        pkexec = shutil.which("pkexec")
        dpkg = shutil.which("dpkg")
        if not pkexec or not dpkg:
            return {
                "status": "error",
                "message": "Automatic .deb installation requires pkexec and dpkg. Please install the package manually from the releases page.",
            }

        try:
            proc = subprocess.run(
                [pkexec, dpkg, "-i", downloaded_path],
                capture_output=True,
                text=True,
                timeout=300,
            )
            if proc.returncode == 0:
                try:
                    os.remove(downloaded_path)
                except OSError:
                    pass
                return {"status": "success", "install_mode": "deb"}
            if proc.returncode in (126, 127):
                return {"status": "cancelled", "message": "Authentication was cancelled."}
            detail = (proc.stderr or proc.stdout or "").strip()
            return {"status": "error", "message": detail or f"dpkg exited with code {proc.returncode}."}
        except subprocess.TimeoutExpired:
            return {"status": "error", "message": "Package installation timed out."}
        except Exception as e:
            return {"status": "error", "message": f"Failed to launch package installer: {e}"}

    def install_update(self, downloaded_path: str) -> dict:
        if self.install_mode == "appimage":
            return self.install_appimage(downloaded_path)
        if self.install_mode == "deb":
            return self.install_deb(downloaded_path)
        return {"status": "error", "message": "Automatic installation is only supported for AppImage and .deb installs."}

    def relaunch_command(self) -> Optional[list[str]]:
        if self.install_mode == "appimage" and self.appimage_path:
            return [self.appimage_path]
        if self.install_mode == "deb":
            return ["/usr/bin/bemudex"] if os.path.exists("/usr/bin/bemudex") else ["/usr/bin/Bemudex"]
        return None

    def relaunch(self) -> bool:
        """Spawns the updated Bemudex binary detached with a clean environment."""
        cmd = self.relaunch_command()
        if not cmd:
            return False
        try:
            subprocess.Popen(
                cmd,
                env=_clean_env_for_relaunch(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except Exception as e:
            logger.error(f"Failed to relaunch updated application: {e}")
            return False
