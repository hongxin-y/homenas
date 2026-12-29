"""Fixed integrations for optional NAS services.

Host probes remain read-only. Mihomo mutations are separately opt-in, use fixed
server-side configuration, and never accept a path or secret from the browser.
Every command here is an explicit argv list with a short timeout. There is no
shell interpolation and no endpoint supplied by the browser. External probes
are opt-in with ``HOMENAS_ENABLE_EXTERNAL_PROBES=1`` so local development never
accidentally touches a user's running services.
"""

from __future__ import annotations

import json
import os
import ipaddress
import re
import shutil
import socket
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote, urlsplit
from urllib.error import URLError
from urllib.request import Request, urlopen


EXTERNAL_PROBES = os.getenv("HOMENAS_ENABLE_EXTERNAL_PROBES", "0") == "1"
MIHOMO_MUTATIONS_ENABLED = os.getenv("HOMENAS_ENABLE_MIHOMO_MUTATIONS", "0") == "1"
MIHOMO_CONFIG_PATH = os.getenv("HOMENAS_MIHOMO_CONFIG_PATH", "").strip()
MIHOMO_HELPER_SOCKET = os.getenv("HOMENAS_MIHOMO_HELPER_SOCKET", "").strip()


def fixed_command(argv: Sequence[str], timeout: float = 3.0) -> Dict[str, Any]:
    """Run a pre-defined read-only command without invoking a shell."""
    try:
        completed = subprocess.run(
            list(argv),
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": str(exc)}
    return {
        "ok": completed.returncode == 0,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def _controller_call(controller: str, path: str, secret: str = "", method: str = "GET", payload: Optional[Dict[str, Any]] = None, timeout: float = 3.0) -> Dict[str, Any]:
    """Call a fixed Mihomo Controller endpoint without exposing credentials."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(controller.rstrip("/") + path, data=body, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if secret:
        request.add_header("Authorization", "Bearer " + secret)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            body_json = json.loads(raw) if raw else {}
        return {"ok": True, "status": response.status, "body": body_json if isinstance(body_json, dict) else {}}
    except (OSError, URLError, ValueError, UnicodeDecodeError) as exc:
        return {"ok": False, "status": None, "body": {}, "detail": str(exc)}


def _controller_json(controller: str, path: str, secret: str = "", timeout: float = 3.0) -> Dict[str, Any]:
    result = _controller_call(controller, path, secret=secret, timeout=timeout)
    body = result.get("body")
    return body if isinstance(body, dict) else {}


def _mihomo_rules(body: Dict[str, Any]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    for raw in body.get("rules") or []:
        if not isinstance(raw, dict):
            continue
        extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
        rows.append({
            "index": raw.get("index"),
            "type": raw.get("type"),
            "payload": raw.get("payload"),
            "proxy": raw.get("proxy"),
            "size": raw.get("size"),
            "disabled": bool(extra.get("disabled", False)),
            "hit_count": extra.get("hitCount", 0),
            "hit_at": extra.get("hitAt"),
            "miss_count": extra.get("missCount", 0),
            "miss_at": extra.get("missAt"),
        })
    return {"available": bool(rows or "rules" in body), "count": len(rows), "rules": rows, "source": "mihomo /rules"}


def _mihomo_proxies(body: Dict[str, Any]) -> Dict[str, Any]:
    proxies = body.get("proxies") if isinstance(body.get("proxies"), dict) else {}
    groups: List[Dict[str, Any]] = []
    nodes: List[Dict[str, Any]] = []
    group_types = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay", "Smart"}
    for name, raw in proxies.items():
        if not isinstance(raw, dict):
            continue
        kind = raw.get("type") or "Unknown"
        all_nodes = raw.get("all") if isinstance(raw.get("all"), list) else []
        if kind in group_types:
            groups.append({
                "name": name,
                "type": kind,
                "now": raw.get("now"),
                "node_count": len(all_nodes),
                # Keep enough names for a human to inspect a large regional
                # group in the dashboard; this remains metadata-only and
                # does not expose controller credentials.
                "nodes": all_nodes[:200],
                "nodes_truncated": len(all_nodes) > 200,
            })
        else:
            history = raw.get("history") if isinstance(raw.get("history"), list) else []
            delay = history[-1].get("delay") if history and isinstance(history[-1], dict) else None
            nodes.append({
                "name": name,
                "type": kind,
                "alive": raw.get("alive"),
                "udp": raw.get("udp"),
                "delay_ms": delay,
            })
    groups.sort(key=lambda item: str(item["name"]))
    nodes.sort(key=lambda item: str(item["name"]))
    return {
        "available": bool(body),
        "count": len(nodes),
        "group_count": len(groups),
        "groups": groups,
        "nodes": nodes,
        "source": "mihomo /proxies",
    }


def _counter_value(value: Any) -> Optional[int]:
    """Return a non-negative connection byte counter, or None when missing."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _host_from_connection(connection: Dict[str, Any]) -> str:
    """Extract a browser-safe host label from Mihomo connection metadata."""
    metadata = connection.get("metadata") if isinstance(connection.get("metadata"), dict) else {}
    candidates = [
        metadata.get("host"),
        metadata.get("destinationAddress"),
        metadata.get("destination"),
        metadata.get("destinationIP"),
        metadata.get("dstIP"),
    ]
    for raw in candidates:
        value = str(raw or "").strip()
        if not value:
            continue
        try:
            # urlsplit handles host:port and [IPv6]:port when prefixed with //.
            candidate = urlsplit(value if "://" in value else "//" + value).hostname
        except ValueError:
            candidate = None
        candidate = str(candidate or value.split("/", 1)[0]).strip().rstrip(".").lower()
        if candidate:
            try:
                return f"IP · {ipaddress.ip_address(candidate)}"
            except ValueError:
                if re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", candidate, re.IGNORECASE):
                    return candidate
    return "Unavailable"


_MULTI_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.cn", "net.cn", "org.cn",
    "gov.cn", "com.hk", "com.tw", "co.jp", "com.au", "co.kr", "com.sg",
}


def aggregate_mihomo_domain(host: str) -> str:
    """Group subdomains under a practical registrable-domain style label."""
    host = str(host or "Unavailable").strip().lower().rstrip(".")
    if host == "unavailable" or host.startswith("ip ·"):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    suffix = ".".join(labels[-2:])
    return ".".join(labels[-3:]) if suffix in _MULTI_LABEL_SUFFIXES else suffix


class MihomoTrafficTracker:
    """Turn Mihomo's cumulative active-connection counters into deltas.

    Mihomo exposes per-connection counters only while a connection is active.
    The first observation is a baseline; subsequent observations contribute the
    positive counter delta to SQLite. Counter decreases are treated as a reset.
    """

    def __init__(self) -> None:
        self._previous: Dict[str, Dict[str, int]] = {}
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.sample_count = 0

    def sample(self, body: Dict[str, Any], sampled_at: Optional[str] = None) -> Dict[str, Any]:
        timestamp = sampled_at or datetime.now(timezone.utc).isoformat()
        raw_connections = body.get("connections") if isinstance(body.get("connections"), list) else []
        records: List[Dict[str, Any]] = []
        interval_upload = 0
        interval_download = 0
        seen_ids = set()
        for raw in raw_connections:
            if not isinstance(raw, dict):
                continue
            connection_id = str(raw.get("id") or "").strip()
            upload = _counter_value(raw.get("upload"))
            download = _counter_value(raw.get("download"))
            if not connection_id or upload is None or download is None:
                continue
            seen_ids.add(connection_id)
            previous = self._previous.get(connection_id)
            if previous is None:
                delta_upload = delta_download = 0
            else:
                delta_upload = upload if upload < previous["upload"] else upload - previous["upload"]
                delta_download = download if download < previous["download"] else download - previous["download"]
            self._previous[connection_id] = {"upload": upload, "download": download, "missed": 0}
            if delta_upload or delta_download:
                domain = aggregate_mihomo_domain(_host_from_connection(raw))
                records.append({
                    "ts": timestamp,
                    "domain": domain,
                    "upload_bytes": delta_upload,
                    "download_bytes": delta_download,
                    "quality": "ok",
                    "source": "mihomo /connections",
                })
                interval_upload += delta_upload
                interval_download += delta_download
        for connection_id in list(self._previous):
            if connection_id in seen_ids:
                continue
            self._previous[connection_id]["missed"] = self._previous[connection_id].get("missed", 0) + 1
            if self._previous[connection_id]["missed"] >= 3:
                del self._previous[connection_id]
        self.sample_count += 1
        return {
            "available": True,
            "source": "mihomo /connections",
            "sampled_at": timestamp,
            "tracked_since": self.started_at,
            "sample_count": self.sample_count,
            "connection_count": len(raw_connections),
            "interval_upload_bytes": interval_upload,
            "interval_download_bytes": interval_download,
            "controller_total_upload_bytes": _counter_value(body.get("uploadTotal")),
            "controller_total_download_bytes": _counter_value(body.get("downloadTotal")),
            "_sample_records": records,
        }


def _valid_mihomo_name(value: str) -> bool:
    return bool(value and len(value) <= 256 and not any(ord(ch) < 32 for ch in value))


def select_mihomo_proxy(group: str, node: str) -> Dict[str, Any]:
    """Select a node only when an explicit mutation opt-in is enabled."""
    group = str(group or "").strip()
    node = str(node or "").strip()
    if not _valid_mihomo_name(group) or not _valid_mihomo_name(node):
        return {"ok": False, "status": "invalid-input", "detail": "代理组或节点名称无效"}
    if not MIHOMO_MUTATIONS_ENABLED:
        return {"ok": False, "status": "read-only", "detail": "项目当前保持 Mihomo 只读；未启用配置变更"}
    controller = os.getenv("HOMENAS_MIHOMO_CONTROLLER", "").strip().rstrip("/")
    secret = os.getenv("HOMENAS_MIHOMO_SECRET", "")
    if not controller or not EXTERNAL_PROBES:
        return {"ok": False, "status": "unavailable", "detail": "Controller 外部探测未启用或未配置"}
    current = _controller_call(controller, "/proxies/" + quote(group, safe=""), secret=secret)
    current_body = current.get("body") if isinstance(current.get("body"), dict) else {}
    available_nodes = current_body.get("all") if isinstance(current_body.get("all"), list) else []
    if not current.get("ok") or not current_body:
        return {"ok": False, "status": "controller-error", "detail": "无法读取代理组当前状态"}
    if available_nodes and node not in available_nodes:
        return {"ok": False, "status": "invalid-node", "detail": "所选节点不属于该代理组"}
    previous = current_body.get("now")
    result = _controller_call(controller, "/proxies/" + quote(group, safe=""), secret=secret, method="PUT", payload={"name": node})
    if not result.get("ok"):
        return {"ok": False, "status": "controller-error", "detail": "Controller 节点切换失败"}
    return {"ok": True, "status": "selected", "group": group, "node": node, "previous": previous, "detail": "节点切换请求已发送"}


def mihomo_rule_toggle(index: Any, disabled: Any) -> Dict[str, Any]:
    """Enable or disable one loaded rule through Mihomo's runtime API.

    Mihomo exposes PATCH /rules/disable for this operation. It is deliberately
    described as a runtime toggle: the upstream API resets it after a kernel
    restart, while persistent rule-text editing belongs to the profile/config
    manager rather than the controller.
    """
    try:
        rule_index = int(index)
    except (TypeError, ValueError):
        return {"ok": False, "status": "invalid-input", "detail": "规则索引无效"}
    if rule_index < 0 or rule_index > 100000:
        return {"ok": False, "status": "invalid-input", "detail": "规则索引超出范围"}
    disabled_value = bool(disabled)
    if not MIHOMO_MUTATIONS_ENABLED:
        return {"ok": False, "status": "read-only", "detail": "项目当前保持 Mihomo 只读；未启用配置变更"}
    controller = os.getenv("HOMENAS_MIHOMO_CONTROLLER", "").strip().rstrip("/")
    secret = os.getenv("HOMENAS_MIHOMO_SECRET", "")
    if not controller or not EXTERNAL_PROBES:
        return {"ok": False, "status": "unavailable", "detail": "Controller 外部探测未启用或未配置"}
    current = _controller_json(controller, "/rules", secret)
    rows = current.get("rules") if isinstance(current.get("rules"), list) else []
    if not any(isinstance(row, dict) and row.get("index") == rule_index for row in rows):
        return {"ok": False, "status": "invalid-index", "detail": "当前规则列表中不存在该索引"}
    result = _controller_call(
        controller,
        "/rules/disable",
        secret=secret,
        method="PATCH",
        payload={str(rule_index): disabled_value},
    )
    if not result.get("ok"):
        return {"ok": False, "status": "controller-error", "detail": "Controller 规则开关失败"}
    return {
        "ok": True,
        "status": "updated",
        "index": rule_index,
        "disabled": disabled_value,
        "persistent": False,
        "detail": "运行时规则状态已更新；Mihomo 重启后会恢复配置文件状态",
    }


def mihomo_rule_draft(rules: Any) -> Dict[str, Any]:
    """Validate a rule draft without writing any Mihomo configuration."""
    clean, errors = _normalize_mihomo_rules(rules)
    return {
        "ok": not errors and bool(clean),
        "rules": clean,
        "count": len(clean),
        "errors": errors,
        "apply_enabled": mihomo_persistent_edit_status()["enabled"],
        "detail": "规则草稿已通过本地校验；可用时可写入指定 Mihomo 配置并请求 reload。",
    }


def _normalize_mihomo_rules(rules: Any) -> tuple[List[str], List[str]]:
    """Normalize browser-supplied rule lines without allowing multiline injection."""
    if isinstance(rules, str):
        values = rules.splitlines()
    elif isinstance(rules, list):
        values = [str(item) for item in rules]
    else:
        values = []
    clean: List[str] = []
    errors: List[str] = []
    for index, raw in enumerate(values, start=1):
        line = raw.strip()
        if not line:
            continue
        if len(line) > 1024 or "\r" in line or "\n" in line:
            errors.append(f"第 {index} 行长度或字符无效")
            continue
        if not line.startswith("#") and len(line.split(",")) < 2:
            errors.append(f"第 {index} 行不是可识别的 Mihomo 规则格式")
            continue
        clean.append(line)
    return clean, errors


def _mihomo_config_file() -> Optional[Path]:
    if not MIHOMO_CONFIG_PATH:
        return None
    try:
        path = Path(MIHOMO_CONFIG_PATH).expanduser()
    except (OSError, ValueError):
        return None
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        return None
    return path


def mihomo_persistent_edit_status() -> Dict[str, Any]:
    """Return a browser-safe capability summary for persistent Mihomo edits."""
    path = _mihomo_config_file()
    if not MIHOMO_MUTATIONS_ENABLED:
        return {"enabled": False, "reason": "HOMENAS_ENABLE_MIHOMO_MUTATIONS 未启用"}
    if not EXTERNAL_PROBES:
        return {"enabled": False, "reason": "外部服务探测未启用"}
    if MIHOMO_HELPER_SOCKET:
        try:
            helper_stat = os.lstat(MIHOMO_HELPER_SOCKET)
        except OSError:
            return {"enabled": False, "reason": "Mihomo root helper socket 不可用"}
        if stat.S_ISLNK(helper_stat.st_mode) or not stat.S_ISSOCK(helper_stat.st_mode):
            return {"enabled": False, "reason": "Mihomo root helper socket 不可用"}
        return {"enabled": True, "reason": "由受限 root helper 备份、写回并 reload Mihomo"}
    if not path:
        return {"enabled": False, "reason": "未配置可写的 HOMENAS_MIHOMO_CONFIG_PATH"}
    if not os.access(path, os.W_OK):
        return {"enabled": False, "reason": "HomeNAS 运行用户没有 Mihomo 配置文件写权限"}
    return {"enabled": True, "reason": "规则可写入配置文件并请求 Mihomo reload"}


def _replace_top_level_rules(text: str, rules: List[str]) -> str:
    """Replace only the top-level YAML rules list while preserving other keys."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"^rules\s*:", line)), None)
    replacement = ["rules:"] + [f"  - {json.dumps(rule, ensure_ascii=False)}" for rule in rules]
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(replacement)
    elif not re.match(r"^rules\s*:\s*(?:#.*)?$", lines[start]):
        # Also handle a compact `rules: []` form without creating a duplicate
        # YAML key. Nested/indented rules are deliberately not considered.
        lines[start:start + 1] = replacement
    else:
        end = start + 1
        while end < len(lines):
            line = lines[end]
            if re.match(r"^[^\s#][^:]*\s*:", line):
                break
            end += 1
        lines[start:end] = replacement
    return "\n".join(lines).rstrip("\n") + "\n"


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.homenas-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _mihomo_helper_call(rules: List[str]) -> Dict[str, Any]:
    """Ask the fixed root helper to apply rules without exposing a path or secret."""
    if not MIHOMO_HELPER_SOCKET:
        return {"ok": False, "status": "unavailable", "detail": "Mihomo helper 未配置"}
    request = json.dumps({"action": "apply_rules", "rules": rules}, ensure_ascii=False).encode("utf-8") + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(8.0)
            channel.connect(MIHOMO_HELPER_SOCKET)
            channel.sendall(request)
            chunks: List[bytes] = []
            while True:
                chunk = channel.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        raw = b"".join(chunks).split(b"\n", 1)[0]
        result = json.loads(raw.decode("utf-8"))
        return result if isinstance(result, dict) else {"ok": False, "status": "helper-error", "detail": "helper 返回格式无效"}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"ok": False, "status": "helper-unavailable", "detail": f"Mihomo root helper 不可用：{exc}"}


def mihomo_rules_apply(rules: Any) -> Dict[str, Any]:
    """Persist validated rules, back up the old file, then request Mihomo reload."""
    clean, errors = _normalize_mihomo_rules(rules)
    if errors or not clean:
        return {"ok": False, "status": "invalid-rules", "errors": errors or ["至少需要一条规则"], "detail": "规则未写入"}
    capability = mihomo_persistent_edit_status()
    if not capability["enabled"]:
        return {"ok": False, "status": "read-only", "detail": capability["reason"]}
    if MIHOMO_HELPER_SOCKET:
        return _mihomo_helper_call(clean)
    controller = os.getenv("HOMENAS_MIHOMO_CONTROLLER", "").strip().rstrip("/")
    secret = os.getenv("HOMENAS_MIHOMO_SECRET", "")
    path = _mihomo_config_file()
    if not controller or not path:
        return {"ok": False, "status": "unavailable", "detail": "Mihomo Controller 或配置文件不可用"}
    try:
        original = path.read_bytes()
        mode = stat.S_IMODE(path.stat().st_mode)
        runtime_dir = Path(os.getenv("HOMENAS_RUNTIME_DIR", "runtime"))
        backup_dir = runtime_dir / "mihomo-backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = backup_dir / f"{path.name}.{stamp}.bak"
        backup.write_bytes(original)
        os.chmod(backup, 0o600)
        updated = _replace_top_level_rules(original.decode("utf-8"), clean).encode("utf-8")
        _atomic_write(path, updated, mode)
    except (OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "status": "write-failed", "detail": f"配置文件写入失败：{exc}"}

    # The Controller reload endpoint uses force=true as a query parameter.
    # The file was already written by HomeNAS, so keep the request path empty;
    # this avoids passing an arbitrary filesystem path through the Controller.
    reload_result = _controller_call(controller, "/configs?force=true", secret=secret, method="PUT", payload={"path": "", "payload": ""})
    if not reload_result.get("ok"):
        try:
            _atomic_write(path, original, mode)
        except OSError:
            return {"ok": False, "status": "rollback-failed", "detail": "Mihomo reload 失败，且配置文件自动回滚失败", "backup": backup.name}
        return {"ok": False, "status": "reload-failed", "detail": "Mihomo reload 失败，配置文件已自动回滚", "backup": backup.name}
    return {"ok": True, "status": "applied", "count": len(clean), "backup": backup.name, "persistent": True, "detail": f"已写入 {len(clean)} 条规则并请求 Mihomo reload"}


def _valid_ping_target(target: str) -> bool:
    if not target or len(target) > 253 or any(ch.isspace() for ch in target):
        return False
    try:
        ipaddress.ip_address(target)
        return True
    except ValueError:
        pass
    return bool(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", target)) and ".." not in target


def ping_target(target: str) -> Dict[str, Any]:
    """Run one bounded, shell-free ICMP probe requested by an authenticated user."""
    target = str(target or "").strip()
    if not _valid_ping_target(target):
        return {"ok": False, "target": target[:253], "status": "invalid-target", "detail": "请输入合法的 IP 地址或主机名"}
    ping = shutil.which("ping")
    if not ping:
        return {"ok": False, "target": target, "status": "unavailable", "detail": "系统未安装 ping"}
    argv = [ping, "-n", "1", "-w", "2000", target] if os.name == "nt" else [ping, "-c", "1", "-W", "2", target]
    result = fixed_command(argv, timeout=4.0)
    output = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
    match = re.search(r"(?:time|时间)[=<]\s*([0-9]+(?:\.[0-9]+)?)\s*ms", output, re.IGNORECASE)
    if result.get("ok"):
        return {"ok": True, "target": target, "status": "reachable", "latency_ms": float(match.group(1)) if match else None, "detail": "Ping 成功"}
    return {"ok": False, "target": target, "status": "unreachable", "latency_ms": float(match.group(1)) if match else None, "detail": "目标无响应或 ICMP 被拦截"}


def parse_tailscale_status(payload: str) -> Dict[str, Any]:
    """Reduce tailscale JSON to browser-safe health facts; omit peer names/IPs."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return {"online": None, "quality": "unavailable", "reason": "invalid tailscale JSON"}
    self_node = data.get("Self") or {}
    peers = data.get("Peer") or {}
    online = bool(self_node.get("Online")) if "Online" in self_node else None
    addresses = self_node.get("TailscaleIPs") or []
    online_peers = sum(1 for peer in peers.values() if peer.get("Online") is True) if isinstance(peers, dict) else 0
    return {
        "online": online,
        "self_ip_available": bool(addresses),
        "peer_count": len(peers) if isinstance(peers, dict) else 0,
        "online_peer_count": online_peers,
        "quality": "ok",
        "source": "tailscale status --json",
    }


def _tailscale_peer_summary(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    peers = data.get("Peer") or {}
    rows: List[Dict[str, Any]] = []
    if not isinstance(peers, dict):
        return rows
    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        dns_name = str(peer.get("DNSName") or peer.get("HostName") or "").rstrip(".")
        rows.append({
            "name": str(peer.get("HostName") or dns_name or "Unnamed peer"),
            "dns_name": dns_name or None,
            "online": peer.get("Online") if isinstance(peer.get("Online"), bool) else None,
            "last_seen": peer.get("LastSeen"),
            "relay": peer.get("CurAddr") or peer.get("Relay") or None,
            "exit_node": bool(peer.get("ExitNode")),
        })
    return sorted(rows, key=lambda row: (not bool(row.get("online")), str(row.get("name"))))


def collect_tailscale() -> Dict[str, Any]:
    path = shutil.which("tailscale")
    result: Dict[str, Any] = {
        "available": bool(path),
        "path": path,
        "online": None,
        "peer_count": None,
        "online_peer_count": None,
        "detail": "只读状态；不执行 tailscale up/down/logout。",
    }
    if not path or not EXTERNAL_PROBES:
        result["reason"] = "外部探测未启用" if path else "tailscale 未安装"
        return result
    probe = fixed_command([path, "status", "--json"], timeout=4)
    if not probe["ok"]:
        result["reason"] = "tailscale status 不可用"
        return result
    result.update(parse_tailscale_status(probe["stdout"]))
    try:
        payload = json.loads(probe["stdout"])
        result["peers"] = _tailscale_peer_summary(payload)
    except (TypeError, ValueError):
        result["peers"] = []
    return result


def collect_mihomo(traffic_tracker: Optional[MihomoTrafficTracker] = None) -> Dict[str, Any]:
    path = shutil.which("mihomo") or shutil.which("clash")
    controller = os.getenv("HOMENAS_MIHOMO_CONTROLLER", "").strip().rstrip("/")
    secret = os.getenv("HOMENAS_MIHOMO_SECRET", "")
    persistent_status = mihomo_persistent_edit_status()
    result: Dict[str, Any] = {
        "available": bool(path),
        "path": path,
        "controller_available": None,
        "mode": None,
        "version": None,
        "config": {},
        "rules": {"available": False, "count": 0, "rules": [], "reason": "Controller 未连接"},
        "proxies": {"available": False, "count": 0, "group_count": 0, "groups": [], "nodes": [], "reason": "Controller 未连接"},
        "traffic": {"available": False, "history_available": False, "download": [], "upload": [], "reason": "Controller 未连接"},
        "detail": "Secret 仅在服务器环境变量中使用；浏览器不会收到 Secret。",
        "mutation_enabled": MIHOMO_MUTATIONS_ENABLED,
        "persistent_edit_enabled": persistent_status["enabled"],
        "persistent_edit_detail": persistent_status["reason"],
        "mutation_detail": "节点切换与规则运行时启停需要显式启用 HOMENAS_ENABLE_MIHOMO_MUTATIONS；规则持久化写回需要可写配置文件或受限 root helper socket。",
    }
    if not controller or not EXTERNAL_PROBES:
        result["reason"] = "Controller 外部探测未启用或未配置"
        return result
    # Only fixed read-only endpoints are called. No browser-provided URL or path.
    version = _controller_json(controller, "/version", secret)
    if not version:
        result["controller_available"] = False
        result["reason"] = "Controller version endpoint unavailable"
        return result
    result["controller_available"] = True
    result["version"] = version.get("version")
    configs = _controller_json(controller, "/configs", secret)
    result["mode"] = configs.get("mode")
    result["config"] = {
        key: configs.get(key)
        for key in ("port", "socks-port", "redir-port", "tproxy-port", "mixed-port", "allow-lan", "bind-address", "tun")
        if key in configs
    }
    result["rules"] = _mihomo_rules(_controller_json(controller, "/rules", secret))
    result["proxies"] = _mihomo_proxies(_controller_json(controller, "/proxies", secret))
    connections = _controller_json(controller, "/connections", secret, timeout=4.0)
    # Mihomo returns `connections: null` when there are no active connections.
    # That is a valid empty snapshot, not a malformed controller response.
    if isinstance(connections.get("connections"), list) or connections.get("connections") is None:
        tracker = traffic_tracker or MihomoTrafficTracker()
        result["traffic"] = tracker.sample(connections)
    else:
        result["traffic"] = {
            "available": False,
            "history_available": False,
            "download": [],
            "upload": [],
            "reason": "Controller /connections 返回不可解析",
            "source": "mihomo /connections",
        }
    return result


def collect_seafile() -> Dict[str, Any]:
    endpoint = os.getenv("HOMENAS_SEAFILE_HEALTH_URL", "").strip()
    result: Dict[str, Any] = {
        "configured": bool(endpoint),
        "healthy": None,
        "detail": "只执行配置的 HTTP GET 健康检查，不修改 Seafile 数据。",
    }
    if not endpoint or not EXTERNAL_PROBES:
        result["reason"] = "Seafile 健康端点未配置或外部探测未启用"
        return result
    if not endpoint.startswith(("http://", "https://")):
        result["reason"] = "健康端点必须是 http(s)"
        return result
    try:
        request = Request(endpoint, method="GET")
        with urlopen(request, timeout=3) as response:
            result["status_code"] = response.status
            result["healthy"] = 200 <= response.status < 400
    except (OSError, URLError):
        result["healthy"] = False
        result["reason"] = "health endpoint unavailable"
    return result


def discover_systemd_services() -> Dict[str, Any]:
    if not EXTERNAL_PROBES or not shutil.which("systemctl"):
        return {"available": False, "services": [], "reason": "systemd 探测未启用或 systemctl 不存在"}
    probe = fixed_command(["systemctl", "list-units", "--type=service", "--state=running", "--no-legend", "--no-pager"], timeout=4)
    if not probe["ok"]:
        return {"available": False, "services": [], "reason": "systemctl 查询失败"}
    names: List[str] = []
    for line in probe["stdout"].splitlines():
        parts = line.split()
        if parts:
            names.append(parts[0])
    return {"available": True, "services": names, "source": "systemctl"}


def discover_docker_services() -> Dict[str, Any]:
    if not EXTERNAL_PROBES or not shutil.which("docker"):
        return {"available": False, "containers": [], "reason": "Docker 探测未启用或 docker 不存在"}
    probe = fixed_command(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"], timeout=4)
    if not probe["ok"]:
        return {"available": False, "containers": [], "reason": "Docker socket 不可用或权限不足"}
    containers = []
    for line in probe["stdout"].splitlines():
        name, _, rest = line.partition("\t")
        image, _, status = rest.partition("\t")
        containers.append({"name": name, "image": image, "status": status})
    return {"available": True, "containers": containers, "source": "docker ps"}


def discover_block_devices() -> Dict[str, Any]:
    """Read physical/partition inventory with lsblk JSON; never mutates disks."""
    if not shutil.which("lsblk"):
        return {"available": False, "devices": [], "reason": "lsblk 未安装"}
    probe = fixed_command(["lsblk", "-J", "-o", "NAME,TYPE,SIZE,MODEL,FSTYPE,MOUNTPOINTS,RO,TRAN,RM,HOTPLUG"], timeout=4)
    if not probe["ok"]:
        return {"available": False, "devices": [], "reason": "lsblk 查询失败"}
    return parse_lsblk_json(probe["stdout"])


def _classify_disk_location(transport: Optional[str], removable: Optional[bool], hotplug: Optional[bool]) -> Optional[str]:
    tran = (transport or "").strip().lower()
    if tran in {"usb", "firewire", "mmc"} or removable is True or hotplug is True:
        return "external"
    if tran in {"sata", "nvme", "ata", "scsi", "sas"} and removable is not True and hotplug is not True:
        return "internal"
    return None


def parse_lsblk_json(payload: str) -> Dict[str, Any]:
    try:
        raw = json.loads(payload)
    except ValueError:
        return {"available": False, "devices": [], "reason": "lsblk 返回无法解析"}

    def flatten(
        items: List[Dict[str, Any]],
        parent_transport: Optional[str] = None,
        parent_removable: Optional[bool] = None,
        parent_hotplug: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for item in items:
            raw_tran = item.get("tran")
            transport = (str(raw_tran).strip().lower() if raw_tran else parent_transport) or None
            removable = bool(item.get("rm")) if item.get("rm") is not None else parent_removable
            hotplug = bool(item.get("hotplug")) if item.get("hotplug") is not None else parent_hotplug
            location = _classify_disk_location(transport, removable, hotplug)
            result.append({
                "name": item.get("name"),
                "type": item.get("type"),
                "size": item.get("size"),
                "model": item.get("model"),
                "fstype": item.get("fstype"),
                "mountpoints": item.get("mountpoints") or [],
                "read_only": item.get("ro"),
                "transport": transport,
                "removable": removable,
                "hotplug": hotplug,
                "location": location,
            })
            result.extend(flatten(item.get("children") or [], transport, removable, hotplug))
        return result

    return {"available": True, "devices": flatten(raw.get("blockdevices") or []), "source": "lsblk"}

