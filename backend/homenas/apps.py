"""Read-only self-hosted NAS app catalog and allowlisted APK/package downloads.

Reads release metadata and serves downloads only from fixed, audited local
directories under the NAS user's home.  No arbitrary path or URL is ever
accepted from the browser.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


HOME_DIR = Path(os.getenv("HOMENAS_APPS_HOME", str(Path.home())))
FIN_DIR = Path(os.getenv("HOMENAS_FIN_APP_DIR", str(HOME_DIR / ".local/share/android-fin-app")))
SEAFILE_UPDATES_DIR = Path(os.getenv("HOMENAS_SEAFILE_UPDATES_DIR", str(HOME_DIR / ".local/share/seafile-app-updates")))
AIPPT_DIR = Path(os.getenv("HOMENAS_AIPPT_DIR", str(HOME_DIR / "ai-ppt/app")))

SEAFILE_WEB_URL = os.getenv("HOMENAS_SEAFILE_WEB_URL", "https://laptop-2nb5pvcq.tail7710fc.ts.net/").strip()
AIPPT_WEB_URL = os.getenv("HOMENAS_AIPPT_WEB_URL", "https://laptop-2nb5pvcq.tail7710fc.ts.net:9443/").strip()

_SHA_CACHE: Dict[Tuple[str, float, int], str] = {}


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _file_sha256(path: Path) -> Optional[str]:
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime, st.st_size)
    if key in _SHA_CACHE:
        return _SHA_CACHE[key]
    h = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    digest = h.hexdigest()
    _SHA_CACHE[key] = digest
    return digest


def _tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_fin_apk() -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
    meta = _read_json(FIN_DIR / "release.json")
    apk_dir = FIN_DIR / "apk"
    apk_path: Optional[Path] = None
    if meta and meta.get("versionCode") is not None and meta.get("sha256"):
        candidate = apk_dir / f"android-fin-app-{meta['versionCode']}-{meta['sha256']}.apk"
        if candidate.is_file():
            apk_path = candidate
    if apk_path is None and apk_dir.is_dir():
        apks = sorted(apk_dir.glob("*.apk"), key=lambda p: p.stat().st_mtime, reverse=True)
        if apks:
            apk_path = apks[0]
    return meta, apk_path


def _resolve_seafile_apk() -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
    meta = _read_json(SEAFILE_UPDATES_DIR / "release.json")
    apk_path: Optional[Path] = None
    if meta and meta.get("versionCode") is not None:
        candidate = SEAFILE_UPDATES_DIR / f"seafile-{meta['versionCode']}.apk"
        if candidate.is_file():
            apk_path = candidate
    if apk_path is None and SEAFILE_UPDATES_DIR.is_dir():
        apks = sorted(
            [p for p in SEAFILE_UPDATES_DIR.glob("seafile-*.apk") if "-debug-" not in p.name],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if apks:
            apk_path = apks[0]
    return meta, apk_path


def _resolve_seafile_windows() -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
    meta = _read_json(SEAFILE_UPDATES_DIR / "windows.json")
    zip_path: Optional[Path] = None
    if meta and meta.get("versionCode") is not None:
        candidate = SEAFILE_UPDATES_DIR / f"seadrive-windows-{meta['versionCode']}.zip"
        if candidate.is_file():
            zip_path = candidate
    return meta, zip_path


def _resolve_aippt_apk() -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
    pkg = _read_json(AIPPT_DIR / "package.json")
    apk_path = AIPPT_DIR / "downloads" / "app-release.apk"
    return pkg, (apk_path if apk_path.is_file() else None)


def resolve_download(artifact_id: str) -> Optional[Tuple[Path, str, str]]:
    """Return ``(file_path, download_filename, content_type)`` for an allowlisted ID."""
    if artifact_id == "fin-android":
        meta, path = _resolve_fin_apk()
        if path and path.is_file():
            ver = (meta or {}).get("versionName") or (meta or {}).get("versionCode") or "latest"
            return path, f"local-ledger-{ver}.apk", "application/vnd.android.package-archive"
    elif artifact_id == "seafile-android":
        meta, path = _resolve_seafile_apk()
        if path and path.is_file():
            ver = (meta or {}).get("versionName") or (meta or {}).get("versionCode") or "latest"
            return path, f"seafile-android-{ver}.apk", "application/vnd.android.package-archive"
    elif artifact_id == "seafile-windows":
        meta, path = _resolve_seafile_windows()
        if path and path.is_file():
            ver = (meta or {}).get("versionName") or (meta or {}).get("versionCode") or "latest"
            return path, f"seadrive-windows-{ver}.zip", "application/zip"
    elif artifact_id == "aippt-android":
        pkg, path = _resolve_aippt_apk()
        if path and path.is_file():
            ver = (pkg or {}).get("version") or "latest"
            return path, f"aippt-{ver}.apk", "application/vnd.android.package-archive"
    return None


def list_apps() -> Dict[str, Any]:
    fin_meta, fin_apk = _resolve_fin_apk()
    fin_online = _tcp_open("100.117.33.27", 8768) or _tcp_open("127.0.0.1", 8768)
    fin_downloads: List[Dict[str, Any]] = []
    if fin_apk is not None:
        fin_downloads.append({
            "id": "fin-android",
            "label": "下载 Android APK",
            "platform": "Android",
            "url": "/api/apps/download/fin-android",
            "size_bytes": (fin_meta or {}).get("sizeBytes") or fin_apk.stat().st_size,
            "sha256": (fin_meta or {}).get("sha256"),
        })

    sf_meta, sf_apk = _resolve_seafile_apk()
    sf_win_meta, sf_win_zip = _resolve_seafile_windows()
    sf_online = _tcp_open("127.0.0.1", 80)
    sf_downloads: List[Dict[str, Any]] = []
    if sf_apk is not None:
        sf_downloads.append({
            "id": "seafile-android",
            "label": "下载 Android APK",
            "platform": "Android",
            "url": "/api/apps/download/seafile-android",
            "size_bytes": (sf_meta or {}).get("bytes") or sf_apk.stat().st_size,
            "sha256": (sf_meta or {}).get("sha256"),
        })
    if sf_win_zip is not None:
        sf_downloads.append({
            "id": "seafile-windows",
            "label": "下载 Windows 客户端",
            "platform": "Windows",
            "url": "/api/apps/download/seafile-windows",
            "size_bytes": (sf_win_meta or {}).get("size") or sf_win_zip.stat().st_size,
            "sha256": (sf_win_meta or {}).get("sha256"),
        })

    ppt_pkg, ppt_apk = _resolve_aippt_apk()
    ppt_online = _tcp_open("127.0.0.1", 3211)
    ppt_downloads: List[Dict[str, Any]] = []
    if ppt_apk is not None:
        ppt_downloads.append({
            "id": "aippt-android",
            "label": "下载 Android APK",
            "platform": "Android",
            "url": "/api/apps/download/aippt-android",
            "size_bytes": ppt_apk.stat().st_size,
            "sha256": _file_sha256(ppt_apk),
        })

    apps: List[Dict[str, Any]] = [
        {
            "id": "fin",
            "badge": "FIN",
            "icon_url": "/static/icons/fin.svg",
            "accent": "accent",
            "name": "本地账本",
            "category": "个人财务 · Android APP",
            "description": "本地离线记账与个人财务客户端安装包分发。",
            "version": f"v{fin_meta['versionName']} (build {fin_meta['versionCode']})" if fin_meta and fin_meta.get("versionName") else None,
            "package_id": (fin_meta or {}).get("applicationId"),
            "min_sdk": (fin_meta or {}).get("minSdk"),
            "notes": None,
            "online": fin_online,
            "status": "online" if fin_online else ("available" if fin_downloads else "unavailable"),
            "web_url": None,
            "downloads": fin_downloads,
        },
        {
            "id": "seafile",
            "badge": "PAN",
            "icon_url": "/static/icons/seafile.webp",
            "accent": "blue",
            "name": "私有云盘 (Seafile)",
            "category": "文件同步 · Web + Android + Windows",
            "description": "私有网盘与自动云备份，支持手机端与桌面端客户端。",
            "version": f"v{sf_meta['versionName']} (build {sf_meta['versionCode']})" if sf_meta and sf_meta.get("versionName") else None,
            "package_id": (sf_meta or {}).get("packageName"),
            "min_sdk": None,
            "notes": (sf_meta or {}).get("notes"),
            "online": sf_online,
            "status": "online" if sf_online else ("available" if sf_downloads else "unavailable"),
            "web_url": SEAFILE_WEB_URL or None,
            "downloads": sf_downloads,
        },
        {
            "id": "aippt",
            "badge": "PPT",
            "icon_url": "/static/icons/aippt.png",
            "accent": "warn",
            "name": "AIPPT",
            "category": "AI 演示文稿 · Web + Android",
            "description": "NAS 自托管 AI 幻灯片生成服务与配套安卓应用。",
            "version": f"v{ppt_pkg['version']}" if ppt_pkg and ppt_pkg.get("version") else None,
            "package_id": (ppt_pkg or {}).get("name"),
            "min_sdk": None,
            "notes": None,
            "online": ppt_online,
            "status": "online" if ppt_online else ("available" if ppt_downloads else "unavailable"),
            "web_url": AIPPT_WEB_URL or None,
            "downloads": ppt_downloads,
        },
    ]
    return {"apps": apps}
