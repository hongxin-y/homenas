"""Read-only infrastructure update checks and gated Mihomo Core updater client.

The HomeNAS web process never writes to ``/usr/local/bin``, never executes
``apt`` upgrades, and never accepts arbitrary download URLs from the browser.
Upstream version checks are read-only HTTP GET requests to fixed official
endpoints.  Actual binary replacement is delegated to a separate restricted
root helper over a fixed Unix socket when explicitly enabled.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import PROJECT_ROOT
from .integrations import EXTERNAL_PROBES, fixed_command


UPDATE_MUTATIONS_ENABLED = os.getenv("HOMENAS_ENABLE_UPDATE_MUTATIONS", "0") == "1"
UPDATE_HELPER_SOCKET = os.getenv("HOMENAS_UPDATE_HELPER_SOCKET", "").strip()
MIHOMO_RELEASE_URL = "https://api.github.com/repos/MetaCubeX/mihomo/releases/latest"
TAILSCALE_STABLE_URL = "https://pkgs.tailscale.com/stable/?mode=json"
CHECK_CACHE_TTL_SECONDS = 300.0
_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+._a-zA-Z0-9]{0,32})?$")
_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")

_CACHE_LOCK = __import__("threading").Lock()
_CHECK_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_semver(text: Optional[str]) -> Optional[Tuple[int, int, int]]:
    if not text:
        return None
    match = _SEMVER_RE.search(str(text))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_newer_version(latest: Optional[str], current: Optional[str]) -> Optional[bool]:
    lat = _parse_semver(latest)
    cur = _parse_semver(current)
    if lat is None or cur is None:
        return None
    return lat > cur


def _http_json(url: str, timeout: float = 6.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    req = Request(
        url,
        headers={
            "User-Agent": "HomeNAS-UpdateCheck/1.0",
            "Accept": "application/vnd.github+json, application/json",
        },
        method="GET",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            return (parsed if isinstance(parsed, dict) else {}), None
    except (OSError, HTTPError, URLError, ValueError, UnicodeDecodeError) as exc:
        return None, str(exc)


def select_mihomo_amd64_asset(release: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Pick the canonical linux-amd64 .gz asset from a GitHub release."""
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    preferred_patterns = [
        re.compile(r"^mihomo-linux-amd64-v\d+\.\d+\.\d+\.gz$"),
        re.compile(r"^mihomo-linux-amd64-compatible-v\d+\.\d+\.\d+\.gz$"),
        re.compile(r"^mihomo-linux-amd64-v\d+.*\.gz$"),
    ]
    for pattern in preferred_patterns:
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            if pattern.match(name):
                return {
                    "name": name,
                    "url": asset.get("browser_download_url"),
                    "size": asset.get("size"),
                    "digest": asset.get("digest"),
                }
    return None


def _local_mihomo_version() -> Tuple[Optional[str], str]:
    probe = fixed_command(["/usr/local/bin/mihomo", "-v"], timeout=3)
    if not probe["ok"]:
        probe = fixed_command(["mihomo", "-v"], timeout=3)
    if probe["ok"]:
        match = _SEMVER_RE.search(probe["stdout"])
        if match:
            return f"v{match.group(1)}.{match.group(2)}.{match.group(3)}", "/usr/local/bin/mihomo"
    return None, "mihomo -v 不可用"


def _local_tailscale_version() -> Tuple[Optional[str], str]:
    probe = fixed_command(["tailscale", "version"], timeout=3)
    if probe["ok"]:
        first_line = (probe["stdout"] or "").splitlines()[0].strip() if probe["stdout"] else ""
        match = _SEMVER_RE.search(first_line)
        if match:
            return f"{match.group(1)}.{match.group(2)}.{match.group(3)}", "apt (tailscale)"
    return None, "tailscale version 不可用"


