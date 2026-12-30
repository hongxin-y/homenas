from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .config import COLLECT_INTERVAL_SECONDS, ELECTRICITY_PRICE_CNY_PER_KWH, ELECTRICITY_TARIFF_TIER
from .db import Database
from .integrations import MihomoTrafficTracker
from .metrics import CollectorState, collect_snapshot
from .power import PerfRAPLCollector
from .power_cost import current_cost, period_cost, shanghai_tariff


COST_CACHE_SECONDS = 30.0


async def _to_thread(func, *args):
    """Small asyncio.to_thread equivalent for Python 3.8."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: func(*args))


def metric_samples(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    system = snapshot["system"]
    memory = system["memory"]
    network = snapshot["network"]
    samples: List[Dict[str, Any]] = [
        {"metric": "cpu.percent", "value": system["cpu_percent"], "unit": "%", "source": "psutil", "ts": snapshot["timestamp"]},
        {"metric": "memory.percent", "value": memory["percent"], "unit": "%", "source": "psutil", "ts": snapshot["timestamp"]},
    ]
    if system.get("temperature_c") is not None:
        samples.append({"metric": "temperature.cpu", "value": system["temperature_c"], "unit": "°C", "source": "psutil", "ts": snapshot["timestamp"]})
    if network.get("physical_rx_bytes_per_second") is not None:
        samples.append({"metric": "network.rx", "value": network["physical_rx_bytes_per_second"], "unit": "bytes/s", "source": "psutil", "ts": snapshot["timestamp"]})
    if network.get("physical_tx_bytes_per_second") is not None:
        samples.append({"metric": "network.tx", "value": network["physical_tx_bytes_per_second"], "unit": "bytes/s", "source": "psutil", "ts": snapshot["timestamp"]})
    power = snapshot.get("power") or {}
    if power.get("package_watts") is not None:
        samples.append({"metric": "power.package", "value": power["package_watts"], "unit": "W", "source": power.get("source"), "ts": snapshot["timestamp"]})
    for domain, item in (power.get("domains") or {}).items():
        if item.get("watts") is not None:
            samples.append({"metric": f"power.{domain}", "value": item["watts"], "unit": "W", "source": item.get("source") or power.get("source"), "ts": snapshot["timestamp"]})
    return samples


class Collector:
    def __init__(self, db: Database):
        self.db = db
        self.state = CollectorState()
        self.latest: Optional[Dict[str, Any]] = None
        self._stop = asyncio.Event()
        self.power_collector = PerfRAPLCollector()
        self.mihomo_traffic_tracker = MihomoTrafficTracker()
        self._cost_inputs: Optional[Dict[str, Any]] = None
        self._cost_inputs_at = 0.0

    async def start(self) -> Dict[str, Any]:
        await _to_thread(self.power_collector.ensure_running)
        return await self.collect_once()

    async def collect_once(self) -> Dict[str, Any]:
        await _to_thread(self.power_collector.ensure_running)
        perf_power = await _to_thread(self.power_collector.snapshot)
        power_override = perf_power if self.power_collector.enabled else None
        snapshot = await _to_thread(collect_snapshot, self.state, power_override, self.mihomo_traffic_tracker)
        mihomo = snapshot.get("vpn", {}).get("mihomo", {})
        live_traffic = mihomo.get("traffic") if isinstance(mihomo.get("traffic"), dict) else {}
        sample_records = live_traffic.pop("_sample_records", []) if isinstance(live_traffic, dict) else []
        await _to_thread(self.db.add_mihomo_traffic_samples, sample_records)
        traffic_summary = await _to_thread(self.db.mihomo_traffic_summary)
        mihomo["traffic"] = {
            **traffic_summary,
            "available": bool(live_traffic.get("available") or traffic_summary.get("available")),
            "history_available": bool(traffic_summary.get("available")),
            "live_available": live_traffic.get("available"),
            "connection_count": live_traffic.get("connection_count"),
            "sample_count": live_traffic.get("sample_count"),
            "tracked_since": live_traffic.get("tracked_since"),
            "interval_upload_bytes": live_traffic.get("interval_upload_bytes"),
            "interval_download_bytes": live_traffic.get("interval_download_bytes"),
            "controller_total_upload_bytes": live_traffic.get("controller_total_upload_bytes"),
            "controller_total_download_bytes": live_traffic.get("controller_total_download_bytes"),
            "reason": live_traffic.get("reason") if live_traffic.get("available") is False else None,
        }
        energy_samples = await _to_thread(self.power_collector.drain_samples)
        await _to_thread(self.db.add_energy_samples, energy_samples)
        await _to_thread(self.db.add_metric_samples, metric_samples(snapshot))
        await _to_thread(self.db.write_alerts, snapshot["alerts"])
        today = datetime.now().astimezone().date().isoformat()
        cached = self._cost_inputs
        if cached is None or cached["day"] != today or time.monotonic() - self._cost_inputs_at >= COST_CACHE_SECONDS:
            # Daily/rolling energy aggregates scan up to a day of rows; refreshing
            # them every 5 s only adds lock contention, so reuse them for 30 s.
            daily = await _to_thread(self.db.energy_summary)
            tariff = shanghai_tariff(ELECTRICITY_TARIFF_TIER)
            daily_records = await _to_thread(self.db.energy_records_for_period, daily["day"], daily["day"])
            daily_tariff = period_cost(
                daily,
                ELECTRICITY_PRICE_CNY_PER_KWH,
                daily["day"],
                daily["day"],
                daily_records,
                tariff,
            )
            recent_records = await _to_thread(
                self.db.energy_records_since,
                (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(),
            )
            cached = {"day": today, "daily": daily, "daily_tariff": daily_tariff, "recent": recent_records}
            self._cost_inputs = cached
            self._cost_inputs_at = time.monotonic()
        daily = cached["daily"]
        snapshot["power"]["daily"] = daily
        snapshot["power"]["cost"] = current_cost(
            snapshot["power"],
            daily,
            ELECTRICITY_PRICE_CNY_PER_KWH,
            cached["daily_tariff"],
            cached["recent"],
        )
        self.latest = snapshot
        return snapshot

    async def run(self) -> None:
        await self.start()
        while not self._stop.is_set():
            try:
                await self.collect_once()
            except Exception as exc:  # keep dashboard alive when one sensor fails
                self.latest = {
                    "timestamp": None,
                    "collector_error": str(exc),
                    "alerts": [{"id": "collector-error", "severity": "critical", "title": "采集器异常", "detail": str(exc)}],
                }
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=COLLECT_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop.set()
        await _to_thread(self.power_collector.stop)

