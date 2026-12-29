"""Electricity cost estimates derived from CPU Package RAPL only."""

from __future__ import annotations

from datetime import date, datetime, time, timezone, timedelta
from typing import Any, Dict, Iterable, Optional, Tuple


DEFAULT_PRICE_CNY_PER_KWH = 0.60
HOURS_PER_YEAR = 24.0 * 365.0
SECONDS_PER_DAY = 24.0 * 60.0 * 60.0
MIN_ANNUALIZATION_SECONDS = 5.0 * 60.0
SHANGHAI_TARIFF = {
    "id": "shanghai_residential_time_of_use",
    "name": "上海市居民一户一表分时电价",
    "timezone": "Asia/Shanghai",
    "periods": [
        {"label": "peak", "name": "峰", "start": "06:00", "end": "22:00", "prices": [0.617, 0.677, 0.977]},
        {"label": "valley", "name": "谷", "start": "22:00", "end": "06:00", "prices": [0.307, 0.337, 0.487]},
    ],
    "tiers": [
        {"tier": 1, "name": "第一档", "annual_kwh": "0-3120", "capacity_kwh": 3120.0},
        {"tier": 2, "name": "第二档", "annual_kwh": "3120-4800", "capacity_kwh": 1680.0},
        {"tier": 3, "name": "第三档", "annual_kwh": ">4800", "capacity_kwh": None},
    ],
}


def normalize_price(value: Any, default: float = DEFAULT_PRICE_CNY_PER_KWH) -> float:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return float(default)
    if price <= 0 or price > 1000:
        return float(default)
    return round(price, 4)


def normalize_tier(value: Any, default: int = 1) -> int:
    try:
        tier = int(value)
    except (TypeError, ValueError):
        return default
    return tier if tier in (1, 2, 3) else default


def shanghai_tariff(tier: Any = 1) -> Dict[str, Any]:
    selected = normalize_tier(tier)
    result = dict(SHANGHAI_TARIFF)
    result["tier"] = selected
    result["tier_name"] = SHANGHAI_TARIFF["tiers"][selected - 1]["name"]
    return result


def _local_time(value: Any) -> time:
    if isinstance(value, datetime):
        current = value
    else:
        text = str(value or "")
        try:
            current = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            current = datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        current = current.astimezone(ZoneInfo("Asia/Shanghai"))
    except (ImportError, KeyError):
        current = current.astimezone(timezone(timedelta(hours=8)))
    return current.time()


def tariff_band(value: Any, tariff: Optional[Dict[str, Any]] = None) -> Tuple[str, str, float]:
    config = tariff or shanghai_tariff(1)
    local = _local_time(value)
    minutes = local.hour * 60 + local.minute
    for period in config.get("periods", []):
        start_hour, start_minute = (int(part) for part in period["start"].split(":"))
        end_hour, end_minute = (int(part) for part in period["end"].split(":"))
        start = start_hour * 60 + start_minute
        end = end_hour * 60 + end_minute
        matches = start <= minutes < end if start < end else minutes >= start or minutes < end
        if matches:
            tier = normalize_tier(config.get("tier", 1))
            return period["label"], period["name"], float(period["prices"][tier - 1])
    return "flat", "平", normalize_price(config.get("flat_price"), DEFAULT_PRICE_CNY_PER_KWH)


def _records_cost(records: Iterable[Tuple[str, float]], tariff: Dict[str, Any]) -> Dict[str, Any]:
    bands: Dict[str, Dict[str, Any]] = {}
    for timestamp, joules in records:
        label, name, price = tariff_band(timestamp, tariff)
        item = bands.setdefault(label, {"label": label, "name": name, "price_cny_per_kwh": price, "joules": 0.0})
        item["joules"] += float(joules or 0.0)
    total_kwh = 0.0
    total_cost = 0.0
    for item in bands.values():
        item["kwh"] = item["joules"] / 3600000.0
        item["cost_cny"] = item["kwh"] * item["price_cny_per_kwh"]
        total_kwh += item["kwh"]
        total_cost += item["cost_cny"]
    return {"bands": bands, "package_kwh": total_kwh if bands else None, "package_cost_cny": total_cost if bands else None}


