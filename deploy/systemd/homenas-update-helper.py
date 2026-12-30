#!/usr/bin/env python3
"""Minimal root helper for controlled Mihomo Core binary updates.

The HomeNAS web process never supplies a URL, file path, or shell command.
This helper only:
1. Reads the official MetaCubeX/mihomo GitHub Release JSON.
2. Downloads the canonical linux-amd64 .gz asset from github.com.
3. Verifies the SHA256 digest (fail-closed if digest is missing or mismatched).
4. Decompresses, checks ELF magic, and validates existing config via ``-t``.
5. Backs up the existing binary, atomically swaps ``/usr/local/bin/mihomo``,
   and restarts ``mihomo.service``.
6. Polls the local Controller ``/version`` endpoint and automatically rolls back
   to the backup if the new binary fails health verification.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import socket
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen


SOCKET_PATH = Path(os.getenv("HOMENAS_UPDATE_HELPER_SOCKET", "/run/homenas-update/update.sock"))
TARGET_BIN = Path(os.getenv("HOMENAS_MIHOMO_BIN_PATH", "/usr/local/bin/mihomo"))
CONFIG_DIR = Path(os.getenv("HOMENAS_MIHOMO_CONFIG_DIR", "/etc/mihomo"))
CONFIG_PATH = Path(os.getenv("HOMENAS_MIHOMO_CONFIG_PATH", "/etc/mihomo/config.yaml"))
BACKUP_DIR = Path(os.getenv("HOMENAS_UPDATE_BACKUP_DIR", "/var/lib/homenas/mihomo-bin-backups"))
CONTROLLER = os.getenv("HOMENAS_MIHOMO_CONTROLLER", "http://127.0.0.1:9090").rstrip("/")
SECRET_FILE = os.getenv("HOMENAS_MIHOMO_SECRET_FILE", "").strip()
SERVICE_NAME = os.getenv("HOMENAS_MIHOMO_SERVICE", "mihomo.service")
API_USER = os.getenv("HOMENAS_API_USER", "hongxin")
UPDATE_PROXY = os.getenv("HOMENAS_UPDATE_PROXY", "http://127.0.0.1:7897").strip()

ALLOWED_API_PREFIX = "https://api.github.com/repos/MetaCubeX/mihomo/releases"
ALLOWED_WEB_RELEASE_URL = "https://github.com/MetaCubeX/mihomo/releases/latest"
ALLOWED_WEB_ASSETS_PREFIX = "https://github.com/MetaCubeX/mihomo/releases/expanded_assets/"
ALLOWED_DOWNLOAD_PREFIX = "https://github.com/MetaCubeX/mihomo/releases/download/"
TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:[-+._a-zA-Z0-9]{0,32})?$")
SEMVER_RE = re.compile(r"v?(\d+\.\d+\.\d+)")
ASSET_PATTERNS = [
    re.compile(r"^mihomo-linux-amd64-v\d+\.\d+\.\d+\.gz$"),
    re.compile(r"^mihomo-linux-amd64-compatible-v\d+\.\d+\.\d+\.gz$"),
    re.compile(r"^mihomo-linux-amd64-v\d+.*\.gz$"),
]
MAX_DOWNLOAD_BYTES = 120 * 1024 * 1024
_UPDATE_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_JOB: Dict[str, Any] = {
    "running": False,
    "done": False,
    "ok": None,
    "stage": "idle",
    "step": 0,
    "total_steps": 6,
    "message": "",
    "downloaded_bytes": 0,
    "total_bytes": None,
    "percent": None,
    "speed_bps": None,
    "target_version": None,
    "detail": None,
    "updated_at": None,
}


def _set_job(**fields: Any) -> Dict[str, Any]:
    with _JOB_LOCK:
        _JOB.update(fields)
        _JOB["updated_at"] = datetime.now(timezone.utc).isoformat()
        return dict(_JOB)


def _get_job() -> Dict[str, Any]:
    with _JOB_LOCK:
        return dict(_JOB)


def _secret() -> str:
    if SECRET_FILE:
        try:
            return Path(SECRET_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return os.getenv("HOMENAS_MIHOMO_SECRET", "")


def _current_binary_version() -> Optional[str]:
    if not TARGET_BIN.is_file():
        return None
    try:
        res = subprocess.run([str(TARGET_BIN), "-v"], capture_output=True, text=True, timeout=5, check=False)
        if res.returncode == 0:
            m = SEMVER_RE.search(res.stdout or "")
            if m:
                return f"v{m.group(1)}"
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _backup_meta_path() -> Path:
    return BACKUP_DIR / "mihomo.bak.json"


def _backup_bin_path() -> Path:
    return BACKUP_DIR / "mihomo.bak"


def _status() -> Dict[str, Any]:
    bak = _backup_bin_path()
    meta: Dict[str, Any] = {}
    if _backup_meta_path().is_file():
        try:
            meta = json.loads(_backup_meta_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    return {
        "ok": True,
        "current_version": _current_binary_version(),
        "has_backup": bak.is_file(),
        "backup_version": meta.get("version"),
        "backup_at": meta.get("backed_up_at"),
        "job": _get_job(),
    }


def _proxy_opener():
    if UPDATE_PROXY:
        try:
            from urllib.parse import urlsplit
            parsed = urlsplit(UPDATE_PROXY)
            with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 7897), timeout=0.2):
                return build_opener(ProxyHandler({"http": UPDATE_PROXY, "https": UPDATE_PROXY}))
        except OSError:
            pass
    return build_opener()


def _http_json(url: str, timeout: float = 15.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not url.startswith(ALLOWED_API_PREFIX):
        return None, "不允许的 API 地址"
    req = Request(url, headers={"User-Agent": "HomeNAS-UpdateHelper/1.0", "Accept": "application/vnd.github+json"})
    try:
        with _proxy_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return (data if isinstance(data, dict) else {}), None
    except (OSError, HTTPError, URLError, ValueError, UnicodeDecodeError) as exc:
        return None, str(exc)


def _fetch_web_release(target_version: Optional[str], timeout: float = 15.0) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fallback to github.com web release pages when api.github.com is rate-limited."""
    tag = str(target_version or "").strip()
    opener = _proxy_opener()
    if not tag:
        req = Request(ALLOWED_WEB_RELEASE_URL, headers={"User-Agent": "HomeNAS-UpdateHelper/1.0", "Accept": "text/html"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl()
        except (OSError, HTTPError, URLError) as exc:
            return None, str(exc)
        m = re.search(r"/releases/tag/([^/?#]+)", final_url or "")
        if not m:
            return None, f"无法从跳转地址解析版本: {final_url}"
        tag = m.group(1).strip()
    if not TAG_RE.match(tag):
        return None, "目标版本号格式无效"

    assets_url = f"{ALLOWED_WEB_ASSETS_PREFIX}{tag}"
    req = Request(assets_url, headers={"User-Agent": "HomeNAS-UpdateHelper/1.0", "Accept": "text/html"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except (OSError, HTTPError, URLError, UnicodeDecodeError) as exc:
        return None, str(exc)

    prefix = f"/MetaCubeX/mihomo/releases/download/{tag}/"
    link_re = re.compile(re.escape(prefix) + r'([^"\s<>]+\.gz)')
    sha_re = re.compile(r"sha256:([0-9a-f]{64})")
    assets = []
    seen = set()
    matches = list(link_re.finditer(html))
    for idx, match in enumerate(matches):
        name = match.group(1)
        if name in seen:
            continue
        seen.add(name)
        end_bound = matches[idx + 1].start() if idx + 1 < len(matches) else min(len(html), match.end() + 2500)
        chunk = html[match.end():end_bound]
        sha_m = sha_re.search(chunk)
        assets.append({
            "name": name,
            "browser_download_url": f"{ALLOWED_DOWNLOAD_PREFIX}{tag}/{name}",
            "size": None,
            "digest": f"sha256:{sha_m.group(1)}" if sha_m else None,
        })
    return {"tag_name": tag, "assets": assets}, None


def _pick_asset(release: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    for pattern in ASSET_PATTERNS:
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if pattern.match(name) and url.startswith(ALLOWED_DOWNLOAD_PREFIX):
                return asset
    return None


def _extract_sha256(asset: Dict[str, Any]) -> Optional[str]:
    digest = str(asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:") and len(digest) == 71:
        return digest.split(":", 1)[1]
    return None


def _atomic_install(src_path: Path, dst_path: Path, mode: int = 0o755) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_path.name}.homenas-", dir=str(dst_path.parent))
    try:
        os.close(fd)
        shutil.copyfile(src_path, tmp_name)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, dst_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _restart_and_verify(timeout_s: float = 12.0) -> Tuple[bool, str]:
    proc = subprocess.run(["/usr/bin/systemctl", "restart", SERVICE_NAME], capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "systemctl restart 失败").strip()
    deadline = time.monotonic() + timeout_s
    secret = _secret()
    while time.monotonic() < deadline:
        req = Request(CONTROLLER + "/version", method="GET")
        if secret:
            req.add_header("Authorization", "Bearer " + secret)
        try:
            with urlopen(req, timeout=2) as resp:
                if resp.status == 200:
                    return True, ""
        except (OSError, HTTPError, URLError):
            time.sleep(0.5)
    return False, "Mihomo Controller 健康检查超时"


def update_mihomo(target_version: Optional[str]) -> Dict[str, Any]:
    with _UPDATE_LOCK:
        _set_job(
            running=True, done=False, ok=None, stage="fetch_release", step=1, total_steps=6,
            message="正在获取官方 Release 信息…", downloaded_bytes=0, total_bytes=None,
            percent=None, speed_bps=None, target_version=target_version, detail=None,
        )
        if TARGET_BIN.is_symlink() or not TARGET_BIN.is_file():
            detail = f"目标二进制不可用: {TARGET_BIN}"
            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
            return {"ok": False, "status": "target-unavailable", "detail": detail}
        if target_version and not TAG_RE.match(target_version):
            detail = "目标版本号格式无效"
            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
            return {"ok": False, "status": "invalid-version", "detail": detail}

        api_url = f"{ALLOWED_API_PREFIX}/tags/{target_version}" if target_version else f"{ALLOWED_API_PREFIX}/latest"
        release, err = _http_json(api_url)
        if not release:
            release, web_err = _fetch_web_release(target_version)
            if not release:
                detail = f"获取 Release 失败: {err or web_err}"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "release-fetch-failed", "detail": detail}
        tag = str(release.get("tag_name") or "").strip()
        if not TAG_RE.match(tag):
            detail = "Release tag 无效"
            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
            return {"ok": False, "status": "invalid-release", "detail": detail}

        cur_ver = _current_binary_version()
        if cur_ver == tag:
            detail = f"当前已是 {tag}，无需更新"
            _set_job(running=False, done=True, ok=True, stage="succeeded", step=6, percent=100.0, message=detail, detail=detail)
            return {"ok": True, "status": "up-to-date", "version": tag, "detail": detail}

        asset = _pick_asset(release)
        if not asset:
            detail = "未找到适配的 linux-amd64 安装包"
            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
            return {"ok": False, "status": "asset-missing", "detail": detail}
        expected_sha = _extract_sha256(asset)
        if not expected_sha:
            detail = "Release 未提供 SHA256 摘要，出于安全拒绝更新"
            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
            return {"ok": False, "status": "digest-missing", "detail": detail}

        download_url = str(asset["browser_download_url"])
        asset_size = int(asset.get("size") or 0) or None
        _set_job(
            stage="downloading", step=2, target_version=tag,
            message=f"正在下载 {asset.get('name')}…",
            downloaded_bytes=0, total_bytes=asset_size, percent=0.0 if asset_size else None, speed_bps=0.0,
        )
        with tempfile.TemporaryDirectory(prefix="homenas-mihomo-upd-") as tmpdir:
            gz_path = Path(tmpdir) / "mihomo.gz"
            bin_path = Path(tmpdir) / "mihomo"
            req = Request(download_url, headers={"User-Agent": "HomeNAS-UpdateHelper/1.0"})
            hasher = hashlib.sha256()
            total = 0
            started_dl = time.monotonic()
            last_report = started_dl
            try:
                with _proxy_opener().open(req, timeout=90) as resp, open(gz_path, "wb") as out:
                    header_len = int(resp.headers.get("Content-Length") or 0) or asset_size
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_DOWNLOAD_BYTES:
                            detail = "下载包体积超出限制"
                            _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                            return {"ok": False, "status": "download-too-large", "detail": detail}
                        hasher.update(chunk)
                        out.write(chunk)
                        now_dl = time.monotonic()
                        if now_dl - last_report >= 0.15:
                            elapsed = max(0.05, now_dl - started_dl)
                            pct = round(total * 100.0 / header_len, 1) if header_len else None
                            _set_job(downloaded_bytes=total, total_bytes=header_len, percent=pct, speed_bps=total / elapsed)
                            last_report = now_dl
            except (OSError, HTTPError, URLError) as exc:
                detail = f"下载失败: {exc}"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "download-failed", "detail": detail}

            _set_job(
                stage="verifying", step=3, message="正在校验 SHA256 与可执行文件…",
                downloaded_bytes=total, total_bytes=total, percent=100.0,
            )
            actual_sha = hasher.hexdigest().lower()
            if actual_sha != expected_sha:
                detail = "SHA256 校验失败，已中止更新"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "checksum-mismatch", "detail": detail}

            try:
                with gzip.open(gz_path, "rb") as gz_in, open(bin_path, "wb") as bin_out:
                    shutil.copyfileobj(gz_in, bin_out)
                os.chmod(bin_path, 0o755)
            except (OSError, EOFError) as exc:
                detail = f"解压失败: {exc}"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "extract-failed", "detail": detail}

            magic = bin_path.read_bytes()[:4]
            if magic != b"\x7fELF":
                detail = "解压产物不是有效的 Linux ELF 可执行文件"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "invalid-binary", "detail": detail}

            _set_job(stage="testing", step=4, message="正在用新版本预检现有配置 (mihomo -t)…")
            test_proc = subprocess.run(
                [str(bin_path), "-t", "-d", str(CONFIG_DIR), "-f", str(CONFIG_PATH)],
                capture_output=True, text=True, timeout=15, check=False,
            )
            if test_proc.returncode != 0:
                detail = f"新版本配置预检失败，已取消替换: {(test_proc.stderr or test_proc.stdout).strip()[:240]}"
                _set_job(running=False, done=True, ok=False, stage="failed", message=detail, detail=detail)
                return {"ok": False, "status": "config-test-failed", "detail": detail}

            _set_job(stage="installing", step=5, message="正在备份旧版并原子替换二进制…")
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            _atomic_install(TARGET_BIN, _backup_bin_path(), mode=0o755)
            _backup_meta_path().write_text(
                json.dumps({"version": cur_ver, "backed_up_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False),
                encoding="utf-8",
            )

            _set_job(stage="restarting", step=6, message="正在重启 mihomo.service 并等待健康检查…")
            _atomic_install(bin_path, TARGET_BIN, mode=0o755)
            ok, health_err = _restart_and_verify()
            if not ok:
                _atomic_install(_backup_bin_path(), TARGET_BIN, mode=0o755)
                rb_ok, rb_err = _restart_and_verify()
                detail = (
                    f"新版健康检查失败（{health_err}），已自动回滚到 {cur_ver or '上一版本'}"
                    + ("" if rb_ok else f"（注意：回滚后健康检查异常: {rb_err}）")
                )
                _set_job(running=False, done=True, ok=False, stage="rolled_back", message=detail, detail=detail)
                return {"ok": False, "status": "rolled-back", "detail": detail}

        detail = f"Mihomo 已更新至 {tag}，SHA256 与健康检查均通过"
        _set_job(running=False, done=True, ok=True, stage="succeeded", step=6, percent=100.0, message=detail, detail=detail)
        return {
            "ok": True,
            "status": "updated",
            "previous_version": cur_ver,
            "version": _current_binary_version() or tag,
            "sha256": actual_sha,
            "detail": detail,
        }


def start_update_mihomo(target_version: Optional[str]) -> Dict[str, Any]:
    with _JOB_LOCK:
        if _JOB["running"]:
            return {"ok": True, "started": False, "status": "already-running", "detail": "更新任务正在进行中", "job": dict(_JOB)}
        _JOB.update({
            "running": True,
            "done": False,
            "ok": None,
            "stage": "fetch_release",
            "step": 1,
            "total_steps": 6,
            "message": "正在启动更新任务…",
            "downloaded_bytes": 0,
            "total_bytes": None,
            "percent": None,
            "speed_bps": None,
            "target_version": target_version,
            "detail": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        job_snap = dict(_JOB)
    threading.Thread(target=update_mihomo, args=(target_version,), daemon=True).start()
    return {"ok": True, "started": True, "status": "started", "detail": "已开始下载与安装", "job": job_snap}


def rollback_mihomo() -> Dict[str, Any]:
    with _UPDATE_LOCK:
        bak = _backup_bin_path()
        if not bak.is_file():
            return {"ok": False, "status": "no-backup", "detail": "没有可回滚的 Mihomo 备份"}
        _atomic_install(bak, TARGET_BIN, mode=0o755)
        ok, err = _restart_and_verify()
        if not ok:
            return {"ok": False, "status": "rollback-unhealthy", "detail": f"已恢复备份二进制，但健康检查异常: {err}"}
        ver = _current_binary_version()
        return {"ok": True, "status": "rolled-back", "version": ver, "detail": f"已回滚至 {ver or '备份版本'} 并重启生效"}


class UpdateHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(4096)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._reply({"ok": False, "status": "invalid-request", "detail": "无效请求"})
            return
        action = payload.get("action") if isinstance(payload, dict) else None
        if action == "status":
            self._reply(_status())
        elif action == "start_update_mihomo":
            self._reply(start_update_mihomo(payload.get("target_version")))
        elif action == "update_mihomo":
            self._reply(update_mihomo(payload.get("target_version")))
        elif action == "rollback_mihomo":
            self._reply(rollback_mihomo())
        else:
            self._reply({"ok": False, "status": "unknown-action", "detail": "不支持的操作"})

    def _reply(self, body: Dict[str, Any]) -> None:
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n")


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main() -> None:
    SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()
    server = UnixServer(str(SOCKET_PATH), UpdateHandler)
    os.chmod(SOCKET_PATH, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP)
    try:
        import pwd
        uid = pwd.getpwnam(API_USER).pw_uid
        gid = pwd.getpwnam(API_USER).pw_gid
        os.chown(SOCKET_PATH, uid, gid)
    except KeyError:
        pass
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
