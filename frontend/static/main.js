(function () {
    "use strict";
    const state = {
        authenticated: false,
        page: "overview",
        data: null,
        vpnDraft: null,
        vpnSelections: {},
        vpnRuleSearch: "",
        pingTarget: null,
        pingResult: null,
        mihomoControlResult: null,
        mihomoDraftResult: null,
        powerCostResult: null,
        chartWindow: "5m",
        chartCache: {},
        chartLoading: null,
        chartError: {},
        updatesData: null,
        updatesLoading: false,
        updatesActionResult: null,
        updateJob: null,
        updateConfirmPending: false,
        selectedUpdateTarget: null,
        animateUpdateDetail: false,
        appsData: null,
        appsLoading: false,
    };
    const $ = (id) => document.getElementById(id);
    const esc = (value) => String(value ?? "Unavailable").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] || c));
    const finite = (value) => value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
    const bytes = (value) => {
        if (!finite(value))
            return "Unavailable";
        let n = Number(value);
        const units = ["B", "KiB", "MiB", "GiB", "TiB"];
        let i = 0;
        while (Math.abs(n) >= 1024 && i < units.length - 1) {
            n /= 1024;
            i++;
        }
        return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
    };
    const rate = (value) => finite(value) ? `${bytes(value)}/s` : "Unavailable";
    const energy = (value) => { if (!finite(value))
        return "Unavailable"; let n = Number(value); const units = ["J", "kJ", "MJ", "GJ"]; let i = 0; while (Math.abs(n) >= 1000 && i < units.length - 1) {
        n /= 1000;
        i++;
    } return `${n.toFixed(i ? 2 : 1)} ${units[i]}`; };
    const duration = (seconds) => {
        if (!finite(seconds))
            return "Unavailable";
        const s = Math.max(0, Number(seconds));
        const d = Math.floor(s / 86400);
        const h = Math.floor((s % 86400) / 3600);
        const m = Math.floor((s % 3600) / 60);
        return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
    };
    const percent = (value) => finite(value) ? `${Number(value).toFixed(1)}%` : "Unavailable";
    const fixed = (value, digits = 1) => finite(value) ? Number(value).toFixed(digits) : "Unavailable";
    const money = (value) => finite(value) ? `¥${Number(value).toFixed(2)}` : "Unavailable";
    const display = (value) => typeof value === "object" && value !== null ? JSON.stringify(value) : String(value ?? "Unavailable");
    function formatConfigScalar(value) {
        if (value == null)
            return `<span class="muted">Unavailable</span>`;
        if (typeof value === "boolean")
            return `<span class="cfg-bool ${value ? "on" : "off"}">${value ? "true" : "false"}</span>`;
        if (Array.isArray(value)) {
            if (!value.length)
                return `<span class="muted">空</span>`;
            return `<span class="cfg-chips">${value.map((item) => `<code class="cfg-chip">${esc(display(item))}</code>`).join("")}</span>`;
        }
        if (typeof value === "string")
            return value === "" ? `<span class="muted">未设置</span>` : `<span>${esc(value)}</span>`;
        return `<span>${esc(value)}</span>`;
    }
    function renderMihomoConfig(configObj) {
        const entries = Object.entries(configObj || {});
        if (!entries.length)
            return `<div class="empty">Controller 配置不可用</div>`;
        const scalars = entries.filter(([, value]) => !value || typeof value !== "object" || Array.isArray(value));
        const objects = entries.filter(([, value]) => value && typeof value === "object" && !Array.isArray(value));
        const scalarHtml = scalars.length
            ? `<div class="kv-grid">${scalars.map(([key, value]) => `<div class="mini-stat"><span>${esc(key)}</span><strong>${formatConfigScalar(value)}</strong></div>`).join("")}</div>`
            : "";
        const objectHtml = objects.map(([key, value]) => {
            const subEntries = Object.entries(value);
            const enableBadge = typeof value.enable === "boolean"
                ? `<span class="status-pill ${value.enable ? "ok" : ""}"><i class="status-symbol" aria-hidden="true"></i><span>${value.enable ? "已启用" : "未启用"}</span></span>`
                : "";
            const visibleSub = subEntries.filter(([subKey]) => !(subKey === "enable" && enableBadge));
            const rows = visibleSub.map(([subKey, subVal]) => `<div class="cfg-object-item"><span>${esc(subKey)}</span><strong>${formatConfigScalar(subVal)}</strong></div>`).join("");
            return `<div class="cfg-object-card"><div class="cfg-object-head"><strong>${esc(key)}</strong>${enableBadge}</div><div class="cfg-object-grid">${rows || `<span class="muted">无字段</span>`}</div></div>`;
        }).join("");
        return `${scalarHtml}${objectHtml}`;
    }
    const pill = (status) => {
        const ok = ["healthy", "ok", "available", "detected", "reachable", "online", "enabled"].includes(status);
        const bad = ["critical", "failed", "offline", "unreachable", "invalid-target"].includes(status);
        return `<span class="status-pill ${ok ? "ok" : bad ? "bad" : "warn"}"><i class="status-symbol" aria-hidden="true"></i><span>${esc(status || "unknown")}</span></span>`;
    };
    function setBanner(el, key, className, html) {
        state[key] = { className, html };
        if (el) {
            el.className = className;
            el.innerHTML = html;
        }
    }
    async function api(path, options = {}) {
        const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
        const response = await fetch(path, Object.assign({}, options, { headers, credentials: "same-origin" }));
        if (response.status === 401) {
            logout(false);
            throw new Error("需要登录");
        }
        if (!response.ok)
            throw new Error((await response.json().catch(() => ({ detail: response.statusText }))).detail || response.statusText);
        return response.json();
    }
    function loginView(show) { $("login-view").classList.toggle("hidden", !show); $("dashboard-view").classList.toggle("hidden", show); }
    function logout(callApi) {
        if (callApi)
            fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" }).catch(() => { });
        state.authenticated = false;
        state.data = null;
        state.pingTarget = null;
        state.pingResult = null;
        state.vpnRuleSearch = "";
        state.mihomoControlResult = null;
        state.mihomoDraftResult = null;
        state.powerCostResult = null;
        state.chartWindow = "5m";
        state.chartCache = {};
        state.chartLoading = null;
        state.chartError = {};
        state.updatesData = null;
        state.updatesLoading = false;
        state.updatesActionResult = null;
        state.updateJob = null;
        state.updateConfirmPending = false;
        state.appsData = null;
        state.appsLoading = false;
        loginView(true);
    }
    function metricCard(label, value, foot, color = "") { return `<article class="metric-card"><div class="metric-card-head"><div class="metric-label">${label}</div><span class="metric-spark ${color}" aria-hidden="true"></span></div><div class="metric-value ${color}">${value}</div><div class="metric-foot">${foot}</div></article>`; }
    function meterTile(label, value, foot, color = "", percentValue = null) {
        const pct = finite(percentValue) ? Math.min(100, Math.max(0, Number(percentValue))) : null;
        const bar = pct == null ? "" : `<span class="meter-track"><i class="${color}" style="width:${pct}%"></i></span>`;
        return `<div class="meter-tile"><div class="meter-tile-head"><span class="metric-label">${label}</span><span class="metric-spark ${color}" aria-hidden="true"></span></div><div class="meter-tile-main"><strong class="meter-value ${color}">${value}</strong><span class="metric-foot">${foot}</span></div>${bar}</div>`;
    }
    function coreTile(label, value, percentValue, color = "") {
        const pct = finite(percentValue) ? Math.min(100, Math.max(0, Number(percentValue))) : null;
        const bar = pct == null ? "" : `<span class="meter-track"><i class="${color}" style="width:${pct}%"></i></span>`;
        return `<div class="core-tile"><div class="core-tile-head"><span>${label}</span><strong class="${color}">${value}</strong></div>${bar}</div>`;
    }
    function chartWindowSwitcher() {
        const opts = [["5m", "5分钟"], ["1h", "1小时"], ["6h", "6小时"], ["24h", "24小时"]];
        return `<div class="range-tabs" role="group" aria-label="时间范围">${opts.map(([key, label]) => `<button type="button" class="range-tab${state.chartWindow === key ? " active" : ""}" data-chart-window="${key}" aria-pressed="${state.chartWindow === key ? "true" : "false"}">${label}</button>`).join("")}</div>`;
    }
    function activeHistory(data) {
        if (state.chartWindow === "5m")
            return data.history || [];
        return state.chartCache[state.chartWindow]?.points ?? null;
    }
    let chartPayloads = {};
    let chartCounter = 0;
    function chartValue(value, unit) {
        if (!finite(value))
            return "Unavailable";
        const num = Number(value);
        if (unit === "%")
            return `${num.toFixed(1)}%`;
        if (unit === "W")
            return `${num.toFixed(2)} W`;
        return rate(num);
    }
    function chart(history, series, unit, wide = false) {
        if (history === null) {
            const failure = state.chartError[state.chartWindow];
            const label = { "1h": "1 小时", "6h": "6 小时", "24h": "24 小时" }[state.chartWindow] || "";
            return failure
                ? `<div class="chart-placeholder failure">${label}历史加载失败：${esc(failure)}<br><span class="metric-foot">点击上方时间范围可重试</span></div>`
                : `<div class="chart-placeholder"><span class="spinner" aria-hidden="true"></span>正在加载 ${label}历史…</div>`;
        }
        const rows = state.chartWindow === "5m" ? (history || []).slice(-60) : (history || []);
        const all = series.flatMap((item) => rows.map((row) => Number(row[item.key])).filter(Number.isFinite));
        if (!all.length)
            return `<div class="empty">等待更多采样数据…</div>`;
        const width = wide ? 1200 : 720;
        const height = wide ? 200 : 200;
        const left = 58;
        const right = 18;
        const top = 16;
        const bottom = 28;
        const plotWidth = width - left - right;
        const plotHeight = height - top - bottom;
        const max = Math.max(1, ...all);
        const x = (index) => left + (rows.length <= 1 ? plotWidth / 2 : index * plotWidth / (rows.length - 1));
        const y = (value) => top + plotHeight * (1 - value / max);
        const formatAxis = (value) => unit === "%" ? `${value.toFixed(0)}%` : unit === "W" ? `${value.toFixed(1)} W` : rate(value);
        const grid = [0, 0.5, 1].map((fraction) => `<line class="chart-grid" x1="${left}" x2="${width - right}" y1="${top + plotHeight * fraction}" y2="${top + plotHeight * fraction}" /><text class="chart-y-label" x="${left - 10}" y="${top + plotHeight * fraction + 4}" text-anchor="end">${formatAxis(max * (1 - fraction))}</text>`).join("");
        const lines = series.map((item) => {
            const segments = [];
            let segment = [];
            rows.forEach((row, index) => { const value = Number(row[item.key]); if (Number.isFinite(value))
                segment.push(`${x(index)},${y(value)}`);
            else if (segment.length) {
                segments.push(segment);
                segment = [];
            } });
            if (segment.length)
                segments.push(segment);
            return segments.map((points) => `<polyline class="chart-line ${item.color}" vector-effect="non-scaling-stroke" points="${points.join(" ")}" />`).join("");
        }).join("");
        const showSeconds = state.chartWindow === "5m";
        const formatTime = (value) => {
            if (!value)
                return "";
            const date = new Date(value);
            if (Number.isNaN(date.getTime()))
                return "";
            return showSeconds
                ? date.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" })
                : date.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
        };
        const tickCount = Math.min(rows.length, wide ? 6 : 4);
        const tickIndices = [];
        if (tickCount === 1) {
            tickIndices.push(0);
        }
        else if (tickCount > 1) {
            for (let i = 0; i < tickCount; i++) {
                const idx = Math.round(i * (rows.length - 1) / (tickCount - 1));
                if (!tickIndices.length || tickIndices[tickIndices.length - 1] !== idx)
                    tickIndices.push(idx);
            }
        }
        const xLabels = tickIndices.map((idx, pos) => {
            const label = formatTime(rows[idx]?.timestamp) || "—";
            const anchor = pos === 0 && tickIndices.length > 1 ? "start" : pos === tickIndices.length - 1 && tickIndices.length > 1 ? "end" : "middle";
            return `<text class="chart-x-label" x="${x(idx)}" y="${height - 6}" text-anchor="${anchor}">${esc(label)}</text>`;
        }).join("");
        const id = `chart-${++chartCounter}`;
        chartPayloads[id] = { rows, series, unit, width, height, left, right, top, bottom, max, showSeconds };
        const dots = series.map((item, idx) => `<circle class="chart-hover-dot ${item.color}" data-dot="${idx}" r="4.5" visibility="hidden" />`).join("");
        return `<div class="chart-shell${wide ? " chart-wide" : ""}" data-chart-id="${id}"><div class="chart-unit">单位：${esc(unit)} · 最大刻度 ${esc(formatAxis(max))}</div><div class="chart-stage"><svg class="chart-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(series.map((item) => item.label).join("、"))}趋势图">${grid}${lines}<line class="chart-hover-line" y1="${top}" y2="${top + plotHeight}" visibility="hidden" />${dots}${xLabels}<rect class="chart-hitbox" x="${left}" y="${top}" width="${plotWidth}" height="${plotHeight}" fill="transparent" /></svg><div class="chart-tooltip" hidden></div></div><div class="legend">${series.map((item) => `<span><i class="${item.color}"></i>${esc(item.label)}（${esc(unit)}）</span>`).join("")}</div></div>`;
    }
    function alertList(alerts) {
        if (!alerts?.length)
            return `<div class="empty">当前没有活动告警</div>`;
        return `<div class="status-list">${alerts.map((a) => `<div class="status-row"><div><strong>${esc(a.title)}</strong><div class="metric-foot">${esc(a.detail || "")}</div></div>${pill(a.severity)}</div>`).join("")}</div>`;
    }
    function overview(data) {
        const s = data.system || {};
        const memory = s.memory || {};
        const filesystems = data.storage?.filesystems || [];
        const fs = filesystems.slice().sort((a, b) => Number(b.percent || 0) - Number(a.percent || 0))[0];
        const network = data.network || {};
        const battery = s.battery || {};
        const power = data.power || {};
        const batteryValue = battery.available && battery.percent != null ? `${fixed(battery.percent, 0)}%` : "Unavailable";
        const batteryFoot = battery.available ? (battery.charging ? "正在充电" : "电池供电") : "没有电池传感器";
        return `<div class="page-grid"><div class="metrics-grid overview-metrics">${metricCard("CPU 使用率", percent(s.cpu_percent), `${s.per_cpu_percent?.length || 0} 个逻辑线程`, "accent")}${metricCard("内存", percent(memory.percent), `${bytes(memory.used_bytes)} / ${bytes(memory.total_bytes)}`, "blue")}${metricCard("CPU 温度", s.temperature_c == null ? "Unavailable" : `${fixed(s.temperature_c)}°C`, s.temperature_source ? `来源 ${s.temperature_source}` : "没有温度传感器", s.temperature_c >= 85 ? "warn" : "")}${metricCard("电池电量", batteryValue, batteryFoot, battery.available && battery.percent < 20 ? "warn" : "")}${metricCard("Package 功耗", power.package_watts != null ? `${fixed(power.package_watts, 2)} W` : "Unavailable", power.available ? "sysfs 能量计" : (power.reason || "无能量计"), "warn")}${metricCard("存储", fs ? percent(fs.percent) : "Unavailable", fs ? `${esc(fs.mountpoint)} · ${bytes(fs.free_bytes)} 可用` : "没有可用文件系统", fs?.percent >= 85 ? "warn" : "")}${metricCard("物理网卡", rate(network.physical_rx_bytes_per_second), `上传 ${rate(network.physical_tx_bytes_per_second)}`, "blue")}</div><div class="two-col"><section class="panel"><div class="panel-head"><div><h3>实时资源</h3><p>来自 SQLite 历史 · CPU 与内存均为 %</p></div>${chartWindowSwitcher()}</div>${chart(activeHistory(data), [{ key: "cpu_percent", label: "CPU", color: "accent" }, { key: "memory_percent", label: "内存", color: "secondary" }], "%")}</section><section class="panel"><div class="panel-head"><div><h3>运行摘要</h3><p>采集器每 5 秒刷新</p></div></div><div class="data-list"><div class="data-row"><span>运行时间</span><strong>${duration(s.uptime_seconds)}</strong></div><div class="data-row"><span>系统负载</span><strong>${s.load_average?.length ? s.load_average.join(" / ") : "Unavailable"}</strong></div><div class="data-row"><span>TCP 连接</span><strong>${Object.values(network.tcp_connection_counts || {}).reduce((a, b) => a + Number(b || 0), 0) || "Unavailable"}</strong></div><div class="data-row"><span>电池状态</span><strong>${esc(batteryFoot)}</strong></div></div></section></div><div class="two-col"><section class="panel"><div class="panel-head"><div><h3>网络吞吐</h3><p>只汇总 physical 接口；单位自动换算为 B/s</p></div>${chartWindowSwitcher()}</div>${chart(activeHistory(data), [{ key: "rx", label: "下载", color: "accent" }, { key: "tx", label: "上传", color: "secondary" }], "B/s")}</section><section class="panel"><div class="panel-head"><div><h3>当前告警</h3><p>阈值告警自动去重</p></div></div>${alertList(data.alerts)}</section></div></div>`;
    }
    function systemPage(data) {
        const s = data.system || {};
        const memory = s.memory || {};
        const swap = s.swap || {};
        const battery = s.battery || {};
        const processes = s.top_processes || [];
        const batteryVal = battery.available && battery.percent != null ? `${fixed(battery.percent, 0)}%` : "Unavailable";
        const batteryFoot = battery.available ? (battery.charging ? "正在充电" : "电池供电") : "无电池传感器";
        const batteryPct = battery.available && battery.percent != null ? battery.percent : null;
        const batteryColor = battery.available && battery.percent < 20 ? "warn" : battery.available ? "accent" : "";
        return `<div class="page-grid"><div class="two-col-even"><section class="panel"><div class="panel-head"><div><h3>系统信息</h3><p>来自 psutil 的只读采集</p></div></div><div class="data-list"><div class="data-row"><span>主机</span><strong>${esc(s.hostname)}</strong></div><div class="data-row"><span>平台</span><strong>${esc(s.platform)}</strong></div><div class="data-row"><span>内核</span><strong>${esc(s.kernel)}</strong></div><div class="data-row"><span>CPU</span><strong>${esc(s.cpu_model)}</strong></div><div class="data-row"><span>频率</span><strong>${s.cpu_frequency_mhz == null ? "Unavailable" : `${fixed(s.cpu_frequency_mhz)} MHz`}</strong></div><div class="data-row"><span>运行时间</span><strong>${duration(s.uptime_seconds)}</strong></div></div></section><section class="panel"><div class="panel-head"><div><h3>内存与 Swap</h3><p>Unavailable 表示平台不提供</p></div></div><div class="meter-stack">${meterTile("内存", percent(memory.percent), `${bytes(memory.available_bytes)} 可用`, "blue", memory.percent)}${meterTile("Swap", percent(swap.percent), `${bytes(swap.used_bytes)} 已用`, swap.percent >= 80 ? "warn" : "", swap.percent)}${meterTile("电池", batteryVal, batteryFoot, batteryColor, batteryPct)}</div></section></div><section class="panel"><div class="panel-head"><div><h3>每核心使用率</h3><p>单位：%</p></div></div><div class="core-grid">${(s.per_cpu_percent || []).map((v, i) => coreTile(`Core ${i + 1}`, percent(v), v, v >= 85 ? "warn" : "accent")).join("") || `<div class="empty">Unavailable</div>`}</div></section><section class="panel"><div class="panel-head"><div><h3>高占用进程</h3><p>只显示进程名、PID 和资源比例，不提供结束进程操作</p></div></div><div class="table-wrap"><table><thead><tr><th>进程</th><th>PID</th><th>CPU</th><th>内存</th></tr></thead><tbody>${processes.map((p) => `<tr><td>${esc(p.name)}</td><td>${esc(p.pid)}</td><td>${percent(p.cpu_percent)}</td><td>${percent(p.memory_percent)}</td></tr>`).join("") || `<tr><td colspan="4" class="empty">Unavailable</td></tr>`}</tbody></table></div></section></div>`;
    }
    function powerPage(data) {
        const power = data.power || {};
        const domains = Object.entries(power.domains || {});
        const daily = power.daily || {};
        const cost = power.cost || {};
        const currentCost = cost.current || {};
        const annualized = cost.annualized || {};
        const dailyCost = cost.daily || {};
        const dailyValue = daily.available && daily.total_kwh != null ? `${fixed(daily.total_kwh, 4)} kWh` : "Unavailable";
        const dailyFoot = daily.available && daily.total_wh != null ? `Package · ${fixed(daily.total_wh, 2)} Wh · ${daily.day}` : "没有有效 Package perf 区间";
        const currentRate = cost.current_rate_cny_per_kwh == null ? null : Number(cost.current_rate_cny_per_kwh);
        const currentBand = cost.current_band?.name || "上海居民分时";
        const selectedTier = cost.tariff?.tier || 1;
        const annualizedFoot = annualized.basis === "rolling_24h"
            ? (annualized.method === "tou_weighted"
                ? `按峰 5840h + 谷 2920h 外推 · 采样 ${fixed(annualized.observed_hours, 1)}h${annualized.unobserved_band_fallback ? "（缺时段按均功率补齐）" : ""}`
                : `按最近 ${fixed(annualized.window_hours || 24, 0)} 小时折算 · 有效覆盖 ${fixed(annualized.observed_hours, 1)} 小时`)
            : annualized.basis === "current_package_watts"
                ? (annualized.method === "tou_weighted_current_watts" ? "历史不足 · 按当前功率及峰 5840h / 谷 2920h 外推" : "历史样本不足 · 按当前功率估算")
                : annualized.basis === "today_package" ? "旧版当天累计口径 · 等待服务重启" : "等待足够历史样本";
        const bandPeak = annualized.bands?.peak;
        const bandValley = annualized.bands?.valley;
        const bandCoverage = bandPeak && bandValley
            ? `峰 ${fixed(bandPeak.observed_hours, 1)}h（${fixed(bandPeak.average_watts, 2)} W${bandPeak.watts_basis === "observed" ? "" : "·补齐"}） · 谷 ${fixed(bandValley.observed_hours, 1)}h（${fixed(bandValley.average_watts, 2)} W${bandValley.watts_basis === "observed" ? "" : "·补齐"}）`
            : annualizedFoot;
        const annualizedWindow = annualized.basis === "rolling_24h" ? `最近 ${fixed(annualized.window_hours || 24, 0)} 小时 · ${bandCoverage} · ${annualized.sample_count || 0} 条` : annualizedFoot;
        const annualTiers = Array.isArray(annualized.tiers) ? annualized.tiers : [];
        const tierCompareHtml = annualTiers.length
            ? `<div class="table-wrap"><table class="wide-table"><thead><tr><th>起始档位</th><th>家庭年用电区间</th><th>是否跳档</th><th>峰 / 谷单价</th><th class="num-cell">年化电费</th><th>口径</th></tr></thead><tbody>${annualTiers.map((item) => {
                const slices = Array.isArray(item.slices) ? item.slices : [];
                const targetTierName = slices.length > 1 ? String(slices[slices.length - 1]?.name || "") : "";
                const jumpTag = item.crossed_tier && targetTierName
                    ? `<span class="status-pill warn"><i class="status-symbol" aria-hidden="true"></i><span>跳至${esc(targetTierName)}</span></span>`
                    : item.tier === 3
                        ? `<span class="status-pill"><i class="status-symbol" aria-hidden="true"></i><span>最高档</span></span>`
                        : `<span class="status-pill ok"><i class="status-symbol" aria-hidden="true"></i><span>未跳档</span></span>`;
                const sliceNote = item.crossed_tier && slices.length > 1
                    ? `${slices.map((s) => `${esc(s.name)} ${fixed(s.kwh, 1)} kWh`).join(" + ")}`
                    : `峰 ${money(item.costs?.peak)} + 谷 ${money(item.costs?.valley)}`;
                return `<tr${item.selected ? ` class="tier-selected"` : ""}><td><strong>${esc(item.name)}</strong>${item.selected ? ` <span class="status-pill ok"><i class="status-symbol" aria-hidden="true"></i><span>默认</span></span>` : ""}</td><td>${esc(item.annual_kwh_range)} kWh</td><td>${jumpTag}</td><td>¥${fixed(item.prices?.peak, 3)} / ¥${fixed(item.prices?.valley, 3)}</td><td class="num-cell"><strong>${money(item.cny)}</strong></td><td>${sliceNote}</td></tr>`;
            }).join("")}</tbody></table></div>`
            : `<div class="notice">当前运行中的后端尚未返回分时三档外推明细；重启 HomeNAS 服务后自动启用「峰 5840h + 谷 2920h」与三档对比。</div>`;
        const costResultHtml = state.powerCostResult ? state.powerCostResult.html : "选择日期后查询一段时间的 Package 能耗和电费。";
        const costResultClass = state.powerCostResult ? state.powerCostResult.className : "notice";
        return `<div class="page-grid"><div class="metrics-grid power-metrics">${metricCard("Package 实时功率", power.package_watts == null ? "Unavailable" : `${fixed(power.package_watts, 2)} W`, "CPU 封装功耗，不是整机插座功耗", "warn")}${metricCard("Package 累计能耗", power.package_energy_wh == null ? "Unavailable" : `${fixed(power.package_energy_wh, 2)} Wh`, power.package_energy_kwh == null ? "当前采集进程" : `${fixed(power.package_energy_kwh, 4)} kWh`, "accent")}${metricCard("今日 Package 累计", dailyValue, dailyFoot, "blue")}${metricCard("当前每小时电费", money(currentCost.cny_per_hour), `${currentBand} · ${currentRate == null ? "Unavailable" : `¥${fixed(currentRate, 3)} / kWh`}`, "blue")}${metricCard("年化 Package 电费", money(annualized.cny), annualizedFoot, "warn")}${metricCard("采集状态", esc(power.collector_status || "unavailable"), esc(power.source || "Unavailable"), power.available ? "accent" : "warn")}</div><div class="two-col-even"><section class="panel"><div class="panel-head"><div><h3>功耗监控</h3><p>Perf RAPL 持续子进程 · 按实际 perf 时间戳计算间隔</p></div>${pill(power.available ? "available" : "unavailable")}</div><div class="notice">${esc(power.reason || power.semantics || "暂无功耗数据")}<br><span class="metric-foot">${esc(cost.price_source || "上海市居民一户一表分时电价")} · 当前${esc(currentBand)} · 第${esc(selectedTier)}档</span></div><div class="data-list"><div class="data-row"><span>当前 Package 功耗</span><strong>${power.package_watts == null ? "Unavailable" : `${fixed(power.package_watts, 2)} W`}</strong></div><div class="data-row"><span>当前每日估算电费</span><strong>${money(currentCost.cny_per_day)}</strong></div><div class="data-row"><span>今日实际 Package 电费</span><strong>${money(dailyCost.cny)}</strong></div><div class="data-row"><span>年化计算窗口</span><strong>${esc(annualizedWindow)}</strong></div><div class="data-row"><span>采集源</span><strong>${esc(power.source)}</strong></div><div class="data-row"><span>PSys</span><strong>${power.psys_experimental ? "实验性指标，不代表插座功耗" : "Unavailable"}</strong></div></div></section><section class="panel"><div class="panel-head"><div><h3>时间段电费估算</h3><p>上海居民一户一表分时电价：峰 06:00–22:00，谷 22:00–06:00；按年度用电档位选择。</p></div></div><form id="power-cost-form" class="inline-form"><label>开始 <input id="power-cost-start" type="date" value="${esc(daily.day || "")}" /></label><label>结束 <input id="power-cost-end" type="date" value="${esc(daily.day || "")}" /></label><label>年度档位 <select id="power-cost-tier"><option value="1" ${selectedTier === 1 ? "selected" : ""}>一档（0–3120 kWh）</option><option value="2" ${selectedTier === 2 ? "selected" : ""}>二档（3120–4800 kWh）</option><option value="3" ${selectedTier === 3 ? "selected" : ""}>三档（>4800 kWh）</option></select></label><button class="primary-button button-small" type="submit">查询</button></form><div id="power-cost-result" class="${costResultClass}">${costResultHtml}</div></section></div><section class="panel"><div class="panel-head"><div><h3>一 / 二 / 三档年化对比</h3><p>均按上海居民分时结构外推（峰 06:00–22:00 共 5840h/年 + 谷 22:00–06:00 共 2920h/年）；预计全年 Package 能耗 ${annualized.package_kwh == null ? "Unavailable" : `${fixed(annualized.package_kwh, 2)} kWh`}。</p></div><span class="status-pill">${esc(annualized.method === "tou_weighted" ? "分时外推" : annualized.method === "tou_weighted_current_watts" ? "按当前功率分时" : "等待升级")}</span></div>${tierCompareHtml}</section><section class="panel"><div class="panel-head"><div><h3>功耗趋势</h3><p>单位：W；Package 单独展示，不与其他 domain 相加</p></div>${chartWindowSwitcher()}</div>${chart(activeHistory(data), [{ key: "power_watts", label: "Package", color: "warn" }], "W", true)}</section><section class="panel"><div class="panel-head"><div><h3>RAPL 能量域</h3><p>有效区间按 Joules / 3600 计算 Wh；Cores、GPU、DRAM、PSys 不直接相加</p></div></div><div class="table-wrap"><table class="wide-table"><thead><tr><th>Domain</th><th>状态</th><th>当前功率</th><th>累计 Joules</th><th>累计 Wh / kWh</th><th>采样间隔</th></tr></thead><tbody>${domains.map(([name, item]) => `<tr><td>${esc(name)}</td><td>${pill(item.available ? "available" : "unavailable")}</td><td>${item.watts == null ? "Unavailable" : `${fixed(item.watts, 2)} W`}</td><td>${item.energy_j == null ? "Unavailable" : energy(item.energy_j)}</td><td>${item.energy_wh == null ? "Unavailable" : `${fixed(item.energy_wh, 2)} Wh / ${fixed(item.energy_kwh, 4)} kWh`}</td><td>${item.elapsed_seconds == null ? "Unavailable" : `${fixed(item.elapsed_seconds, 3)} s`}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">等待 perf RAPL 采样</td></tr>`}</tbody></table></div></section></div>`;
    }
    function diskLocationTag(item) {
        const loc = item?.location;
        const tran = item?.transport ? String(item.transport).toUpperCase() : "";
        if (loc === "external") {
            return `<span class="disk-tag external"${tran ? ` title="${esc(tran)}"` : ""}>外部盘${tran ? ` · ${esc(tran)}` : ""}</span>`;
        }
        if (loc === "internal") {
            return `<span class="disk-tag internal"${tran ? ` title="${esc(tran)}"` : ""}>内部盘${tran ? ` · ${esc(tran)}` : ""}</span>`;
        }
        return `<span class="muted">—</span>`;
    }
    function storagePage(data) {
        const storage = data.storage || {};
        const filesystems = storage.filesystems || [];
        const disks = storage.disks || [];
        return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>文件系统</h3><p>只读使用率；不提供格式化、分区或修复操作</p></div></div><div class="table-wrap"><table class="wide-table"><thead><tr><th>设备</th><th>位置</th><th>挂载点</th><th>文件系统</th><th>容量</th><th>使用率</th></tr></thead><tbody>${filesystems.map((x) => `<tr><td>${esc(x.device)}</td><td>${diskLocationTag(x)}</td><td>${esc(x.mountpoint)}</td><td>${esc(x.fstype)}</td><td>${bytes(x.used_bytes)} / ${bytes(x.total_bytes)}</td><td><div class="usage-cell"><span>${percent(x.percent)}</span><span class="usage-track"><i style="width:${Math.min(100, Number(x.percent) || 0)}%"></i></span></div></td></tr>`).join("") || `<tr><td colspan="6" class="empty">Unavailable</td></tr>`}</tbody></table></div></section><section class="panel"><div class="panel-head"><div><h3>块设备</h3><p>lsblk 只读清单；SMART 未安装或无权限时保持 Unavailable</p></div></div><div class="table-wrap"><table class="wide-table"><thead><tr><th>设备</th><th>位置</th><th>类型</th><th>型号</th><th>容量</th><th>挂载点</th><th>只读</th></tr></thead><tbody>${disks.map((x) => `<tr><td>${esc(x.name)}</td><td>${diskLocationTag(x)}</td><td>${esc(x.type)}</td><td>${esc(x.model || "—")}</td><td>${esc(x.size || "—")}</td><td>${esc((x.mountpoints || []).join(" · ") || "—")}</td><td>${x.read_only ? "是" : "否"}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">Unavailable</td></tr>`}</tbody></table></div></section></div>`;
    }
    function networkPage(data) {
        const network = data.network || {};
        const connections = Object.entries(network.tcp_connection_counts || {});
        return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>网卡</h3><p>${esc(network.note)}</p></div></div><div class="table-wrap"><table class="wide-table"><thead><tr><th>接口 / 地址</th><th>类型</th><th>下载</th><th>上传</th><th>累计接收</th><th>累计发送</th></tr></thead><tbody>${(network.interfaces || []).map((x) => `<tr><td><strong>${esc(x.name)}</strong><div class="metric-foot">${esc((x.ipv4 || []).concat(x.ipv6 || []).join(" · ") || "无地址")}</div></td><td>${esc(x.kind)}</td><td>${x.rx_bytes_per_second == null ? "等待采样" : rate(x.rx_bytes_per_second)}</td><td>${x.tx_bytes_per_second == null ? "等待采样" : rate(x.tx_bytes_per_second)}</td><td>${bytes(x.bytes_recv)}</td><td>${bytes(x.bytes_sent)}</td></tr>`).join("")}</tbody></table></div></section><section class="panel"><div class="panel-head"><div><h3>TCP 连接状态</h3><p>只读计数，不暴露连接目的地址</p></div></div><div class="data-grid">${connections.map(([name, count]) => `<div class="mini-stat"><span>${esc(name)}</span><strong>${esc(count)}</strong></div>`).join("") || `<div class="empty">Unavailable</div>`}</div></section></div>`;
    }
    function mihomoTrafficRows(rows) {
        return (rows || []).map((row) => `<tr><td class="domain-cell"><strong>${esc(row.domain)}</strong><div class="metric-foot">${esc(row.samples ?? 0)} 个采样 · ${esc(row.last_seen || "—")}</div></td><td class="num-cell">${bytes(row.bytes)}</td></tr>`).join("") || `<tr><td colspan="2" class="empty">暂无有效域名流量</td></tr>`;
    }
    function mihomoTrafficPanel(mihomo) {
        const traffic = mihomo.traffic || {};
        const download = (traffic.download || []).map((row) => ({ ...row, bytes: row.download_bytes }));
        const upload = (traffic.upload || []).map((row) => ({ ...row, bytes: row.upload_bytes }));
        const status = traffic.live_available === false ? "unavailable" : traffic.history_available ? "ok" : "detected";
        return `<section class="panel vpn-traffic-panel"><div class="panel-head"><div><h3>VPN 域名流量</h3><p>按最近 ${esc(traffic.period_hours || 24)} 小时累计；从 Mihomo 活动连接的增量自动聚合，服务重启后继续使用 SQLite 历史。</p></div>${pill(status)}</div><div class="data-grid traffic-summary"><div class="mini-stat"><span>下载总量</span><strong>${traffic.history_available ? bytes(traffic.total_download_bytes) : "Unavailable"}</strong></div><div class="mini-stat"><span>上传总量</span><strong>${traffic.history_available ? bytes(traffic.total_upload_bytes) : "Unavailable"}</strong></div><div class="mini-stat"><span>当前连接</span><strong>${traffic.connection_count == null ? "Unavailable" : esc(traffic.connection_count)}</strong></div><div class="mini-stat"><span>识别域名</span><strong>${traffic.history_available ? esc(traffic.domain_count) : "Unavailable"}</strong></div></div><div class="two-col-even traffic-columns"><section class="nested-panel"><div class="panel-head"><div><h4>下载排行</h4><p>按域名聚合，单位：字节</p></div></div><div class="table-wrap"><table><thead><tr><th>域名</th><th class="num-cell">下载</th></tr></thead><tbody>${mihomoTrafficRows(download)}</tbody></table></div></section><section class="nested-panel"><div class="panel-head"><div><h4>上传排行</h4><p>按域名聚合，单位：字节</p></div></div><div class="table-wrap"><table><thead><tr><th>域名</th><th class="num-cell">上传</th></tr></thead><tbody>${mihomoTrafficRows(upload)}</tbody></table></div></section></div><div class="metric-foot traffic-note">${esc(traffic.live_available === false ? (traffic.reason || "Mihomo /connections 不可用") : traffic.tracked_since ? `开始追踪于 ${traffic.tracked_since}` : "等待第二次采样后开始累计")}</div></section>`;
    }
    function vpnPage(data) {
        const vpn = data.vpn || {};
        const mihomo = vpn.mihomo || {};
        const tailscale = vpn.tailscale || {};
        const rules = mihomo.rules?.rules || [];
        const groups = mihomo.proxies?.groups || [];
        const nodes = mihomo.proxies?.nodes || [];
        const peers = tailscale.peers || [];
        const mutationEnabled = mihomo.mutation_enabled === true;
        const persistentEditEnabled = mihomo.persistent_edit_enabled === true;
        const draftRules = state.vpnDraft ?? rules.map((rule) => [rule.type, rule.payload, rule.proxy].filter((value) => value != null && value !== "").join(",")).join("\n");
        const firstTarget = peers.find((peer) => peer.dns_name)?.dns_name || "127.0.0.1";
        const configObj = mihomo.config || {};
        const pingTargetValue = state.pingTarget ?? firstTarget;
        const pingResultHtml = state.pingResult ? state.pingResult.html : "选择节点或输入目标后执行 Ping。";
        const pingResultClass = state.pingResult ? state.pingResult.className : "ping-result muted";
        const controlResultHtml = state.mihomoControlResult ? state.mihomoControlResult.html : (mutationEnabled ? "选择代理组和节点后执行切换。" : "当前为只读预览：可以展开并选择具体节点，但不会修改 Mihomo。");
        const controlResultClass = state.mihomoControlResult ? state.mihomoControlResult.className : "ping-result muted";
        const draftResultHtml = state.mihomoDraftResult ? state.mihomoDraftResult.html : "规则格式示例：DOMAIN-SUFFIX,example.com,Proxy";
        const draftResultClass = state.mihomoDraftResult ? state.mihomoDraftResult.className : "ping-result muted";
        return `<div class="page-grid"><div class="notice">Mihomo 数据通过 NAS 本机 Controller 获取；Secret 只留在服务器环境变量，不会发送到浏览器。当前节点切换${mutationEnabled ? "已显式启用" : "保持只读"}；规则持久化${persistentEditEnabled ? "已就绪" : "未就绪"}。${esc(mihomo.mutation_detail || "")} ${esc(mihomo.persistent_edit_detail || "")}</div><div class="two-col-even"><section class="panel"><div class="panel-head"><div><h3>Mihomo</h3><p>${esc(mihomo.detail)}</p></div>${pill(mihomo.controller_available ? "reachable" : mihomo.available ? "detected" : "unavailable")}</div><div class="data-list"><div class="data-row"><span>版本</span><strong>${esc(mihomo.version || "Unavailable")}</strong></div><div class="data-row"><span>模式</span><strong>${esc(mihomo.mode || "Unavailable")}</strong></div><div class="data-row"><span>规则数量</span><strong>${mihomo.rules?.count ?? "Unavailable"}</strong></div><div class="data-row"><span>节点 / 代理组</span><strong>${mihomo.proxies?.count ?? "Unavailable"} / ${mihomo.proxies?.group_count ?? "Unavailable"}</strong></div></div>${renderMihomoConfig(configObj)}</section><section class="panel"><div class="panel-head"><div><h3>Tailscale</h3><p>${esc(tailscale.detail)}</p></div>${pill(tailscale.online === true ? "online" : tailscale.available ? (tailscale.online === false ? "offline" : "detected") : "unavailable")}</div><div class="data-list"><div class="data-row"><span>在线节点</span><strong>${tailscale.online_peer_count ?? "Unavailable"} / ${tailscale.peer_count ?? "Unavailable"}</strong></div><div class="data-row"><span>本机地址</span><strong>${tailscale.self_ip_available ? "已提供" : "Unavailable"}</strong></div></div><div class="peer-list">${peers.map((peer) => `<div class="status-row"><div><strong>${esc(peer.name)}</strong><div class="metric-foot">${esc(peer.dns_name || "无 DNS 名称")}</div></div>${pill(peer.online === true ? "online" : peer.online === false ? "offline" : "unknown")}</div>`).join("") || `<div class="empty">没有可用节点摘要</div>`}</div></section></div>${mihomoTrafficPanel(mihomo)}<section class="panel"><div class="panel-head"><div><h3>连通性检查</h3><p>可输入 NAS 可访问的 IP 或主机名；单次超时 2 秒</p></div></div><form id="ping-form" class="inline-form"><input id="ping-target" value="${esc(pingTargetValue)}" placeholder="例如 100.64.0.1 或 nas.example" autocomplete="off" /><button class="primary-button button-small" type="submit">Ping</button></form><div class="quick-targets">${peers.filter((peer) => peer.dns_name).slice(0, 6).map((peer) => `<button type="button" class="ghost-button button-small" data-ping-target="${esc(peer.dns_name)}">${esc(peer.name)}</button>`).join("")}</div><div id="ping-result" class="${pingResultClass}">${pingResultHtml}</div></section><section class="panel"><div class="panel-head"><div><h3>当前转发规则</h3><p>可在运行时启用或禁用单条规则；Mihomo 重启后恢复配置文件状态</p></div><span class="status-pill">${rules.length} 条</span></div><input id="vpn-rule-search" class="table-search" value="${esc(state.vpnRuleSearch)}" placeholder="筛选规则类型、域名或动作…" autocomplete="off" /><div class="table-wrap"><table class="wide-table"><thead><tr><th>#</th><th>类型</th><th>匹配内容</th><th>动作</th><th>命中</th><th>最近命中</th><th>状态</th><th>操作</th></tr></thead><tbody>${rules.map((rule) => `<tr class="vpn-rule-row" data-search="${esc(`${rule.type || ""} ${rule.payload || ""} ${rule.proxy || ""}`.toLowerCase())}"><td>${esc(rule.index)}</td><td>${esc(rule.type)}</td><td class="rule-payload">${esc(rule.payload)}</td><td>${esc(rule.proxy)}</td><td>${esc(rule.hit_count ?? 0)}</td><td>${esc(rule.hit_at || "—")}</td><td>${rule.disabled ? "已禁用" : "启用"}</td><td><button type="button" class="ghost-button button-small" data-mihomo-rule-toggle="${esc(rule.index)}" data-mihomo-rule-disabled="${rule.disabled ? "false" : "true"}" ${mutationEnabled ? "" : "disabled"}>${mutationEnabled ? (rule.disabled ? "启用" : "禁用") : "只读"}</button></td></tr>`).join("") || `<tr><td colspan="8" class="empty">Controller 未返回规则</td></tr>`}</tbody></table></div></section><section class="panel"><div class="panel-head"><div><h3>代理组与节点</h3><p>下拉框可查看主节点对应的具体节点；选择具体节点后点击切换</p></div></div><div class="table-wrap vpn-groups-wrap"><table class="vpn-groups-table wide-table"><thead><tr><th>代理组</th><th>类型</th><th>当前节点</th><th>节点预览 / 切换</th><th>节点数</th></tr></thead><tbody>${groups.map((group) => `<tr><td data-label="代理组">${esc(group.name)}</td><td data-label="类型">${esc(group.type)}</td><td data-label="当前节点">${esc(group.now || "—")}</td><td data-label="节点预览 / 切换"><div class="node-control"><select class="mihomo-node-select" data-mihomo-group="${esc(group.name)}">${(group.nodes || []).map((node) => `<option value="${esc(node)}" ${node === (state.vpnSelections[group.name] || group.now) ? "selected" : ""}>${esc(node)}</option>`).join("")}</select><button type="button" class="ghost-button button-small" data-mihomo-select="${esc(group.name)}" ${mutationEnabled ? "" : "disabled"}>${mutationEnabled ? "切换" : "只读"}</button></div></td><td data-label="节点数">${esc(group.node_count)}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">没有代理组</td></tr>`}</tbody></table></div><div class="table-wrap compact-table"><table><thead><tr><th>节点</th><th>类型</th><th>存活</th><th>UDP</th><th>延迟</th></tr></thead><tbody>${nodes.slice(0, 30).map((node) => `<tr><td>${esc(node.name)}</td><td>${esc(node.type)}</td><td>${node.alive == null ? "—" : node.alive ? "是" : "否"}</td><td>${node.udp == null ? "—" : node.udp ? "是" : "否"}</td><td>${node.delay_ms == null ? "—" : `${esc(node.delay_ms)} ms`}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">没有节点摘要</td></tr>`}</tbody></table></div><div id="mihomo-control-result" class="${controlResultClass}">${controlResultHtml}</div></section><section class="panel"><div class="panel-head"><div><h3>规则配置</h3><p>编辑后先校验；启用持久化时会备份配置、原子写回并请求 Mihomo reload</p></div></div><textarea id="mihomo-rule-draft" rows="8" class="code-input">${esc(draftRules)}</textarea><div class="button-row"><button type="button" id="mihomo-rule-draft-submit" class="ghost-button button-small">校验规则</button><button type="button" id="mihomo-rule-apply" class="primary-button button-small" ${persistentEditEnabled ? "" : "disabled"}>${persistentEditEnabled ? "保存并重载 Mihomo" : "只读：未配置写回"}</button></div><div id="mihomo-rule-draft-result" class="${draftResultClass}">${draftResultHtml}</div></section></div>`;
    }
    function servicesPage(data) {
        return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>服务资产清单</h3><p>端口线索不会单独证明服务身份</p></div></div><div class="table-wrap"><table class="wide-table"><thead><tr><th>名称</th><th>分类</th><th>部署</th><th>状态</th><th>健康</th><th>来源</th></tr></thead><tbody>${(data.services || []).map((x) => `<tr><td>${esc(x.name)}</td><td>${esc(x.category)}</td><td>${esc(x.deployment)}</td><td>${pill(x.status)}</td><td>${esc(x.health)}</td><td>${esc(x.source)}</td></tr>`).join("")}</tbody></table></div></section><section class="panel"><div class="panel-head"><div><h3>Seafile CE</h3><p>只读 HTTP 健康检查</p></div>${pill(data.seafile?.healthy === true ? "healthy" : data.seafile?.healthy === false ? "failed" : "unknown")}</div><div class="notice">${esc(data.seafile?.detail || data.seafile?.reason || "未配置健康端点")}</div></section></div>`;
    }
    function appsPage() {
        const apps = state.appsData?.apps;
        if (!apps) {
            return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>私有应用商店</h3><p>正在读取 NAS 上的应用与安卓安装包…</p></div></div><div class="chart-placeholder"><span class="spinner" aria-hidden="true"></span>正在读取本地应用清单…</div></section></div>`;
        }
        const cards = apps.map((app) => {
            const downloads = app.downloads || [];
            const primaryDl = downloads[0];
            const extraDls = downloads.slice(1);
            const statusBadge = app.status === "online" ? pill("online") : app.status === "available" ? `<span class="status-pill"><i class="status-symbol" aria-hidden="true"></i><span>可下载</span></span>` : pill("unavailable");
            const metaRows = [
                `<div class="data-row"><span>当前版本</span><strong>${esc(app.version || "Unavailable")}</strong></div>`,
                app.package_id ? `<div class="data-row"><span>应用标识</span><strong>${esc(app.package_id)}</strong></div>` : "",
                primaryDl ? `<div class="data-row"><span>安装包大小</span><strong>${bytes(primaryDl.size_bytes)}</strong></div>` : "",
                primaryDl?.sha256 ? `<div class="data-row"><span>SHA256</span><strong><code>${esc(String(primaryDl.sha256).slice(0, 16))}…</code></strong></div>` : "",
            ].filter(Boolean).join("");
            const actions = [
                primaryDl ? `<a class="primary-button button-small app-link-btn" href="${esc(primaryDl.url)}" download>${esc(primaryDl.label)}</a>` : "",
                app.web_url ? `<a class="ghost-button button-small app-link-btn" href="${esc(app.web_url)}" target="_blank" rel="noopener noreferrer">打开 Web 端 ↗</a>` : "",
                ...extraDls.map((dl) => `<a class="ghost-button button-small app-link-btn" href="${esc(dl.url)}" download>${esc(dl.label)} (${bytes(dl.size_bytes)})</a>`),
            ].filter(Boolean).join("");
            const iconFallback = { fin: "/static/icons/fin.svg", seafile: "/static/icons/seafile.svg", aippt: "/static/icons/aippt.png" };
            const iconUrl = app.icon_url || iconFallback[app.id];
            const iconHtml = iconUrl
                ? `<img class="app-icon-img" src="${esc(iconUrl)}" alt="${esc(app.name)}" loading="lazy" />`
                : `<div class="app-badge ${esc(app.accent || "")}">${esc(app.badge || "APP")}</div>`;
            return `<article class="panel app-card"><div class="app-card-head">${iconHtml}<div class="app-title-wrap"><h3>${esc(app.name)}</h3><p>${esc(app.category)}</p></div>${statusBadge}</div><p class="app-desc">${esc(app.description || "")}</p><div class="data-list">${metaRows}</div>${app.notes ? `<div class="notice">${esc(app.notes)}</div>` : ""}<div class="button-row app-actions">${actions || `<span class="muted">暂无可用安装包或入口</span>`}</div></article>`;
        }).join("");
        return `<div class="page-grid"><div class="notice">直接从当前已登录的 HomeNAS 会话下载最新 APK / 客户端安装包；Web 入口通过 Tailscale HTTPS 访问。</div><div class="apps-grid">${cards}</div></div>`;
    }
    function updateStatusPill(status) {
        if (status === "up-to-date")
            return `<span class="status-pill ok"><i class="status-symbol" aria-hidden="true"></i><span>已是最新</span></span>`;
        if (status === "ok")
            return `<span class="status-pill"><i class="status-symbol" aria-hidden="true"></i><span>仅本地</span></span>`;
        if (status === "update-available")
            return `<span class="status-pill warn"><i class="status-symbol" aria-hidden="true"></i><span>有新版本</span></span>`;
        if (status === "check-failed")
            return `<span class="status-pill bad"><i class="status-symbol" aria-hidden="true"></i><span>检查失败</span></span>`;
        return `<span class="status-pill"><i class="status-symbol" aria-hidden="true"></i><span>${esc(status || "仅本地")}</span></span>`;
    }
    function renderUpdateProgress(job) {
        if (!job || job.stage === "idle")
            return "";
        const steps = [
            ["fetch_release", "获取 Release"],
            ["downloading", "下载安装包"],
            ["verifying", "校验 SHA256"],
            ["testing", "配置预检 (-t)"],
            ["installing", "备份并替换"],
            ["restarting", "重启与健康检查"],
        ];
        const currentStep = Number(job.step || 0);
        const installPct = job.done && job.ok ? 100 : Math.min(100, Math.max(8, Math.round((currentStep / 6) * 100)));
        const dlPct = finite(job.percent)
            ? Math.min(100, Math.max(0, Number(job.percent)))
            : (finite(job.downloaded_bytes) && finite(job.total_bytes) && Number(job.total_bytes) > 0
                ? Math.min(100, Math.round((Number(job.downloaded_bytes) * 1000) / Number(job.total_bytes)) / 10)
                : (currentStep > 2 ? 100 : 0));
        const dlText = job.downloaded_bytes
            ? `${bytes(job.downloaded_bytes)}${job.total_bytes ? ` / ${bytes(job.total_bytes)}` : ""} · ${fixed(dlPct, 1)}%${finite(job.speed_bps) && job.stage === "downloading" ? ` · ${rate(job.speed_bps)}` : ""}`
            : (job.stage === "downloading" ? "连接下载源…" : currentStep > 2 ? "已完成下载" : "等待下载");
        const statusBadge = job.running
            ? `<span class="status-pill"><i class="status-symbol" aria-hidden="true"></i><span>步骤 ${currentStep} / 6</span></span>`
            : job.ok
                ? `<span class="status-pill ok"><i class="status-symbol" aria-hidden="true"></i><span>更新完成</span></span>`
                : `<span class="status-pill bad"><i class="status-symbol" aria-hidden="true"></i><span>${job.stage === "rolled_back" ? "已自动回滚" : "更新失败"}</span></span>`;
        const stepItems = steps.map(([_key, label], idx) => {
            const stepNum = idx + 1;
            const cls = job.done
                ? (job.ok ? "done" : (stepNum < currentStep ? "done" : stepNum === currentStep ? "fail" : ""))
                : (stepNum < currentStep ? "done" : stepNum === currentStep ? "active" : "");
            return `<li class="upd-step ${cls}"><span class="upd-step-num">${stepNum}</span><span>${esc(label)}</span></li>`;
        }).join("");
        const barColor = job.done && !job.ok ? "warn" : job.done && job.ok ? "accent" : "blue";
        return `<div class="upd-progress"><div class="upd-progress-head"><strong>${esc(job.message || "处理中…")}</strong>${statusBadge}</div><div class="upd-bar-row"><div class="upd-bar-label"><span>下载进度</span><span>${esc(dlText)}</span></div><span class="meter-track upd-track"><i class="blue" style="width:${dlPct}%"></i></span></div><div class="upd-bar-row"><div class="upd-bar-label"><span>安装总进度</span><span>步骤 ${currentStep} / 6 · ${installPct}%</span></div><span class="meter-track upd-track"><i class="${barColor}" style="width:${installPct}%"></i></span></div><ol class="upd-steps">${stepItems}</ol></div>`;
    }
    function updatesPage() {
        const upd = state.updatesData;
        if (!upd) {
            return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>版本与更新检查</h3><p>正在检查本地组件与官方发布版本…</p></div><button type="button" id="updates-check-btn" class="ghost-button button-small" ${state.updatesLoading ? "disabled" : ""}>${state.updatesLoading ? "检查中…" : "立即检查"}</button></div><div class="chart-placeholder"><span class="spinner" aria-hidden="true"></span>正在读取本地版本与官方 Release…</div></section></div>`;
        }
        const items = upd.items || [];
        const mihomo = items.find((i) => i.id === "mihomo") || {};
        const tailscale = items.find((i) => i.id === "tailscale") || {};
        const seafile = items.find((i) => i.id === "seafile") || {};
        const helper = upd.helper || {};
        const defaultItem = items.find((i) => i.update_available === true) || items.find((i) => i.id === "mihomo") || items[0] || {};
        const selectedId = (state.selectedUpdateTarget && items.some((i) => i.id === state.selectedUpdateTarget))
            ? state.selectedUpdateTarget
            : (defaultItem.id || "mihomo");
        const activeItem = items.find((i) => i.id === selectedId) || mihomo;
        const isTs = selectedId === "tailscale";
        const isMihomo = selectedId === "mihomo";
        const isControlled = isMihomo || isTs;
        const job = state.updateJob || (helper.job && helper.job.stage !== "idle" ? helper.job : null);
        const isRunning = !!(job && job.running);
        const canApply = isTs
            ? (!!helper.enabled && tailscale.update_available === true && !isRunning)
            : isMihomo
                ? (!!helper.enabled && mihomo.update_available === true && !!mihomo.asset?.digest && !isRunning)
                : false;
        const hasBackup = isTs ? !!helper.tailscale_has_backup : isMihomo ? !!helper.has_backup : false;
        const backupVersion = isTs ? helper.tailscale_backup_version : isMihomo ? helper.backup_version : null;
        const canRollback = isControlled && !!helper.enabled && hasBackup && !isRunning;
        const actionClass = state.updatesActionResult
            ? state.updatesActionResult.className
            : (activeItem.status === "check-failed" && activeItem.detail ? "ping-result failure" : "ping-result muted");
        const actionHtml = state.updatesActionResult
            ? state.updatesActionResult.html
            : (activeItem.status === "check-failed" && activeItem.detail
                ? `检查失败：${esc(activeItem.detail)}`
                : (helper.enabled
                    ? (isTs
                        ? "受控更新 helper 已就绪：将仅刷新 Tailscale 官方 APT 源、备份当前 .deb 并校验节点恢复在线。"
                        : isMihomo
                            ? "受控更新 helper 已就绪：下载后将校验 SHA256、预检配置并在健康检查失败时自动回滚。"
                            : "该组件由外部容器或 Git 部署管理，当前页面仅提供版本状态查看。")
                    : `当前仅开放只读检查（${esc(helper.reason || "受控更新 helper 未启用")}）。`));
        const asset = mihomo.asset;
        const applyLabel = isRunning
            ? (job?.target === "tailscale" ? "正在更新 Tailscale…" : "正在下载并安装…")
            : state.updateConfirmPending
                ? `再次点击确认更新至 ${esc(activeItem.latest_version || "最新")}`
                : (activeItem.update_available === false ? "已是最新版本" : helper.enabled ? `下载并更新至 ${esc(activeItem.latest_version || "最新")}` : "只读：未启用受控 helper");
        const cancelBtn = state.updateConfirmPending && !isRunning ? `<button type="button" id="updates-cancel-btn" class="ghost-button button-small">取消</button>` : "";
        const metaCell = (label, val) => `<div class="updates-meta-cell"><span>${label}</span><strong>${val}</strong></div>`;
        const metaGrid = isTs
            ? `<div class="updates-meta-grid">${metaCell("当前版本", esc(tailscale.current_version || "Unavailable"))}${metaCell("官方最新", esc(tailscale.latest_version || "Unavailable"))}${metaCell("更新通道", "APT 官方源 · tailscale-archive-keyring")}${metaCell("配置与健康校验", "保留 /etc/default/tailscaled · Running")}${metaCell("可回滚备份", hasBackup ? esc(backupVersion || "已保留上一版本 .deb") : "暂无")}${metaCell("更新权限", helper.enabled ? "受控 helper 已就绪" : "只读模式")}</div>`
            : isMihomo
                ? `<div class="updates-meta-grid">${metaCell("当前版本", esc(mihomo.current_version || "Unavailable"))}${metaCell("官方最新", esc(mihomo.latest_version || "Unavailable"))}${metaCell("发布时间", mihomo.published_at ? esc(new Date(mihomo.published_at).toLocaleString("zh-CN", { hour12: false })) : "Unavailable")}${metaCell("安装包 / SHA256", asset ? `${esc(asset.name)} · ${asset.digest ? "已提供摘要" : "无摘要"}` : "Unavailable")}${metaCell("可回滚备份", hasBackup ? esc(backupVersion || "已保留上一版本") : "暂无")}${metaCell("更新权限", helper.enabled ? "受控 helper 已就绪" : "只读模式")}</div>`
                : `<div class="updates-meta-grid">${metaCell("当前版本", esc(activeItem.current_version || "Unavailable"))}${metaCell("安装方式", esc(activeItem.install_mode || "—"))}${metaCell("状态说明", esc(activeItem.detail || "—"))}${metaCell("受控更新", "暂不接入（保留只读检查）")}</div>`;
        const activeJob = job && (!job.target || job.target === selectedId) ? job : null;
        const listHtml = items.map((item) => {
            const isSelected = selectedId === item.id;
            const verLine = item.latest_version && item.update_available
                ? `${esc(item.current_version || "?")} → ${esc(item.latest_version)}`
                : esc(item.current_version || "Unavailable");
            return `<button type="button" class="updates-nav-item${isSelected ? " active" : ""}" data-select-update="${esc(item.id)}"><div class="updates-nav-top"><strong>${esc(item.name)}</strong>${updateStatusPill(item.status)}</div><div class="updates-nav-sub"><span>${esc(item.install_mode)}</span><span class="updates-nav-ver">${verLine}</span></div></button>`;
        }).join("");
        const detailSub = isTs
            ? "仅从官方 Tailscale APT 源单包升级 tailscale，保留现有配置并在节点离线或超时时自动回滚。"
            : isMihomo
                ? "仅从官方 MetaCubeX/mihomo Release 下载并校验 SHA256；替换前先执行配置预检，重启失败自动回滚。"
                : (selectedId === "seafile" ? "Seafile 由 Docker Compose 独立托管，当前仅展示容器版本与探测状态。" : "HomeNAS 控制台通过本地仓库与 systemd 托管，当前仅展示版本状态。");
        const actionButtons = isControlled
            ? `<div class="button-row"><button type="button" id="updates-apply-btn" class="primary-button button-small" data-update-target="${esc(selectedId)}" data-target-version="${esc(activeItem.latest_version || "")}" ${canApply ? "" : "disabled"}>${applyLabel}</button>${cancelBtn}<button type="button" id="updates-rollback-btn" class="ghost-button button-small" data-update-target="${esc(selectedId)}" ${canRollback ? "" : "disabled"}>回滚上一版本</button></div>`
            : "";
        const swapCls = state.animateUpdateDetail ? " updates-detail-swap" : "";
        state.animateUpdateDetail = false;
        return `<div class="page-grid"><div class="updates-workbench"><section class="panel updates-master"><div class="panel-head"><div><h3>基础设施组件</h3><p>上次检查：${upd.checked_at ? esc(new Date(upd.checked_at).toLocaleString("zh-CN", { hour12: false })) : "—"}</p></div><button type="button" id="updates-check-btn" class="ghost-button button-small" ${state.updatesLoading || isRunning ? "disabled" : ""}>${state.updatesLoading ? "检查中…" : "立即检查"}</button></div><div class="updates-nav-list">${listHtml}</div></section><section class="panel updates-detail-panel${swapCls}" data-active-target="${esc(selectedId)}"><div class="panel-head"><div><h3>${esc(activeItem.name || selectedId)}${isControlled ? " 受控更新" : ""}</h3><p>${esc(detailSub)}</p></div>${updateStatusPill(activeItem.status)}</div>${metaGrid}${actionButtons}${isControlled ? renderUpdateProgress(activeJob) : ""}<div id="updates-action-result" class="${actionClass}">${actionHtml}</div>${isMihomo && mihomo.release_notes ? `<details class="release-notes"><summary>查看 ${esc(mihomo.latest_version || "最新")} 更新说明</summary><pre>${esc(mihomo.release_notes)}</pre></details>` : ""}</section></div></div>`;
    }
    function pageContent(page, data) {
        if (page === "overview")
            return overview(data);
        if (page === "system")
            return systemPage(data);
        if (page === "power")
            return powerPage(data);
        if (page === "storage")
            return storagePage(data);
        if (page === "network")
            return networkPage(data);
        if (page === "vpn")
            return vpnPage(data);
        if (page === "services")
            return servicesPage(data);
        if (page === "apps")
            return appsPage();
        if (page === "updates")
            return updatesPage();
        return `<div class="page-grid"><section class="panel"><div class="panel-head"><div><h3>告警中心</h3><p>站内告警 · 恢复状态保留在 SQLite</p></div></div>${alertList(data.alerts)}</section></div>`;
    }
    const titles = { overview: ["OVERVIEW", "总览", "先看整体健康，再处理需要注意的信号。"], system: ["SYSTEM", "系统", "确认主机身份、资源压力和高占用进程。"], power: ["POWER", "功耗", "以 Package 为主线，分开理解能耗与上海分时电价。"], storage: ["STORAGE", "存储", "先找空间压力，再核对文件系统与块设备状态。"], network: ["NETWORK", "网络", "观察物理吞吐和连接状态，不重复计算虚拟接口。"], vpn: ["VPN", "VPN", "在当前上下文里选择节点、检查转发并验证连通性。"], services: ["SERVICES", "服务", "查看服务资产、部署线索和健康状态。"], apps: ["APPS", "应用", "集中访问自托管 Web 服务与下载最新 Android APK 安装包。"], updates: ["UPDATES", "更新", "检查基础设施版本，并在校验与回滚保护下更新 VPN Core。"], alerts: ["ALERTS", "告警", "按严重程度处理当前活动信号，并回到所属页面确认。"] };
    function bindChartTooltips() {
        document.querySelectorAll(".chart-shell[data-chart-id]").forEach((shell) => {
            const payload = chartPayloads[shell.dataset.chartId || ""];
            if (!payload || !payload.rows.length)
                return;
            const svg = shell.querySelector("svg");
            const hitbox = shell.querySelector(".chart-hitbox");
            const hoverLine = shell.querySelector(".chart-hover-line");
            const tooltip = shell.querySelector(".chart-tooltip");
            const stage = shell.querySelector(".chart-stage");
            if (!svg || !hitbox || !hoverLine || !tooltip || !stage)
                return;
            const dots = Array.from(shell.querySelectorAll(".chart-hover-dot"));
            const plotWidth = payload.width - payload.left - payload.right;
            const plotHeight = payload.height - payload.top - payload.bottom;
            const xFor = (idx) => payload.left + (payload.rows.length <= 1 ? plotWidth / 2 : idx * plotWidth / (payload.rows.length - 1));
            const yFor = (val) => payload.top + plotHeight * (1 - val / payload.max);
            const formatTs = (value) => {
                if (!value)
                    return "—";
                const date = new Date(value);
                if (Number.isNaN(date.getTime()))
                    return "—";
                return payload.showSeconds
                    ? date.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" })
                    : date.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
            };
            const hide = () => {
                hoverLine.setAttribute("visibility", "hidden");
                dots.forEach((dot) => dot.setAttribute("visibility", "hidden"));
                tooltip.hidden = true;
            };
            const showAt = (clientX) => {
                const rect = svg.getBoundingClientRect();
                if (!rect.width)
                    return;
                const svgX = (clientX - rect.left) * (payload.width / rect.width);
                const rawIdx = payload.rows.length <= 1 ? 0 : Math.round(((svgX - payload.left) / plotWidth) * (payload.rows.length - 1));
                const idx = Math.max(0, Math.min(payload.rows.length - 1, rawIdx));
                const row = payload.rows[idx];
                const cx = xFor(idx);
                hoverLine.setAttribute("x1", String(cx));
                hoverLine.setAttribute("x2", String(cx));
                hoverLine.setAttribute("visibility", "visible");
                const linesHtml = payload.series.map((item, sIdx) => {
                    const val = row?.[item.key];
                    const dot = dots[sIdx];
                    if (dot) {
                        if (val != null && Number.isFinite(Number(val))) {
                            dot.setAttribute("cx", String(cx));
                            dot.setAttribute("cy", String(yFor(Number(val))));
                            dot.setAttribute("visibility", "visible");
                        }
                        else {
                            dot.setAttribute("visibility", "hidden");
                        }
                    }
                    return `<div class="chart-tooltip-row"><span><i class="${item.color}"></i>${esc(item.label)}</span><strong>${esc(chartValue(val, payload.unit))}</strong></div>`;
                }).join("");
                tooltip.innerHTML = `<div class="chart-tooltip-time">${esc(formatTs(row?.timestamp))}</div>${linesHtml}`;
                tooltip.hidden = false;
                const stageRect = stage.getBoundingClientRect();
                const pxX = rect.left - stageRect.left + (cx / payload.width) * rect.width;
                const tipWidth = tooltip.offsetWidth || 140;
                const flipLeft = pxX + tipWidth + 14 > stageRect.width;
                tooltip.style.left = `${Math.max(4, flipLeft ? pxX - tipWidth - 12 : pxX + 12)}px`;
                tooltip.style.top = "8px";
            };
            hitbox.addEventListener("pointermove", (event) => showAt(event.clientX));
            hitbox.addEventListener("pointerdown", (event) => showAt(event.clientX));
            stage.addEventListener("pointerleave", hide);
        });
    }
    function bindPageActions() {
        bindChartTooltips();
        document.querySelectorAll("[data-chart-window]").forEach((button) => button.addEventListener("click", () => {
            const nextWindow = button.dataset.chartWindow || "5m";
            const alreadyLoaded = nextWindow === "5m" || !!state.chartCache[nextWindow];
            if (state.chartWindow === nextWindow && alreadyLoaded)
                return;
            state.chartWindow = nextWindow;
            delete state.chartError[nextWindow];
            render(); // instantly shows cached points or a loading placeholder, never stale data
            if (nextWindow !== "5m")
                void loadChartHistory(nextWindow);
        }));
        const costForm = document.getElementById("power-cost-form");
        const costResult = document.getElementById("power-cost-result");
        costForm?.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (!costResult)
                return;
            const start = document.getElementById("power-cost-start")?.value || "";
            const end = document.getElementById("power-cost-end")?.value || "";
            const tier = document.getElementById("power-cost-tier")?.value || "1";
            state.powerCostResult = { className: "notice", html: "正在计算…" };
            costResult.className = "notice";
            costResult.textContent = "正在计算…";
            try {
                const result = await api(`/api/power/cost?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}&tier=${encodeURIComponent(tier)}`);
                const bands = Object.values(result.bands || {}).map((band) => `${esc(band.name)} ${fixed(band.kwh, 5)} kWh · ¥${fixed(band.cost_cny, 2)}`).join("；");
                const html = result.available ? `Package 能耗 <strong>${fixed(result.package_kwh, 5)} kWh</strong> · 电费 <strong>¥${fixed(result.package_cost_cny, 2)}</strong> · ${esc(result.start)} 至 ${esc(result.end)}${bands ? `<br><span class="metric-foot">${bands}</span>` : ""}<br><span class="metric-foot">${esc(result.semantics)}</span>` : `该时间段没有有效 Package 采样。<br><span class="metric-foot">${esc(result.semantics)}</span>`;
                state.powerCostResult = { className: "notice", html };
                costResult.innerHTML = html;
            }
            catch (error) {
                const html = esc(error.message || "时间段计算失败");
                state.powerCostResult = { className: "ping-result failure", html };
                costResult.className = "ping-result failure";
                costResult.innerHTML = html;
            }
        });
        const pingForm = document.getElementById("ping-form");
        const target = document.getElementById("ping-target");
        const pingResult = document.getElementById("ping-result");
        target?.addEventListener("input", () => { state.pingTarget = target.value; });
        const nowText = () => new Date().toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
        const runPing = async (value) => {
            if (!target || !pingResult)
                return;
            if (value)
                target.value = value;
            state.pingTarget = target.value;
            const button = pingForm?.querySelector("button");
            if (button)
                button.disabled = true;
            setBanner(pingResult, "pingResult", "ping-result muted", "正在 Ping…");
            try {
                const result = await api("/api/vpn/ping", { method: "POST", body: JSON.stringify({ target: target.value }) });
                setBanner(pingResult, "pingResult", `ping-result ${result.ok ? "success" : "failure"}`, `${pill(result.status)} <strong>${esc(result.target)}</strong> · ${esc(result.detail)}${result.latency_ms == null ? "" : ` · ${fixed(result.latency_ms, 1)} ms`} <span class="metric-foot">· ${esc(nowText())}</span>`);
            }
            catch (error) {
                setBanner(pingResult, "pingResult", "ping-result failure", `${esc(error.message || "Ping 失败")} <span class="metric-foot">· ${esc(nowText())}</span>`);
            }
            finally {
                if (button)
                    button.disabled = false;
            }
        };
        pingForm?.addEventListener("submit", (event) => { event.preventDefault(); runPing(); });
        document.querySelectorAll("[data-ping-target]").forEach((button) => button.addEventListener("click", () => runPing(button.dataset.pingTarget)));
        const search = document.getElementById("vpn-rule-search");
        const applyRuleFilter = () => { if (!search)
            return; const query = search.value.trim().toLowerCase(); state.vpnRuleSearch = search.value; document.querySelectorAll(".vpn-rule-row").forEach((row) => row.classList.toggle("hidden", !!query && !(row.dataset.search || "").includes(query))); };
        search?.addEventListener("input", applyRuleFilter);
        if (state.vpnRuleSearch)
            applyRuleFilter();
        const mihomoResult = document.getElementById("mihomo-control-result");
        const mihomoMutationEnabled = !!document.querySelector("[data-mihomo-select]:not([disabled])");
        document.querySelectorAll("[data-mihomo-group]").forEach((select) => select.addEventListener("change", () => {
            if (!mihomoResult)
                return;
            const group = select.dataset.mihomoGroup || "";
            const node = select.value || "";
            state.vpnSelections[group] = node;
            setBanner(mihomoResult, "mihomoControlResult", "ping-result muted", esc(mihomoMutationEnabled ? `${group} → ${node}，点击“切换”提交。` : `预览：${group} → ${node}；当前只读，不会修改 Mihomo。`));
        }));
        document.querySelectorAll("[data-mihomo-select]").forEach((button) => button.addEventListener("click", async () => {
            const group = button.dataset.mihomoSelect || "";
            const select = Array.from(document.querySelectorAll("[data-mihomo-group]")).find((item) => item.dataset.mihomoGroup === group);
            const node = select?.value || "";
            if (!mihomoResult || !group || !node)
                return;
            button.setAttribute("disabled", "true");
            setBanner(mihomoResult, "mihomoControlResult", "ping-result muted", "正在切换节点…");
            try {
                const result = await api("/api/vpn/mihomo/select", { method: "POST", body: JSON.stringify({ group, node }) });
                setBanner(mihomoResult, "mihomoControlResult", "ping-result success", esc(result.detail || "节点切换请求已发送"));
                await refresh();
            }
            catch (error) {
                setBanner(mihomoResult, "mihomoControlResult", "ping-result failure", esc(error.message || "节点切换失败"));
            }
            finally {
                button.removeAttribute("disabled");
            }
        }));
        document.querySelectorAll("[data-mihomo-rule-toggle]").forEach((button) => button.addEventListener("click", async () => {
            const index = Number(button.dataset.mihomoRuleToggle);
            const disabled = button.dataset.mihomoRuleDisabled === "true";
            button.setAttribute("disabled", "true");
            try {
                const result = await api("/api/vpn/mihomo/rules/toggle", { method: "POST", body: JSON.stringify({ index, disabled }) });
                if (mihomoResult)
                    setBanner(mihomoResult, "mihomoControlResult", "ping-result success", esc(result.detail || "规则运行时状态已更新"));
                await refresh();
            }
            catch (error) {
                if (mihomoResult)
                    setBanner(mihomoResult, "mihomoControlResult", "ping-result failure", esc(error.message || "规则状态更新失败"));
            }
            finally {
                button.removeAttribute("disabled");
            }
        }));
        const draftButton = document.getElementById("mihomo-rule-draft-submit");
        const applyButton = document.getElementById("mihomo-rule-apply");
        const draftInput = document.getElementById("mihomo-rule-draft");
        const draftResult = document.getElementById("mihomo-rule-draft-result");
        draftInput?.addEventListener("input", () => { state.vpnDraft = draftInput.value; });
        draftButton?.addEventListener("click", async () => { if (!draftInput || !draftResult)
            return; draftButton.setAttribute("disabled", "true"); try {
            const result = await api("/api/vpn/mihomo/rules/draft", { method: "POST", body: JSON.stringify({ rules: draftInput.value.split("\n") }) });
            setBanner(draftResult, "mihomoDraftResult", `ping-result ${result.ok ? "success" : "failure"}`, esc(result.ok ? `规则通过校验，共 ${result.count} 条。${result.apply_enabled ? "现在可以保存并重载 Mihomo。" : "当前仍为只读。"}` : (result.errors || []).join("；") || "规则格式无效"));
        }
        catch (error) {
            setBanner(draftResult, "mihomoDraftResult", "ping-result failure", esc(error.message || "规则校验失败"));
        }
        finally {
            draftButton.removeAttribute("disabled");
        } });
        applyButton?.addEventListener("click", async () => { if (!draftInput || !draftResult)
            return; if (!window.confirm("这会备份并写回 Mihomo 配置，然后请求 reload。继续吗？"))
            return; applyButton.setAttribute("disabled", "true"); setBanner(draftResult, "mihomoDraftResult", "ping-result muted", "正在备份、写回并重载 Mihomo…"); try {
            const result = await api("/api/vpn/mihomo/rules/apply", { method: "POST", body: JSON.stringify({ rules: draftInput.value.split("\n") }) });
            state.vpnDraft = null;
            setBanner(draftResult, "mihomoDraftResult", "ping-result success", esc(`${result.detail || "规则已写回"} 备份：${result.backup || "已创建"}`));
            await refresh();
        }
        catch (error) {
            setBanner(draftResult, "mihomoDraftResult", "ping-result failure", esc(error.message || "规则写回失败"));
        }
        finally {
            applyButton.removeAttribute("disabled");
        } });
        const checkUpdatesBtn = document.getElementById("updates-check-btn");
        const applyUpdateBtn = document.getElementById("updates-apply-btn");
        const cancelUpdateBtn = document.getElementById("updates-cancel-btn");
        const rollbackUpdateBtn = document.getElementById("updates-rollback-btn");
        const updateActionResult = document.getElementById("updates-action-result");
        document.querySelectorAll("[data-select-update]").forEach((row) => row.addEventListener("click", () => {
            const target = row.dataset.selectUpdate || "mihomo";
            if (state.selectedUpdateTarget === target)
                return;
            state.selectedUpdateTarget = target;
            state.animateUpdateDetail = true;
            state.updateConfirmPending = false;
            state.updatesActionResult = null;
            render();
        }));
        checkUpdatesBtn?.addEventListener("click", () => { void loadUpdates(true); });
        cancelUpdateBtn?.addEventListener("click", () => { state.updateConfirmPending = false; render(); });
        applyUpdateBtn?.addEventListener("click", async () => {
            const target = applyUpdateBtn.dataset.updateTarget === "tailscale" ? "tailscale" : "mihomo";
            const targetVersion = applyUpdateBtn.dataset.targetVersion || "";
            if (!state.updateConfirmPending) {
                state.updateConfirmPending = true;
                const confirmHint = target === "tailscale"
                    ? `请再次点击红色按钮确认更新 Tailscale 至 ${esc(targetVersion || "最新版本")}（将备份当前 .deb、保留配置并重启 tailscaled，期间隧道会短暂断连几秒）。`
                    : `请再次点击红色按钮确认下载并更新至 ${esc(targetVersion || "最新版本")}（将校验 SHA256、预检配置并自动备份）。`;
                setBanner(updateActionResult, "updatesActionResult", "ping-result muted", confirmHint);
                render();
                return;
            }
            state.updateConfirmPending = false;
            state.updateJob = { target, running: true, done: false, ok: null, stage: "fetch_release", step: 1, total_steps: 6, message: "正在启动更新任务…", percent: 5 };
            setBanner(updateActionResult, "updatesActionResult", "ping-result muted", "正在下载并安装，下方可查看实时进度…");
            render();
            try {
                const res = await api(`/api/updates/${target}/apply`, { method: "POST", body: JSON.stringify({ target_version: targetVersion || null }) });
                if (res.job)
                    state.updateJob = res.job;
                render();
                startUpdatePolling(target);
            }
            catch (error) {
                state.updateJob = null;
                setBanner(updateActionResult, "updatesActionResult", "ping-result failure", esc(error.message || "启动更新失败"));
                render();
            }
        });
        rollbackUpdateBtn?.addEventListener("click", async () => {
            const target = rollbackUpdateBtn.dataset.updateTarget === "tailscale" ? "tailscale" : "mihomo";
            rollbackUpdateBtn.disabled = true;
            setBanner(updateActionResult, "updatesActionResult", "ping-result muted", `正在恢复备份并重启 ${target === "tailscale" ? "Tailscale" : "Mihomo"}…`);
            try {
                const res = await api(`/api/updates/${target}/rollback`, { method: "POST", body: "{}" });
                setBanner(updateActionResult, "updatesActionResult", "ping-result success", esc(res.detail || "已回滚并重启"));
                await loadUpdates(true);
            }
            catch (error) {
                setBanner(updateActionResult, "updatesActionResult", "ping-result failure", esc(error.message || "回滚失败"));
            }
            finally {
                rollbackUpdateBtn.disabled = false;
            }
        });
    }
    function syncNavigation() {
        const page = state.page;
        document.querySelectorAll("[data-page]").forEach((item) => item.classList.toggle("active", item.dataset.page === page));
        const more = $("mobile-more-button");
        const morePage = ["system", "storage", "network", "services", "apps", "updates"].includes(page);
        more.classList.toggle("active", morePage);
    }
    function enhanceMobileTables() {
        document.querySelectorAll("#page-content table").forEach((table) => {
            if (table.classList.contains("vpn-groups-table"))
                return;
            table.classList.add("responsive-table");
            const labels = Array.from(table.querySelectorAll("thead th")).map((cell) => cell.textContent?.trim() || "字段");
            table.querySelectorAll("tbody tr").forEach((row) => row.querySelectorAll("td").forEach((cell, index) => {
                if (!cell.dataset.label && labels[index])
                    cell.dataset.label = labels[index];
            }));
        });
    }
    function closeMoreSheet() {
        const sheet = $("mobile-more-sheet");
        const trigger = $("mobile-more-button");
        const wasOpen = !sheet.hidden;
        sheet.hidden = true;
        trigger.setAttribute("aria-expanded", "false");
        document.body.classList.remove("sheet-open");
        if (wasOpen)
            trigger.focus();
    }
    function openMoreSheet() {
        const sheet = $("mobile-more-sheet");
        const trigger = $("mobile-more-button");
        sheet.hidden = false;
        trigger.setAttribute("aria-expanded", "true");
        document.body.classList.add("sheet-open");
        window.setTimeout(() => sheet.querySelector("[data-more-close]")?.focus(), 0);
    }
    let updatePollTimer = null;
    function stopUpdatePolling() {
        if (updatePollTimer !== null) {
            window.clearInterval(updatePollTimer);
            updatePollTimer = null;
        }
    }
    function startUpdatePolling(target = "mihomo") {
        stopUpdatePolling();
        updatePollTimer = window.setInterval(async () => {
            try {
                const res = await api(`/api/updates/${target}/progress`);
                if (res.job) {
                    state.updateJob = res.job;
                    if (res.job.done) {
                        stopUpdatePolling();
                        state.updatesActionResult = {
                            className: `ping-result ${res.job.ok ? "success" : "failure"}`,
                            html: esc(res.job.detail || res.job.message || (res.job.ok ? "更新完成" : "更新失败")),
                        };
                        if (state.page === "updates")
                            render();
                        await loadUpdates(true);
                        return;
                    }
                    if (state.page === "updates")
                        render();
                }
            }
            catch {
                // Keep polling while service reloads.
            }
        }, 500);
    }
    async function loadUpdates(force = false) {
        if (state.updatesLoading)
            return;
        state.updatesLoading = true;
        if (state.page === "updates")
            render();
        try {
            state.updatesData = await api(force ? "/api/updates/check" : "/api/updates", force ? { method: "POST", body: "{}" } : {});
            const runningJob = state.updatesData?.helper?.job;
            if (runningJob && runningJob.running) {
                state.updateJob = runningJob;
                startUpdatePolling();
            }
        }
        catch (error) {
            if (state.page === "updates")
                setBanner(document.getElementById("updates-action-result"), "updatesActionResult", "ping-result failure", esc(error?.message || "检查更新失败"));
        }
        finally {
            state.updatesLoading = false;
            if (state.page === "updates" && !tooltipVisible())
                render();
        }
    }
    async function loadApps() {
        if (state.appsLoading)
            return;
        state.appsLoading = true;
        try {
            state.appsData = await api("/api/apps");
        }
        catch {
            // Keep placeholder if /api/apps is not yet available.
        }
        finally {
            state.appsLoading = false;
            if (state.page === "apps" && !tooltipVisible())
                render();
        }
    }
    function navigate(page) { state.page = page; closeMoreSheet(); syncNavigation(); render(); window.scrollTo({ top: 0, behavior: "auto" }); if (page === "updates" && !state.updatesData)
        void loadUpdates(false); if (page === "apps" && !state.appsData)
        void loadApps(); }
    function render() { if (!state.data)
        return; chartPayloads = {}; chartCounter = 0; $("page-eyebrow").textContent = titles[state.page][0]; $("page-title").textContent = titles[state.page][1]; $("page-subtitle").textContent = titles[state.page][2]; $("page-content").innerHTML = pageContent(state.page, state.data); enhanceMobileTables(); const alertCount = String(state.data.alerts?.length || 0); $("nav-alert-count").textContent = alertCount; $("mobile-alert-count").textContent = alertCount; $("last-updated").textContent = state.data.timestamp ? `更新于 ${new Date(state.data.timestamp).toLocaleTimeString()}` : "等待采集…"; syncNavigation(); bindPageActions(); }
    const CHART_CACHE_TTL_MS = { "1h": 15000, "6h": 45000, "24h": 60000 };
    const chartInflight = {};
    async function loadChartHistory(windowKey) {
        const cached = state.chartCache[windowKey];
        if (cached && Date.now() - cached.at < (CHART_CACHE_TTL_MS[windowKey] ?? 30000))
            return;
        if (chartInflight[windowKey])
            return;
        chartInflight[windowKey] = true;
        try {
            const result = await api(`/api/history?window=${encodeURIComponent(windowKey)}`);
            if (Array.isArray(result.points)) {
                state.chartCache[windowKey] = { points: result.points, at: Date.now() };
                delete state.chartError[windowKey];
            }
        }
        catch (error) {
            // Keep already cached points on a background refresh failure; only surface errors when nothing is shown yet.
            if (!state.chartCache[windowKey])
                state.chartError[windowKey] = error?.message || "请求失败";
        }
        finally {
            chartInflight[windowKey] = false;
            if (state.chartWindow === windowKey && !tooltipVisible())
                render();
        }
    }
    function tooltipVisible() { return !!document.querySelector(".chart-tooltip:not([hidden])"); }
    async function refresh() {
        try {
            state.data = await api("/api/overview");
            // Never let a slow history request delay the regular 5 s dashboard refresh.
            if (state.chartWindow !== "5m")
                void loadChartHistory(state.chartWindow);
            // Do not redraw under the cursor while the user is reading a hover tooltip.
            if (!tooltipVisible())
                render();
        }
        catch (error) {
            if (state.authenticated)
                $("last-updated").textContent = error.message;
        }
    }
    function refreshNow() {
        Object.values(state.chartCache).forEach((entry) => { entry.at = 0; });
        return refresh();
    }
    $("login-form").addEventListener("submit", async (event) => { event.preventDefault(); $("login-error").textContent = ""; try {
        await api("/api/auth/login", { method: "POST", body: JSON.stringify({ username: $("username").value, password: $("password").value }) });
        state.authenticated = true;
        loginView(false);
        await refresh();
    }
    catch (error) {
        $("login-error").textContent = error.message;
    } });
    document.querySelectorAll("[data-page]").forEach((item) => item.addEventListener("click", () => navigate(item.dataset.page || "overview")));
    $("mobile-more-button").addEventListener("click", () => { const sheet = $("mobile-more-sheet"); sheet.hidden ? openMoreSheet() : closeMoreSheet(); });
    document.querySelectorAll("[data-more-close]").forEach((item) => item.addEventListener("click", closeMoreSheet));
    document.addEventListener("keydown", (event) => { if (event.key === "Escape")
        closeMoreSheet(); });
    $("refresh-button").addEventListener("click", refreshNow);
    $("mobile-refresh-button").addEventListener("click", refreshNow);
    $("logout-button").addEventListener("click", () => logout(true));
    $("mobile-logout-button").addEventListener("click", () => logout(true));
    api("/api/auth/me").then(() => { state.authenticated = true; loginView(false); return refresh(); }).catch(() => loginView(true));
    setInterval(() => { if (state.authenticated)
        refresh(); }, 5000);
})();
