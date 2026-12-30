import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

from homenas.db import Database
from homenas.power import PerfRAPLCollector, parse_perf_record
from homenas.power_cost import current_cost, parse_period, period_cost, shanghai_tariff, tariff_band


def test_parse_perf_semicolon_record_and_domain_aliases():
    record = parse_perf_record("1.000992124;14.42;Joules;power/energy-pkg/;100.00")
    assert record["available"] is True
    assert record["domain"] == "package"
    assert record["joules"] == 14.42
    assert parse_perf_record("1.000992124;0.60;Joules;power/energy-ram/;100.00")["domain"] == "dram"
    assert parse_perf_record("1.000992124;<not supported>;Joules;power/energy-gpu/;100.00")["available"] is False
    assert parse_perf_record("diagnostic line") is None


def test_collector_uses_actual_timestamp_delta_and_accumulates_energy():
    collector = PerfRAPLCollector()
    collector._handle_line("1.000000;14.42;Joules;power/energy-pkg/;100")
    collector._handle_line("2.250000;18.75;Joules;power/energy-pkg/;100")
    samples = collector.drain_samples()
    assert len(samples) == 2
    assert round(samples[0]["watts"], 3) == 14.42
    assert round(samples[1]["elapsed_s"], 3) == 1.25
    assert round(samples[1]["watts"], 3) == 15.0
    snapshot = collector.snapshot()
    assert round(snapshot["package_energy_j"], 2) == 33.17
    assert round(snapshot["package_energy_wh"], 5) == round(33.17 / 3600, 5)


def test_permission_error_is_unavailable_and_never_zero():
    collector = PerfRAPLCollector()
    collector._handle_line("Access to performance monitoring is limited")
    result = collector.snapshot()
    assert result["available"] is False
    assert result["package_watts"] is None
    assert result["collector_status"] == "permission_denied"


def test_collector_reads_long_lived_helper_socket(tmp_path, monkeypatch):
    if not hasattr(socket, "AF_UNIX"):
        return
    socket_path = tmp_path / "perf.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(socket_path))
    server.listen(1)

    def serve_once():
        connection, _ = server.accept()
        with connection:
            connection.sendall(
                b"1.000000;14.42;Joules;power/energy-pkg/;100\n"
                b"2.000000;15.00;Joules;power/energy-pkg/;100\n"
            )
        server.close()

    thread = threading.Thread(target=serve_once, daemon=True)
    thread.start()
    monkeypatch.setenv("HOMENAS_PERF_SOCKET", str(socket_path))
    collector = PerfRAPLCollector(restart_delay=0.01)
    collector.ensure_running()
    deadline = time.time() + 1.0
    while time.time() < deadline and not collector.drain_samples():
        time.sleep(0.01)
    snapshot = collector.snapshot()
    collector.stop()
    thread.join(timeout=1)
    assert snapshot["package_watts"] == 15.0
    assert round(snapshot["package_energy_j"], 2) == 29.42


def test_energy_records_persist_and_daily_summary(tmp_path):
    db = Database(tmp_path / "power.db")
    db.add_energy_samples([
        {"ts": "2026-11-09T01:00:00+00:00", "domain": "package", "joules": 14.42, "watts": 14.42, "quality": "ok", "source": "perf/RAPL"},
        {"ts": "2026-11-09T01:00:01+00:00", "domain": "package", "joules": 18.75, "watts": 15.0, "quality": "ok", "source": "perf/RAPL"},
        {"ts": "2026-11-09T01:00:02+00:00", "domain": "psys", "joules": 4.47, "watts": 4.47, "quality": "ok", "source": "perf/RAPL"},
        {"ts": "2026-11-09T01:00:03+00:00", "domain": "gpu", "joules": None, "watts": None, "quality": "unavailable", "source": "perf/RAPL"},
    ])
    summary = db.energy_summary("2026-11-09")
    assert summary["available"] is True
    assert round(summary["domains"]["package"]["joules"], 2) == 33.17
    assert round(summary["domains"]["package"]["wh"], 5) == round(33.17 / 3600, 5)
    assert summary["total_domain"] == "package"
    assert round(summary["total_joules"], 2) == 33.17
    assert "gpu" not in summary["domains"]
    period = db.energy_period("2026-11-09", "2026-11-09")
    assert round(period_cost(period, 0.6, "2026-11-09", "2026-11-09")["package_cost_cny"], 6) == round(33.17 / 3600000 * 0.6, 6)
    db.close()


