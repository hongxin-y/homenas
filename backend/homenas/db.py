from __future__ import annotations

import json
import sqlite3
import threading
import time as _time
from contextlib import closing
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS metric_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL,
    unit TEXT,
    quality TEXT NOT NULL DEFAULT 'ok',
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_metric_samples_metric_ts
    ON metric_samples(metric, ts);
CREATE TABLE IF NOT EXISTS metric_aggregates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket_start TEXT NOT NULL,
    bucket_seconds INTEGER NOT NULL,
    metric TEXT NOT NULL,
    value_avg REAL,
    value_min REAL,
    value_max REAL,
    sample_count INTEGER NOT NULL DEFAULT 0,
    quality TEXT NOT NULL DEFAULT 'ok'
);
CREATE TABLE IF NOT EXISTS energy_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    domain TEXT NOT NULL,
    energy_j REAL,
    watts REAL,
    quality TEXT NOT NULL DEFAULT 'unavailable',
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_energy_records_ts_domain
    ON energy_records(ts, domain);
CREATE TABLE IF NOT EXISTS network_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    interface_name TEXT NOT NULL,
    rx_bytes REAL,
    tx_bytes REAL,
    rx_bytes_per_second REAL,
    tx_bytes_per_second REAL,
    quality TEXT NOT NULL DEFAULT 'ok'
);
CREATE TABLE IF NOT EXISTS mihomo_traffic_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    domain TEXT NOT NULL,
    upload_bytes INTEGER NOT NULL DEFAULT 0,
    download_bytes INTEGER NOT NULL DEFAULT 0,
    quality TEXT NOT NULL DEFAULT 'ok',
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_mihomo_traffic_domain_ts
    ON mihomo_traffic_records(domain, ts);