def parse_period(start: Optional[str], end: Optional[str]) -> Tuple[str, str]:
    today = date.today().isoformat()
    start_value = str(start or today)
    end_value = str(end or start_value)
    try:
        start_date = date.fromisoformat(start_value)
        end_date = date.fromisoformat(end_value)
    except ValueError as exc:
        raise ValueError("日期必须使用 YYYY-MM-DD 格式") from exc
    if end_date < start_date:
        raise ValueError("结束日期不能早于开始日期")
    if (end_date - start_date).days > 3660:
        raise ValueError("查询范围不能超过 10 年")
    return start_date.isoformat(), end_date.isoformat()


def _package_energy(summary: Dict[str, Any]) -> Optional[float]:
    package = (summary.get("domains") or {}).get("package")
    if not isinstance(package, dict) or package.get("kwh") is None:
        return None
    return float(package["kwh"])


def _parse_timestamp(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _period_annual_hours(period: Dict[str, Any]) -> float:
    start_hour, start_minute = (int(part) for part in period["start"].split(":"))
    end_hour, end_minute = (int(part) for part in period["end"].split(":"))
    start_minutes = start_hour * 60 + start_minute
    end_minutes = end_hour * 60 + end_minute
    duration_minutes = (end_minutes - start_minutes) if end_minutes > start_minutes else (24 * 60 - start_minutes + end_minutes)
    return duration_minutes / 60.0 * 365.0


def _tou_annualized_breakdown(
    tariff: Dict[str, Any],
    band_stats: Dict[str, Dict[str, float]],
    fallback_watts: float,
    fallback_basis: str = "overall_avg",
    min_band_seconds: float = 60.0,
) -> Dict[str, Any]:
    selected_tier = normalize_tier(tariff.get("tier", 1))
    periods = tariff.get("periods") or []
    bands: Dict[str, Dict[str, Any]] = {}
    total_kwh = 0.0
    unobserved_fallback = False
    for period in periods:
        label = str(period.get("label") or "")
        annual_hours = _period_annual_hours(period)
        stat = band_stats.get(label) or {}
        observed_seconds = float(stat.get("seconds") or 0.0)
        observed_joules = float(stat.get("joules") or 0.0)
        if observed_seconds >= min_band_seconds:
            band_watts = observed_joules / observed_seconds
            watts_basis = "observed"
        else:
            band_watts = float(fallback_watts)
            watts_basis = fallback_basis
            unobserved_fallback = True
        annual_kwh = band_watts * annual_hours / 1000.0
        total_kwh += annual_kwh
        bands[label] = {
            "label": label,
            "name": period.get("name") or label,
            "start": period.get("start"),
            "end": period.get("end"),
            "annual_hours": annual_hours,
            "observed_hours": observed_seconds / 3600.0,
            "average_watts": band_watts,
            "watts_basis": watts_basis,
            "annual_kwh": annual_kwh,
            "price_cny_per_kwh": float(period["prices"][selected_tier - 1]),
        }
    tier_defs = list(tariff.get("tiers") or [])
    tiers: list[Dict[str, Any]] = []
    for start_idx, tier_info in enumerate(tier_defs):
        tier_num = normalize_tier(tier_info.get("tier", start_idx + 1))
        remaining_kwh = total_kwh
        tier_cost = 0.0
        period_costs: Dict[str, float] = {str(p.get("label") or ""): 0.0 for p in periods}
        period_prices: Dict[str, float] = {
            str(p.get("label") or ""): float(p["prices"][tier_num - 1]) for p in periods
        }
        slices: list[Dict[str, Any]] = []
        cursor = start_idx
        while remaining_kwh > 1e-9 and cursor < len(tier_defs):
            cur_info = tier_defs[cursor]
            cur_tier = normalize_tier(cur_info.get("tier", cursor + 1))
            raw_cap = cur_info.get("capacity_kwh")
            cap = float(raw_cap) if raw_cap is not None and cursor < len(tier_defs) - 1 else None
            slice_kwh = remaining_kwh if cap is None else min(remaining_kwh, cap)
            fraction = (slice_kwh / total_kwh) if total_kwh > 0 else 0.0
            slice_cost = 0.0
            for period in periods:
                label = str(period.get("label") or "")
                price = float(period["prices"][cur_tier - 1])
                cost = bands[label]["annual_kwh"] * fraction * price
                period_costs[label] += cost
                slice_cost += cost
            slices.append({
                "tier": cur_tier,
                "name": cur_info.get("name") or f"第{cur_tier}档",
                "kwh": slice_kwh,
                "cny": slice_cost,
            })
            tier_cost += slice_cost
            remaining_kwh -= slice_kwh
            cursor += 1
        tiers.append({
            "tier": tier_num,
            "name": tier_info.get("name") or f"第{tier_num}档",
            "annual_kwh_range": tier_info.get("annual_kwh"),
            "prices": period_prices,
            "costs": period_costs,
            "cny": tier_cost,
            "selected": tier_num == selected_tier,
            "crossed_tier": len(slices) > 1,
            "slices": slices,
        })
    selected_entry = next((item for item in tiers if item["selected"]), tiers[0] if tiers else None)
    return {
        "package_kwh": total_kwh,
        "cny": selected_entry["cny"] if selected_entry is not None else None,
        "bands": bands,
        "tiers": tiers,
        "unobserved_band_fallback": unobserved_fallback,
    }


def _rolling_package_stats(
    records: Iterable[Tuple[str, float, Optional[float]]],
    tariff: Optional[Dict[str, Any]],
    now: Optional[datetime] = None,
    window_hours: float = 24.0,
) -> Optional[Dict[str, Any]]:
    """Summarize valid Package intervals in a rolling window.

    ``energy_records`` stores interval Joules and Watts.  Joules / Watts
    recovers the measured interval duration, so annualization uses actual
    sampled time.  When a time-of-use tariff is active, each period (peak /
    valley) is extrapolated using its true annual schedule hours (5840h /
    2920h for Shanghai) rather than scaling observed cost linearly.
    """
    end = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    cutoff = end - timedelta(hours=float(window_hours))
    selected: list[Tuple[str, float, float]] = []
    for record in records:
        if len(record) < 2:
            continue
        timestamp = _parse_timestamp(record[0])
        if timestamp is None or timestamp < cutoff or timestamp > end + timedelta(minutes=1):
            continue
        try:
            joules = float(record[1])
        except (TypeError, ValueError):
            continue
        watts: Optional[float] = None
        if len(record) > 2 and record[2] is not None:
            try:
                watts = float(record[2])
            except (TypeError, ValueError):
                watts = None
        if joules < 0:
            continue
        interval_seconds = joules / watts if watts is not None and watts > 0 else None
        if interval_seconds is None or interval_seconds <= 0 or interval_seconds > 60:
            continue
        selected.append((timestamp.isoformat(), joules, interval_seconds))
    if not selected:
        return None
    total_joules = sum(item[1] for item in selected)
    observed_seconds = sum(item[2] for item in selected)
    if observed_seconds < MIN_ANNUALIZATION_SECONDS:
        return None
    average_watts = total_joules / observed_seconds
    records_for_cost = [(item[0], item[1]) for item in selected]
    tariff_result = _records_cost(records_for_cost, tariff) if tariff is not None else None
    package_kwh = total_joules / 3600000.0
    if tariff_result is not None and tariff_result["package_kwh"] is not None:
        observed_cost = float(tariff_result["package_cost_cny"])
    else:
        observed_cost = None
    observed_hours = observed_seconds / 3600.0
    if tariff is not None:
        band_stats: Dict[str, Dict[str, float]] = {}
        for ts, joules, seconds in selected:
            label, _name, _price = tariff_band(ts, tariff)
            entry = band_stats.setdefault(label, {"joules": 0.0, "seconds": 0.0})
            entry["joules"] += joules
            entry["seconds"] += seconds
        tou = _tou_annualized_breakdown(tariff, band_stats, average_watts, fallback_basis="overall_avg")
        annual_kwh = tou["package_kwh"]
        annual_cost = tou["cny"]
        method = "tou_weighted"
        bands = tou["bands"]
        tiers = tou["tiers"]
        unobserved_fallback = tou["unobserved_band_fallback"]
    else:
        annual_kwh = package_kwh * HOURS_PER_YEAR / observed_hours
        annual_cost = None
        method = "flat_linear"
        bands = {}
        tiers = []
        unobserved_fallback = False
    return {
        "package_kwh": annual_kwh,
        "cny": annual_cost,
        "average_watts": average_watts,
        "window_hours": float(window_hours),
        "observed_hours": observed_hours,
        "coverage_ratio": min(1.0, observed_seconds / (window_hours * 3600.0)),
        "sample_count": len(selected),
        "window_start": selected[0][0],
        "window_end": selected[-1][0],
        "observed_package_kwh": package_kwh,
        "observed_cost_cny": observed_cost,
        "method": method,
        "bands": bands,
        "tiers": tiers,
        "unobserved_band_fallback": unobserved_fallback,
    }


def period_cost(summary: Dict[str, Any], price_cny_per_kwh: float, start: str, end: str, records: Optional[Iterable[Tuple[str, float]]] = None, tariff: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    price = normalize_price(price_cny_per_kwh)
    package_kwh = _package_energy(summary)
    tariff_result = _records_cost(records, tariff) if tariff is not None and records is not None else None
    if tariff_result is not None and tariff_result["package_kwh"] is not None:
        package_kwh = tariff_result["package_kwh"]
        package_cost = tariff_result["package_cost_cny"]
    else:
        package_cost = package_kwh * price if package_kwh is not None else None
    return {
        "available": package_kwh is not None,
        "start": start,
        "end": end,
        "price_cny_per_kwh": price if tariff is None else None,
        "package_kwh": package_kwh,
        "package_cost_cny": package_cost,
        "domains": summary.get("domains", {}),
        "tariff": tariff,
        "bands": tariff_result["bands"] if tariff_result is not None else {},
        "semantics": "电费只按 CPU Package 能耗估算；Cores、GPU、DRAM、PSys 分开显示，不能相加为插座电费。",
    }


def current_cost(
    power: Dict[str, Any],
    daily: Dict[str, Any],
    price_cny_per_kwh: float,
    daily_tariff: Optional[Dict[str, Any]] = None,
    recent_records: Optional[Iterable[Tuple[str, float, Optional[float]]]] = None,
) -> Dict[str, Any]:
    price = normalize_price(price_cny_per_kwh)
    watts = power.get("package_watts")
    current_available = watts is not None
    current_watts = float(watts) if current_available else None
    current_kwh_per_day = current_watts * 24.0 / 1000.0 if current_watts is not None else None
    daily_kwh = _package_energy(daily)
    tariff_result = daily_tariff
    tariff = tariff_result.get("tariff") if isinstance(tariff_result, dict) else None
    current_band = tariff_band(datetime.now(timezone.utc), tariff) if tariff is not None else ("flat", "平", price)
    current_rate = current_band[2]
    daily_cost = tariff_result.get("package_cost_cny") if tariff_result is not None else (daily_kwh * price if daily_kwh is not None else None)
    rolling = _rolling_package_stats(recent_records or [], tariff) if recent_records is not None else None
    if rolling is not None:
        annual_kwh = rolling["package_kwh"]
        annual_cost = rolling["cny"] if rolling["cny"] is not None else annual_kwh * (current_rate if tariff is not None else price)
        annual_basis = "rolling_24h"
        annual_method = rolling.get("method")
        annual_bands = rolling.get("bands") or {}
        annual_tiers = rolling.get("tiers") or []
        unobserved_fallback = bool(rolling.get("unobserved_band_fallback"))
    elif current_kwh_per_day is not None:
        # This fallback is only used before enough historical intervals exist.
        # When a TOU tariff is active, split by peak/valley annual hours (5840h / 2920h).
        if tariff is not None and current_watts is not None:
            tou = _tou_annualized_breakdown(tariff, {}, current_watts, fallback_basis="current_package_watts")
            annual_kwh = tou["package_kwh"]
            annual_cost = tou["cny"]
            annual_method = "tou_weighted_current_watts"
            annual_bands = tou["bands"]
            annual_tiers = tou["tiers"]
            unobserved_fallback = True
        else:
            annual_kwh = current_kwh_per_day * 365.0
            annual_cost = annual_kwh * (current_rate if tariff is not None else price)
            annual_method = "flat_linear"
            annual_bands = {}
            annual_tiers = []
            unobserved_fallback = False
        annual_basis = "current_package_watts"
    else:
        annual_kwh = None
        annual_cost = None
        annual_basis = None
        annual_method = None
        annual_bands = {}
        annual_tiers = []
        unobserved_fallback = False
    return {
        "price_cny_per_kwh": price if tariff is None else None,
        "current_rate_cny_per_kwh": current_rate,
        "current_band": {"label": current_band[0], "name": current_band[1]},
        "price_source": "上海居民分时电价（第一/二/三档可配置）" if tariff is not None else "HOMENAS_ELECTRICITY_PRICE_CNY_PER_KWH 或默认 0.60",
        "current": {
            "available": current_available,
            "package_watts": current_watts,
            "cny_per_hour": current_watts / 1000.0 * current_rate if current_watts is not None else None,
            "kwh_per_day": current_kwh_per_day,
            "cny_per_day": current_kwh_per_day * current_rate if current_kwh_per_day is not None else None,
            "kwh_per_year": current_watts * HOURS_PER_YEAR / 1000.0 if current_watts is not None else None,
            "cny_per_year": current_watts * HOURS_PER_YEAR / 1000.0 * current_rate if current_watts is not None else None,
        },
        "daily": {
            "available": daily_kwh is not None,
            "package_kwh": daily_kwh,
            "cny": daily_cost,
            "day": daily.get("day"),
        },
        "annualized": {
            "available": annual_kwh is not None,
            "basis": annual_basis,
            "method": annual_method,
            "package_kwh": annual_kwh,
            "cny": annual_cost,
            "window_hours": rolling.get("window_hours") if rolling is not None else None,
            "observed_hours": rolling.get("observed_hours") if rolling is not None else None,
            "coverage_ratio": rolling.get("coverage_ratio") if rolling is not None else None,
            "average_watts": rolling.get("average_watts") if rolling is not None else current_watts,
            "sample_count": rolling.get("sample_count") if rolling is not None else None,
            "window_start": rolling.get("window_start") if rolling is not None else None,
            "window_end": rolling.get("window_end") if rolling is not None else None,
            "observed_package_kwh": rolling.get("observed_package_kwh") if rolling is not None else None,
            "observed_cost_cny": rolling.get("observed_cost_cny") if rolling is not None else None,
            "bands": annual_bands,
            "tiers": annual_tiers,
            "unobserved_band_fallback": unobserved_fallback,
        },
        "tariff": tariff,
        "semantics": "电费只按 CPU Package 能耗估算；年化按上海分时结构（峰 5840h + 谷 2920h）外推并给出三档边际对比，缺时段样本时用总体平均功率补齐；不代表整机插座电费。",
    }