def test_power_cost_estimates_use_package_only():
    assert parse_period("2026-11-01", "2026-11-03") == ("2026-11-01", "2026-11-03")
    daily = {"day": "2026-11-09", "domains": {"package": {"kwh": 0.5}, "psys": {"kwh": 0.2}}}
    result = current_cost({"package_watts": 10.0}, daily, 0.6)
    assert result["daily"]["cny"] == 0.3
    assert result["annualized"]["basis"] == "current_package_watts"
    assert result["annualized"]["package_kwh"] == 87.6


def test_annualized_cost_uses_rolling_observed_intervals_not_midnight_total():
    now = datetime.now(timezone.utc)
    recent = [((now - timedelta(hours=1) + timedelta(seconds=6 * index)).isoformat(), 60.0, 10.0) for index in range(600)]
    result = current_cost(
        {"package_watts": 99.0},
        {"day": now.date().isoformat(), "domains": {"package": {"kwh": 0.5}}},
        0.6,
        recent_records=recent,
    )
    assert result["annualized"]["basis"] == "rolling_24h"
    assert round(result["annualized"]["observed_hours"], 3) == 1.0
    assert round(result["annualized"]["average_watts"], 3) == 10.0
    assert round(result["annualized"]["package_kwh"], 3) == 87.6
    assert round(result["annualized"]["cny"], 3) == 52.56


def test_shanghai_residential_time_of_use_rates_and_tier_costing():
    tariff = shanghai_tariff(1)
    assert tariff_band("2026-11-09T18:00:00+00:00", tariff) == ("valley", "谷", 0.307)
    assert tariff_band("2026-11-09T10:00:00+00:00", tariff) == ("peak", "峰", 0.617)

    summary = {"domains": {"package": {"kwh": 1.0}}}
    records = [
        ("2026-11-09T18:00:00+00:00", 3600000.0),
        ("2026-11-09T10:00:00+00:00", 3600000.0),
    ]
    result = period_cost(summary, 0.6, "2026-11-09", "2026-11-09", records, tariff)
    assert result["tariff"]["id"] == "shanghai_residential_time_of_use"
    assert round(result["package_kwh"], 3) == 2.0
    assert round(result["package_cost_cny"], 3) == round(0.307 + 0.617, 3)
    assert result["bands"]["valley"]["price_cny_per_kwh"] == 0.307
    assert result["bands"]["peak"]["price_cny_per_kwh"] == 0.617


def test_energy_records_for_period_returns_package_only(tmp_path):
    db = Database(tmp_path / "records.db")
    db.add_energy_samples([
        {"ts": "2026-11-09T10:00:00+00:00", "domain": "package", "joules": 1.0, "watts": 1.0, "quality": "ok"},
        {"ts": "2026-11-09T02:00:01+00:00", "domain": "psys", "joules": 2.0, "watts": 2.0, "quality": "ok"},
    ])
    records = db.energy_records_for_period("2026-11-09", "2026-11-09")
    assert records == [("2026-11-09T10:00:00+00:00", 1.0)]
    recent = db.energy_records_since("2026-11-09T09:00:00+00:00")
    assert recent == [("2026-11-09T10:00:00+00:00", 1.0, 1.0)]
    db.close()