CREATE TABLE IF NOT EXISTS disk_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    device TEXT,
    mountpoint TEXT,
    used_bytes INTEGER,
    total_bytes INTEGER,
    temperature_c REAL,
    smart_state TEXT,
    quality TEXT NOT NULL DEFAULT 'ok'
);
CREATE TABLE IF NOT EXISTS service_registry (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT,
    deployment TEXT,
    access_url TEXT,
    manifest_source TEXT,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS service_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    status TEXT,
    health TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    recovered_at TEXT,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    password_digest TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_digest TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def add_metric_samples(self, samples: List[Dict[str, Any]]) -> None:
        if not samples:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT INTO metric_samples(ts, metric, value, unit, quality, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        sample.get("ts") or utc_now(),
                        sample["metric"],
                        sample.get("value"),
                        sample.get("unit"),
                        sample.get("quality", "ok"),
                        sample.get("source"),
                    )
                    for sample in samples
                ],
            )
            self.conn.commit()

    def add_energy_samples(self, samples: List[Dict[str, Any]]) -> None:
        """Persist only valid perf intervals; unavailable samples are omitted."""
        valid = [sample for sample in samples if sample.get("quality") == "ok" and sample.get("joules") is not None]
        if not valid:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT INTO energy_records(ts, domain, energy_j, watts, quality, source) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        sample.get("ts") or utc_now(),
                        sample["domain"],
                        sample.get("joules"),
                        sample.get("watts"),
                        sample.get("quality", "ok"),
                        sample.get("source", "perf/RAPL"),
                    )
                    for sample in valid
                ],
            )
            self.conn.commit()

    def add_mihomo_traffic_samples(self, samples: List[Dict[str, Any]]) -> None:
        """Persist positive per-connection deltas grouped by detected domain."""
        valid = []
        for sample in samples or []:
            try:
                upload = max(0, int(sample.get("upload_bytes", 0)))
                download = max(0, int(sample.get("download_bytes", 0)))
            except (TypeError, ValueError):
                continue
            if not sample.get("domain") or (upload == 0 and download == 0):
                continue
            valid.append((
                sample.get("ts") or utc_now(),
                str(sample["domain"])[:253],
                upload,
                download,
                sample.get("quality", "ok"),
                sample.get("source", "mihomo /connections"),
            ))
        if not valid:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT INTO mihomo_traffic_records(ts, domain, upload_bytes, download_bytes, quality, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                valid,
            )
            self.conn.commit()

    def mihomo_traffic_summary(self, hours: int = 24) -> Dict[str, Any]:
        """Aggregate persisted Mihomo domain deltas for a bounded rolling period."""
        hours = max(1, min(int(hours), 24 * 30))
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._lock:
            rows = self.conn.execute(
                "SELECT domain, SUM(upload_bytes) AS upload_bytes, SUM(download_bytes) AS download_bytes, "
                "COUNT(*) AS samples, MAX(ts) AS last_seen "
                "FROM mihomo_traffic_records WHERE quality='ok' AND ts >= ? GROUP BY domain",
                (since,),
            ).fetchall()
        items = [
            {
                "domain": str(row["domain"]),
                "upload_bytes": int(row["upload_bytes"] or 0),
                "download_bytes": int(row["download_bytes"] or 0),
                "samples": int(row["samples"] or 0),
                "last_seen": row["last_seen"],
            }
            for row in rows
        ]
        return {
            "available": bool(items),
            "period_hours": hours,
            "since": since,
            "download": sorted(items, key=lambda item: (-item["download_bytes"], item["domain"])),
            "upload": sorted(items, key=lambda item: (-item["upload_bytes"], item["domain"])),
            "total_download_bytes": sum(item["download_bytes"] for item in items) if items else None,
            "total_upload_bytes": sum(item["upload_bytes"] for item in items) if items else None,
            "domain_count": len(items) if items else None,
            "source": "HomeNAS SQLite deltas from Mihomo /connections",
        }

    def energy_summary(self, day: Optional[str] = None) -> Dict[str, Any]:
        """Return per-domain energy and Package-only daily totals.

        RAPL domains are separate measurements.  The legacy ``total_*`` keys
        therefore refer to the CPU Package domain only; they must never sum
        Package, Cores, GPU, DRAM and PSys into an outlet-power estimate.
        """
        requested_day = day or datetime.now().astimezone().date().isoformat()
        summary = self.energy_period(requested_day, requested_day)
        summary["day"] = requested_day
        return summary

    @staticmethod
    def local_day_bounds(start: str, end: str) -> tuple[str, str]:
        """Convert an inclusive local-calendar date range into UTC ISO bounds.

        Comparing the raw ``ts`` column against these bounds lets SQLite use the
        ``(ts, domain)`` index.  The previous ``date(ts, 'localtime')`` predicate
        forced a full scan of every energy row on each collector cycle.
        """
        start_dt = datetime.combine(date.fromisoformat(start), dtime.min).astimezone(timezone.utc)
        end_dt = datetime.combine(date.fromisoformat(end) + timedelta(days=1), dtime.min).astimezone(timezone.utc)
        return start_dt.isoformat(), end_dt.isoformat()

    def energy_period(self, start: str, end: str) -> Dict[str, Any]:
        """Return per-domain energy for an inclusive local-calendar date range."""
        lower, upper = self.local_day_bounds(start, end)
        with self._lock:
            rows = self.conn.execute(
                "SELECT domain, SUM(energy_j) AS joules, AVG(watts) AS average_watts, "
                "MAX(watts) AS peak_watts, COUNT(*) AS samples "
                "FROM energy_records WHERE quality='ok' AND ts >= ? AND ts < ? GROUP BY domain",
                (lower, upper),
            ).fetchall()
        domains: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            joules = float(row["joules"] or 0.0)
            domains[row["domain"]] = {
                "joules": joules,
                "wh": joules / 3600.0,
                "kwh": joules / 3600000.0,
                "average_watts": float(row["average_watts"]) if row["average_watts"] is not None else None,
                "peak_watts": float(row["peak_watts"]) if row["peak_watts"] is not None else None,
                "samples": int(row["samples"]),
            }
        package = domains.get("package")
        package_joules = package["joules"] if package is not None else None
        return {
            "available": bool(domains),
            "start": start,
            "end": end,
            "domains": domains,
            "total_domain": "package" if package is not None else None,
            "total_joules": package_joules,
            "total_wh": package_joules / 3600.0 if package_joules is not None else None,
            "total_kwh": package_joules / 3600000.0 if package_joules is not None else None,
            "semantics": "total_* 仅代表 Package；其他 domain 分开累计，不能相加解释为插座功耗。",
        }

    def energy_records_for_period(self, start: str, end: str) -> List[tuple[str, float]]:
        """Return valid CPU Package intervals for time-of-use billing.

        Each row is an interval energy value, timestamped by the collector.
        The query deliberately excludes every non-Package RAPL domain so the
        tariff calculation cannot accidentally turn component readings into
        an outlet-power estimate.
        """
        lower, upper = self.local_day_bounds(start, end)
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, energy_j FROM energy_records "
                "WHERE quality='ok' AND domain='package' "
                "AND ts >= ? AND ts < ? "
                "ORDER BY ts",
                (lower, upper),
            ).fetchall()
        return [(str(row["ts"]), float(row["energy_j"])) for row in rows if row["energy_j"] is not None]

    def energy_records_since(self, since: str) -> List[tuple[str, float, Optional[float]]]:
        """Return recent valid Package intervals with Watts for rolling estimates."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, energy_j, watts FROM energy_records "
                "WHERE quality='ok' AND domain='package' AND ts >= ? ORDER BY ts",
                (since,),
            ).fetchall()
        return [
            (str(row["ts"]), float(row["energy_j"]), float(row["watts"]) if row["watts"] is not None else None)
            for row in rows
            if row["energy_j"] is not None
        ]

    def recent_metrics(self, metric: str, limit: int = 60) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts, metric, value, unit, quality, source FROM metric_samples "
                "WHERE metric = ? ORDER BY id DESC LIMIT ?",
                (metric, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    # Short server-side cache so repeated tab switches / polling never re-aggregate.
    _CHART_TTL = {"5m": 2.0, "1h": 10.0, "6h": 30.0, "24h": 30.0}

    def chart_history(self, window: str = "5m") -> Dict[str, Any]:
        """Return bucket-aggregated chart points from SQLite up to 24 hours.

        Uses its own short-lived connection (WAL readers do not block writers),
        so a slow collector cycle holding the shared connection lock can never
        stall the dashboard charts.
        """
        windows = {
            "5m": (5 * 60, 5),
            "1h": (60 * 60, 30),
            "6h": (6 * 60 * 60, 180),
            "24h": (24 * 60 * 60, 600),
        }
        key = window if window in windows else "5m"
        cache = getattr(self, "_chart_cache", None)
        if cache is None:
            cache = self._chart_cache = {}
        cached = cache.get(key)
        now_mono = _time.monotonic()
        if cached is not None and now_mono - cached[0] < self._CHART_TTL[key]:
            return cached[1]
        span_seconds, bucket_seconds = windows[key]
        since = (datetime.now(timezone.utc) - timedelta(seconds=span_seconds)).isoformat()
        metric_map = {
            "cpu.percent": "cpu_percent",
            "memory.percent": "memory_percent",
            "network.rx": "rx",
            "network.tx": "tx",
            "power.package": "power_watts",
        }
        buckets: Dict[int, Dict[str, Any]] = {}
        with closing(sqlite3.connect(str(self.path), timeout=10)) as reader:
            for metric_name, field_name in metric_map.items():
                rows = reader.execute(
                    "SELECT CAST(strftime('%s', ts) AS INTEGER) / ? AS b, AVG(value), MAX(ts) "
                    "FROM metric_samples WHERE metric = ? AND ts >= ? AND value IS NOT NULL "
                    "GROUP BY b ORDER BY b",
                    (bucket_seconds, metric_name, since),
                ).fetchall()
                for bucket_id, avg_val, max_ts in rows:
                    if bucket_id is None:
                        continue
                    entry = buckets.setdefault(
                        int(bucket_id),
                        {
                            "timestamp": max_ts,
                            "cpu_percent": None,
                            "memory_percent": None,
                            "rx": None,
                            "tx": None,
                            "power_watts": None,
                        },
                    )
                    if max_ts and (not entry["timestamp"] or max_ts > entry["timestamp"]):
                        entry["timestamp"] = max_ts
                    entry[field_name] = float(avg_val) if avg_val is not None else None
        points = [buckets[k] for k in sorted(buckets.keys())]
        result = {
            "window": key,
            "span_seconds": span_seconds,
            "bucket_seconds": bucket_seconds,
            "points": points,
        }
        cache[key] = (now_mono, result)
        return result

    def write_alerts(self, alerts: List[Dict[str, Any]]) -> None:
        now = utc_now()
        with self._lock:
            previous_active = {
                row["id"]
                for row in self.conn.execute("SELECT id FROM alerts WHERE recovered_at IS NULL").fetchall()
            }
            active_ids = set()
            for alert in alerts:
                alert_id = alert["id"]
                active_ids.add(alert_id)
                existing = self.conn.execute(
                    "SELECT first_seen, recovered_at FROM alerts WHERE id=?", (alert_id,)
                ).fetchone()
                event = "opened" if alert_id not in previous_active else "updated"
                first_seen = (
                    existing["first_seen"]
                    if existing is not None and existing["recovered_at"] is None
                    else alert.get("first_seen") or now
                )
                self.conn.execute(
                    """INSERT INTO alerts(id, severity, title, detail, first_seen, last_seen)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET severity=excluded.severity,
                    title=excluded.title, detail=excluded.detail, last_seen=excluded.last_seen,
                    recovered_at=NULL""",
                    (
                        alert_id,
                        alert["severity"],
                        alert["title"],
                        alert.get("detail"),
                        first_seen,
                        now,
                    ),
                )
                if event == "opened":
                    self.conn.execute(
                        "INSERT INTO alert_events(alert_id, ts, event, detail) VALUES (?, ?, ?, ?)",
                        (alert_id, now, event, alert.get("detail")),
                    )
            if active_ids:
                placeholders = ",".join("?" for _ in active_ids)
                self.conn.execute(
                    f"UPDATE alerts SET recovered_at=? WHERE recovered_at IS NULL AND id NOT IN ({placeholders})",
                    (now, *active_ids),
                )
            else:
                self.conn.execute(
                    "UPDATE alerts SET recovered_at=? WHERE recovered_at IS NULL", (now,)
                )
            recovered = previous_active - active_ids
            for alert_id in recovered:
                self.conn.execute(
                    "INSERT INTO alert_events(alert_id, ts, event, detail) VALUES (?, ?, ?, ?)",
                    (alert_id, now, "recovered", None),
                )
            self.conn.commit()

    def list_alerts(self, active_only: bool = False) -> List[Dict[str, Any]]:
        query = "SELECT * FROM alerts"
        params: tuple = ()
        if active_only:
            query += " WHERE recovered_at IS NULL"
        query += " ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, last_seen DESC"
        with self._lock:
            rows = self.conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def list_alert_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT alert_id, ts, event, detail FROM alert_events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def audit(self, actor: str, action: str, detail: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO audit_logs(ts, actor, action, detail) VALUES (?, ?, ?, ?)",
                (utc_now(), actor, action, json.dumps(detail or {}, ensure_ascii=False)),
            )
            self.conn.commit()