def _local_seafile_image() -> Dict[str, Any]:
    probe = fixed_command(["docker", "ps", "--filter", "name=seafile", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"], timeout=4)
    if not probe["ok"]:
        return {
            "id": "seafile",
            "name": "Seafile",
            "install_mode": "Docker",
            "current_version": None,
            "latest_version": None,
            "update_available": None,
            "status": "unavailable",
            "detail": "docker ps 不可用",
            "can_apply": False,
        }
    lines = [line.strip() for line in (probe["stdout"] or "").splitlines() if line.strip()]
    if not lines:
        return {
            "id": "seafile",
            "name": "Seafile",
            "install_mode": "Docker",
            "current_version": None,
            "latest_version": None,
            "update_available": None,
            "status": "unavailable",
            "detail": "未检测到 seafile 容器",
            "can_apply": False,
        }
    parts = lines[0].split("\t")
    image = parts[1] if len(parts) > 1 else "unknown"
    c_status = parts[2] if len(parts) > 2 else ""
    return {
        "id": "seafile",
        "name": "Seafile",
        "install_mode": "Docker",
        "current_version": image,
        "latest_version": None,
        "update_available": None,
        "status": "ok",
        "detail": f"{parts[0]} · {c_status}".strip(" ·"),
        "can_apply": False,
    }


def _local_homenas_version() -> Dict[str, Any]:
    probe = fixed_command(["git", "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"], timeout=3)
    commit = probe["stdout"].strip() if probe["ok"] and probe["stdout"].strip() else None
    return {
        "id": "homenas",
        "name": "HomeNAS",
        "install_mode": "Git / systemd",
        "current_version": commit,
        "latest_version": None,
        "update_available": None,
        "status": "ok" if commit else "unavailable",
        "detail": "私有运维控制台",
        "can_apply": False,
    }


def _helper_status() -> Dict[str, Any]:
    if not UPDATE_MUTATIONS_ENABLED:
        return {"available": False, "enabled": False, "reason": "未设置 HOMENAS_ENABLE_UPDATE_MUTATIONS=1"}
    if not UPDATE_HELPER_SOCKET:
        return {"available": False, "enabled": False, "reason": "未设置 HOMENAS_UPDATE_HELPER_SOCKET"}
    sock = Path(UPDATE_HELPER_SOCKET)
    if not sock.is_absolute() or not sock.exists():
        return {"available": False, "enabled": False, "reason": f"更新 helper socket 不可用: {UPDATE_HELPER_SOCKET}"}
    res = _call_update_helper({"action": "status"})
    if not res.get("ok"):
        return {"available": False, "enabled": False, "reason": res.get("detail") or "无法连接更新 helper"}
    return {
        "available": True,
        "enabled": True,
        "has_backup": bool(res.get("has_backup")),
        "backup_version": res.get("backup_version"),
        "current_version": res.get("current_version"),
        "reason": "受控更新 helper 已就绪",
    }


def check_updates(force: bool = False) -> Dict[str, Any]:
    """Check local versions and (when EXTERNAL_PROBES=1) upstream releases."""
    global _CHECK_CACHE
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        if not force and _CHECK_CACHE is not None and (now_mono - _CHECK_CACHE[0]) < CHECK_CACHE_TTL_SECONDS:
            cached = dict(_CHECK_CACHE[1])
            cached["cached"] = True
            cached["helper"] = _helper_status()
            return cached

    mihomo_cur, mihomo_src = _local_mihomo_version()
    tailscale_cur, tailscale_src = _local_tailscale_version()

    mihomo_latest: Optional[str] = None
    mihomo_published: Optional[str] = None
    mihomo_notes: Optional[str] = None
    mihomo_asset: Optional[Dict[str, Any]] = None
    mihomo_err: Optional[str] = None

    tailscale_latest: Optional[str] = None
    tailscale_err: Optional[str] = None

    if EXTERNAL_PROBES:
        rel, mihomo_err = _http_json(MIHOMO_RELEASE_URL, timeout=6.0)
        if rel:
            mihomo_latest = str(rel.get("tag_name") or "").strip() or None
            mihomo_published = str(rel.get("published_at") or "").strip() or None
            body = str(rel.get("body") or "").strip()
            mihomo_notes = body[:1200] if body else None
            mihomo_asset = select_mihomo_amd64_asset(rel)
        ts_rel, tailscale_err = _http_json(TAILSCALE_STABLE_URL, timeout=6.0)
        if ts_rel:
            tailscale_latest = str(ts_rel.get("TarballVersion") or ts_rel.get("Version") or "").strip() or None
    else:
        mihomo_err = "外部探测未启用（HOMENAS_ENABLE_EXTERNAL_PROBES=0）"
        tailscale_err = mihomo_err

    mihomo_has_update = is_newer_version(mihomo_latest, mihomo_cur)
    tailscale_has_update = is_newer_version(tailscale_latest, tailscale_cur)
    helper = _helper_status()

    items: List[Dict[str, Any]] = [
        {
            "id": "mihomo",
            "name": "Mihomo Core",
            "install_mode": "独立二进制",
            "current_version": mihomo_cur,
            "latest_version": mihomo_latest,
            "update_available": mihomo_has_update,
            "published_at": mihomo_published,
            "release_notes": mihomo_notes,
            "asset": mihomo_asset,
            "status": (
                "update-available" if mihomo_has_update is True
                else "up-to-date" if mihomo_has_update is False
                else "check-failed" if mihomo_err
                else "unknown"
            ),
            "detail": mihomo_err or mihomo_src,
            "can_apply": bool(helper.get("enabled")),
        },
        {
            "id": "tailscale",
            "name": "Tailscale",
            "install_mode": "APT 源",
            "current_version": tailscale_cur,
            "latest_version": tailscale_latest,
            "update_available": tailscale_has_update,
            "status": (
                "update-available" if tailscale_has_update is True
                else "up-to-date" if tailscale_has_update is False
                else "check-failed" if tailscale_err
                else "unknown"
            ),
            "detail": tailscale_err or tailscale_src,
            "can_apply": False,
        },
        _local_seafile_image(),
        _local_homenas_version(),
    ]

    payload: Dict[str, Any] = {
        "checked_at": _utc_now(),
        "cached": False,
        "external_probes": EXTERNAL_PROBES,
        "helper": helper,
        "items": items,
    }
    with _CACHE_LOCK:
        _CHECK_CACHE = (now_mono, payload)
    return payload


def _call_update_helper(request_payload: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
    sock_path = Path(UPDATE_HELPER_SOCKET)
    if not UPDATE_HELPER_SOCKET or not sock_path.is_absolute() or not sock_path.exists():
        return {"ok": False, "status": "helper-unavailable", "detail": "更新 helper socket 不可用"}
    if not hasattr(socket, "AF_UNIX"):
        return {"ok": False, "status": "unsupported", "detail": "当前平台不支持 Unix socket"}
    raw = json.dumps(request_payload, ensure_ascii=False).encode("utf-8") + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(str(sock_path))
            conn.sendall(raw)
            conn.shutdown(socket.SHUT_WR)
            chunks: List[bytes] = []
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        parsed = json.loads(b"".join(chunks).decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {"ok": False, "status": "invalid-response", "detail": "helper 返回无效响应"}
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return {"ok": False, "status": "helper-error", "detail": f"更新 helper 通信失败: {exc}"}


def apply_mihomo_update(target_version: Optional[str] = None) -> Dict[str, Any]:
    if not UPDATE_MUTATIONS_ENABLED or not UPDATE_HELPER_SOCKET:
        return {"ok": False, "status": "read-only", "detail": "更新执行未启用：需配置受限 helper 与 HOMENAS_ENABLE_UPDATE_MUTATIONS=1"}
    tag = str(target_version or "").strip()
    if tag and not _TAG_RE.match(tag):
        return {"ok": False, "status": "invalid-version", "detail": "版本号格式无效"}
    res = _call_update_helper({"action": "start_update_mihomo", "target_version": tag or None}, timeout=10.0)
    if res.get("ok"):
        with _CACHE_LOCK:
            global _CHECK_CACHE
            _CHECK_CACHE = None
    return res


def get_mihomo_update_progress() -> Dict[str, Any]:
    if not UPDATE_MUTATIONS_ENABLED or not UPDATE_HELPER_SOCKET:
        return {"ok": False, "status": "read-only", "detail": "更新执行未启用"}
    res = _call_update_helper({"action": "status"}, timeout=5.0)
    if res.get("ok") and res.get("job", {}).get("done") and res.get("job", {}).get("ok"):
        with _CACHE_LOCK:
            global _CHECK_CACHE
            _CHECK_CACHE = None
    return res


def rollback_mihomo_update() -> Dict[str, Any]:
    if not UPDATE_MUTATIONS_ENABLED or not UPDATE_HELPER_SOCKET:
        return {"ok": False, "status": "read-only", "detail": "更新回滚未启用：需配置受限 helper 与 HOMENAS_ENABLE_UPDATE_MUTATIONS=1"}
    res = _call_update_helper({"action": "rollback_mihomo"}, timeout=60.0)
    if res.get("ok"):
        with _CACHE_LOCK:
            global _CHECK_CACHE
            _CHECK_CACHE = None
    return res