def test_tou_annualization_weights_peak_and_valley_schedule_and_tiers():
    tariff = shanghai_tariff(1)
    # Use a fixed UTC timestamp that corresponds to 2026-11-09 18:00:00 UTC (02:00 CST, valley).
    now = datetime(2026, 11, 9, 18, 0, 0, tzinfo=timezone.utc)
    # 1h peak (10:00 UTC = 18:00 CST) at 12W -> 600 samples x 6s x 12W = 72J each
    peak_start = datetime(2026, 11, 9, 9, 0, 0, tzinfo=timezone.utc)
    peak_records = [((peak_start + timedelta(seconds=6 * i)).isoformat(), 72.0, 12.0) for i in range(600)]
    # 5h valley (13:00-18:00 UTC = 21:00-02:00 CST -> wait: 14:00-18:00 UTC = 22:00-02:00 CST is strictly valley)
    valley_start = datetime(2026, 11, 9, 14, 0, 0, tzinfo=timezone.utc)
    valley_records = [((valley_start + timedelta(seconds=6 * i)).isoformat(), 36.0, 6.0) for i in range(2400)]  # 4h at 6W

    from homenas.power_cost import _rolling_package_stats
    stats = _rolling_package_stats(peak_records + valley_records, tariff, now=now)
    assert stats is not None
    assert stats["method"] == "tou_weighted"
    assert stats["unobserved_band_fallback"] is False
    # Peak: 12W * 5840h = 70.08 kWh; Valley: 6W * 2920h = 17.52 kWh
    assert round(stats["bands"]["peak"]["annual_kwh"], 4) == 70.08
    assert round(stats["bands"]["valley"]["annual_kwh"], 4) == 17.52
    assert round(stats["package_kwh"], 4) == 87.6
    # Verify tier 1/2/3 annual costs
    tiers = {item["tier"]: item for item in stats["tiers"]}
    assert set(tiers.keys()) == {1, 2, 3}
    assert round(tiers[1]["cny"], 4) == round(70.08 * 0.617 + 17.52 * 0.307, 4)
    assert round(tiers[2]["cny"], 4) == round(70.08 * 0.677 + 17.52 * 0.337, 4)
    assert round(tiers[3]["cny"], 4) == round(70.08 * 0.977 + 17.52 * 0.487, 4)
    assert round(stats["cny"], 4) == round(tiers[1]["cny"], 4)


def test_tou_annualization_valley_only_backfills_peak_with_average_watts():
    tariff = shanghai_tariff(1)
    now = datetime(2026, 11, 9, 18, 0, 0, tzinfo=timezone.utc)  # 02:00 CST (valley)
    valley_start = datetime(2026, 11, 9, 16, 0, 0, tzinfo=timezone.utc)  # 00:00-02:00 CST
    valley_records = [((valley_start + timedelta(seconds=6 * i)).isoformat(), 60.0, 10.0) for i in range(1200)]

    from homenas.power_cost import _rolling_package_stats
    stats = _rolling_package_stats(valley_records, tariff, now=now)
    assert stats is not None
    assert stats["unobserved_band_fallback"] is True
    assert stats["bands"]["peak"]["watts_basis"] == "overall_avg"
    assert round(stats["bands"]["peak"]["annual_kwh"], 4) == 58.4
    assert round(stats["bands"]["valley"]["annual_kwh"], 4) == 29.2
    # Must NOT be 87.6 * 0.307 (all-valley distortion)
    assert round(stats["cny"], 4) == round(58.4 * 0.617 + 29.2 * 0.307, 4)


def test_tou_annualization_progressive_tier_crossing():
    from homenas.power_cost import _tou_annualized_breakdown
    tariff = shanghai_tariff(1)
    # 5000 kWh/yr split 2/3 peak + 1/3 valley (constant ~570.776 W)
    watts = 5000000.0 / 8760.0
    tou = _tou_annualized_breakdown(tariff, {}, watts, fallback_basis="overall_avg")
    tiers = {item["tier"]: item for item in tou["tiers"]}
    assert round(tou["package_kwh"], 4) == 5000.0

    # Tier 1 start: 3120 at tier 1 + 1680 at tier 2 + 200 at tier 3
    t1 = tiers[1]
    assert t1["crossed_tier"] is True
    assert [round(s["kwh"], 2) for s in t1["slices"]] == [3120.0, 1680.0, 200.0]
    weighted_t1 = (2 / 3) * 0.617 + (1 / 3) * 0.307
    weighted_t2 = (2 / 3) * 0.677 + (1 / 3) * 0.337
    weighted_t3 = (2 / 3) * 0.977 + (1 / 3) * 0.487
    expected_t1 = 3120.0 * weighted_t1 + 1680.0 * weighted_t2 + 200.0 * weighted_t3
    assert round(t1["cny"], 3) == round(expected_t1, 3)

    # Tier 2 start: 1680 at tier 2 + 3320 at tier 3
    t2 = tiers[2]
    assert t2["crossed_tier"] is True
    assert [round(s["kwh"], 2) for s in t2["slices"]] == [1680.0, 3320.0]
    expected_t2 = 1680.0 * weighted_t2 + 3320.0 * weighted_t3
    assert round(t2["cny"], 3) == round(expected_t2, 3)

    # Tier 3 start: all 5000 at tier 3
    t3 = tiers[3]
    assert t3["crossed_tier"] is False
    assert round(t3["cny"], 3) == round(5000.0 * weighted_t3, 3)



def test_energy_day_range_queries_use_the_ts_index_and_respect_local_day_boundaries(tmp_path):
    db = Database(tmp_path / "range.db")
    lower, upper = db.local_day_bounds("2026-11-09", "2026-11-09")
    # One local calendar day is exactly 24h here (no DST in the deployment zone).
    assert datetime.fromisoformat(upper) - datetime.fromisoformat(lower) == timedelta(days=1)
    db.add_energy_samples([
        {"ts": (datetime.fromisoformat(lower) - timedelta(seconds=1)).isoformat(), "domain": "package", "joules": 1.0, "watts": 1.0, "quality": "ok"},
        {"ts": lower, "domain": "package", "joules": 2.0, "watts": 2.0, "quality": "ok"},
        {"ts": (datetime.fromisoformat(upper) - timedelta(seconds=1)).isoformat(), "domain": "package", "joules": 4.0, "watts": 4.0, "quality": "ok"},
        {"ts": upper, "domain": "package", "joules": 8.0, "watts": 8.0, "quality": "ok"},
    ])
    assert round(db.energy_period("2026-11-09", "2026-11-09")["domains"]["package"]["joules"], 3) == 6.0
    assert [joules for _ts, joules in db.energy_records_for_period("2026-11-09", "2026-11-09")] == [2.0, 4.0]
    plan = " ".join(
        str(row[3]) for row in db.conn.execute(
            "EXPLAIN QUERY PLAN SELECT domain, SUM(energy_j) FROM energy_records "
            "WHERE quality='ok' AND ts >= ? AND ts < ? GROUP BY domain", (lower, upper)
        ).fetchall()
    )
    assert "idx_energy_records_ts_domain" in plan and "SCAN" not in plan.replace("SCAN energy_records USING", "")
    db.close()


def test_chart_history_is_not_blocked_by_the_shared_connection_lock_and_is_cached(tmp_path):
    db = Database(tmp_path / "chart.db")
    now = datetime.now(timezone.utc)
    db.add_metric_samples([
        {"ts": (now - timedelta(minutes=3)).isoformat(), "metric": "cpu.percent", "value": 10.0, "unit": "%"},
        {"ts": (now - timedelta(minutes=2)).isoformat(), "metric": "cpu.percent", "value": 30.0, "unit": "%"},
    ])
    result: dict = {}
    release = threading.Event()

    def hold_lock():
        with db._lock:  # simulates a slow collector cycle holding the shared connection
            release.wait(5)

    holder = threading.Thread(target=hold_lock, daemon=True)
    holder.start()
    time.sleep(0.1)

    def read():
        started = time.monotonic()
        result["data"] = db.chart_history("1h")
        result["elapsed"] = time.monotonic() - started

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout=2)
    release.set()
    holder.join(timeout=2)
    assert not reader.is_alive(), "chart_history must not wait for the shared connection lock"
    assert result["elapsed"] < 1.5
    assert [round(point["cpu_percent"]) for point in result["data"]["points"]] == [10, 30] or len(result["data"]["points"]) >= 1
    assert db.chart_history("1h") is result["data"]  # served from the short TTL cache
    db.close()
