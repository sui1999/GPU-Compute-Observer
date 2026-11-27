const state = {
  period: "7d",
  serverFilter: "all",
  dashboard: null,
  loading: false,
  pending: false,
  reloadTimer: null,
};
const serversElement = document.querySelector("#servers");
const summaryElement = document.querySelector("#summary");
const errorElement = document.querySelector("#error");
const updatedElement = document.querySelector("#updated");
const refreshButton = document.querySelector("#refresh");
const dialog = document.querySelector("#history-dialog");
const diskDialog = document.querySelector("#disk-dialog");
const diskContentElement = document.querySelector("#disk-content");
const diskTitleElement = document.querySelector("#disk-title");
const serverFilterElement = document.querySelector("#server-filter");

const escapeHtml = (value) => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

const clamp = (value) => Math.max(0, Math.min(100, Number(value) || 0));
const percent = (used, total) => total ? clamp(used * 100 / total) : 0;
const gigabytes = (bytes) => `${(Number(bytes || 0) / 1024 ** 3).toFixed(1)} GB`;
const storageSize = (bytes) => {
  const value = Number(bytes || 0);
  return value >= 1024 ** 4
    ? `${(value / 1024 ** 4).toFixed(1)} TB`
    : gigabytes(value);
};
const MIN_VISIBLE_DISK_BYTES = 100 * 1024 ** 3;
const localTime = (value) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "从未";

function elapsed(value) {
  if (!value) return "未知";
  const seconds = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (seconds < 60) return `${Math.floor(seconds)} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
  return `${Math.floor(seconds / 86400)} 天`;
}

function metric(label, value, detail, tooltip = "", className = "") {
  const level = value >= 90 ? "hot" : value >= 75 ? "warn" : "";
  const title = tooltip ? ` title="${escapeHtml(tooltip)}"` : "";
  const classes = `metric${className ? ` ${className}` : ""}`;
  return `<div class="${classes}"${title}>
    <div class="metric-row"><span title="${escapeHtml(label)}">${escapeHtml(label)}</span><strong>${escapeHtml(detail)}</strong></div>
    <div class="bar"><i class="${level}" style="width:${clamp(value)}%"></i></div>
  </div>`;
}

function visibleDisks(system) {
  if (!system) return [];
  const allDisks = system.disks?.length ? system.disks : [{
    mount: system.disk_mount,
    source: "legacy",
    filesystem: "unknown",
    used_bytes: system.disk_used_bytes,
    total_bytes: system.disk_total_bytes,
  }];
  return allDisks.filter((disk) => Number(disk.total_bytes) > MIN_VISIBLE_DISK_BYTES);
}

function storageTotals(disks) {
  const physicalDisks = new Map();
  disks.forEach((disk) => {
    const source = disk.source && disk.source !== "unknown" && disk.source !== "legacy"
      ? disk.source
      : disk.mount;
    const key = `${source}|${disk.total_bytes}`;
    if (!physicalDisks.has(key)) physicalDisks.set(key, disk);
  });
  return [...physicalDisks.values()].reduce((total, disk) => ({
    used: total.used + Number(disk.used_bytes || 0),
    capacity: total.capacity + Number(disk.total_bytes || 0),
  }), { used: 0, capacity: 0 });
}

function systemMetrics(serverId, serverName, system) {
  if (!system) return `<div class="resource-strip"><div class="system-empty empty">等待主机指标</div></div>`;
  const memory = percent(system.memory_used_bytes, system.memory_total_bytes);
  const disks = visibleDisks(system);
  const totals = storageTotals(disks);
  const storagePercent = percent(totals.used, totals.capacity);
  const storageLevel = storagePercent >= 90 ? "hot" : storagePercent >= 75 ? "warn" : "";
  return `<div class="resource-strip">
    <section class="compute-panel" aria-label="CPU 与内存">
      <div class="resource-title"><span class="resource-icon">▦</span><h3>CPU 与内存</h3></div>
      <div class="compute-grid">
        ${metric("CPU", system.cpu_percent, `${Number(system.cpu_percent).toFixed(1)}%`)}
        ${metric("内存", memory, `${gigabytes(system.memory_used_bytes)} / ${gigabytes(system.memory_total_bytes)}`)}
      </div>
    </section>
    <section class="storage-panel" aria-label="磁盘存储汇总">
      <div class="resource-title"><span class="resource-icon">▤</span><h3>磁盘存储 <small>容量大于 100 GB</small></h3></div>
      <div class="storage-summary">
        <span><strong>${disks.length}</strong> 个挂载点</span>
        <span>总使用量 <strong>${storageSize(totals.used)} / ${storageSize(totals.capacity)}</strong></span>
      </div>
      <div class="bar" title="磁盘总使用率 ${storagePercent.toFixed(1)}%"><i class="${storageLevel}" style="width:${storagePercent}%"></i></div>
      <button class="disk-button" data-disk-server="${escapeHtml(serverId)}" data-disk-label="${escapeHtml(serverName)}">查看磁盘详情 →</button>
    </section>
  </div>`;
}

function diskDetails(system) {
  if (!system) return '<div class="empty">尚未收到主机磁盘数据</div>';
  const disks = visibleDisks(system);
  const diskMetrics = disks.map((disk) => {
    const diskPercent = percent(disk.used_bytes, disk.total_bytes);
    const mode = disk.read_only ? "只读" : "读写";
    return metric(
      disk.mount,
      diskPercent,
      `${gigabytes(disk.used_bytes)} / ${gigabytes(disk.total_bytes)}`,
      `${disk.source || "unknown"} · ${disk.filesystem || "unknown"} · ${mode}`,
      "disk-metric",
    );
  }).join("");
  const diskContent = diskMetrics || '<div class="disk-empty">没有容量大于 100 GB 的磁盘</div>';
  return `<section class="disk-dialog-body" aria-label="磁盘挂载点">
    <div class="section-heading">
      <h3>磁盘挂载点</h3>
      <span>完整路径 · 仅显示容量大于 100 GB</span>
    </div>
    <div class="disk-grid">${diskContent}</div>
  </section>`;
}

function processList(processes) {
  if (!processes?.length) return "";
  return `<ul class="processes">${processes.map((process) => `
    <li title="PID ${escapeHtml(process.pid)} · ${escapeHtml(process.started_at ? localTime(process.started_at) : "启动时间未知")}">
      <code>${escapeHtml(process.user)} · ${escapeHtml(process.name)}</code>
      <span>${escapeHtml(process.used_memory_mb)} MB</span>
    </li>`).join("")}</ul>`;
}

function gpuCard(serverId, gpu) {
  const labels = { idle: "空闲", busy: "使用中", offline: "离线" };
  const memoryPercent = percent(gpu.memory_used_mb, gpu.memory_total_mb);
  const stats = gpu.stats || {};
  return `<article class="gpu">
    <div class="gpu-top">
      <div class="gpu-title"><h3>GPU ${escapeHtml(gpu.index)}</h3><span class="gpu-name">${escapeHtml(gpu.name)}</span></div>
      <span class="badge ${escapeHtml(gpu.status)}">${labels[gpu.status] || escapeHtml(gpu.status)}</span>
    </div>
    <div class="gpu-primary">
      ${metric("GPU 使用率", gpu.utilization, `${escapeHtml(gpu.utilization)}%`, "", "gpu-metric")}
      ${metric("显存", memoryPercent, `${(gpu.memory_used_mb / 1024).toFixed(1)} / ${(gpu.memory_total_mb / 1024).toFixed(1)} GB`, "", "gpu-metric")}
    </div>
    <div class="gpu-details">
      <div class="gpu-secondary">
        <span>温度 <b>${gpu.temperature_c == null ? "—" : `${escapeHtml(gpu.temperature_c)} °C`}</b></span>
        <span>功耗 <b>${gpu.power_w == null ? "—" : `${Number(gpu.power_w).toFixed(0)} W`}</b></span>
        <span>忙碌率 <b>${escapeHtml(stats.busy_percent ?? 0)}%</b></span>
        <span>平均利用率 <b>${escapeHtml(stats.avg_utilization ?? 0)}%</b></span>
        <span>等效 GPU 时 <b>${escapeHtml(stats.effective_gpu_hours ?? 0)} h</b></span>
        <span>状态持续 <b>${elapsed(gpu.state_since)}</b></span>
      </div>
      ${processList(gpu.processes)}
      <button class="history-button" data-server="${escapeHtml(serverId)}" data-uuid="${escapeHtml(gpu.uuid)}" data-label="${escapeHtml(`GPU ${gpu.index} · ${gpu.name}`)}">查看 24 小时曲线 →</button>
    </div>
  </article>`;
}

function networkLoginLine(system) {
  const login = system?.network_login;
  if (!login) return "校园网认证：等待 Agent 检测";
  if (login.status === "unavailable") {
    return "校园网认证：lgn 命令不可用";
  }
  if (login.status !== "ok") {
    return "校园网认证：检测失败";
  }
  const protocolStatus = (protocol, user) => user
    ? `${protocol} 已登录（账号：${user}）`
    : `${protocol} 未登录`;
  return `校园网认证：${protocolStatus("IPv4", login.ipv4_user)} · ${protocolStatus("IPv6", login.ipv6_user)}`;
}

function serverCard(server) {
  const owners = server.owners?.length ? ` · ${server.owners.join("、")}` : "";
  const address = server.ip_report_hostname
    ? ` · ${server.lan_ip || "IP待报告"}`
    : (server.lan_ip ? ` · ${server.lan_ip}` : "");
  const inventory = server.gpu_count ? `已发现 ${server.gpus?.length || 0}/${server.gpu_count} 卡` : "";
  const subtitle = `${server.device || "GPU 服务器"}${address}${owners}`;
  const ipReportTime = server.ip_report_hostname
    ? `IP 获取时间：${localTime(server.ip_report_last_echo)}${server.ip_report_stale ? "（报告超时）" : ""}`
    : "";
  const agentReportTime = `GPU 指标上报：${localTime(server.last_seen)}`;
  const stateLine = `${server.hostname || server.id} · ${agentReportTime}`;
  const metadata = [ipReportTime, networkLoginLine(server.system), stateLine].filter(Boolean);
  return `<article class="server ${server.online ? "online" : "offline"}">
    <header class="server-head">
      <div class="server-identity">
        <div class="server-title"><span class="dot"></span><h2>${escapeHtml(server.name || server.id)}</h2><span class="online-badge">${server.online ? "◎ 在线" : "○ 离线"}</span></div>
        <p class="server-subtitle">${escapeHtml(subtitle)}</p>
        <p class="server-inventory">${escapeHtml(inventory)}</p>
      </div>
      <div class="server-connectivity">${metadata.map((item) => `<p>${escapeHtml(item)}</p>`).join("")}</div>
      ${systemMetrics(server.id, server.name || server.id, server.system)}
    </header>
    <div class="gpu-section-heading"><span>GPU 设备</span><strong>(${server.gpus?.length || 0}/${server.gpu_count || server.gpus?.length || 0})</strong></div>
    <div class="gpu-grid">
      ${server.gpus?.length ? server.gpus.map((gpu) => gpuCard(server.id, gpu)).join("") : '<div class="empty">尚未收到 GPU 数据</div>'}
    </div>
  </article>`;
}

function render(data) {
  const allServers = data.servers || [];
  if (!allServers.some((server) => server.id === state.serverFilter)) state.serverFilter = "all";
  serverFilterElement.innerHTML = [{id: "all", name: "总览"}, ...allServers].map((server) =>
    `<button type="button" class="${server.id === state.serverFilter ? 'active' : ''}" data-server-filter="${escapeHtml(server.id)}" aria-pressed="${server.id === state.serverFilter}">${escapeHtml(server.name || server.id)}</button>`
  ).join("");
  const servers = state.serverFilter === "all"
    ? allServers
    : allServers.filter((server) => server.id === state.serverFilter);
  const gpus = servers.flatMap((server) => server.gpus || []);
  const expectedGpus = servers.reduce((total, server) => total + Number(server.gpu_count || 0), 0);
  const online = servers.filter((server) => server.online).length;
  const busy = gpus.filter((gpu) => gpu.status === "busy").length;
  const idle = gpus.filter((gpu) => gpu.status === "idle").length;
  summaryElement.innerHTML = [
    [online, `在线服务器 / ${servers.length}`, "▤", "cyan"],
    [`${gpus.length}/${expectedGpus || gpus.length}`, "已发现 / 预期 GPU", "▦", "blue"],
    [busy, "使用中", "▷", "green"],
    [idle, "空闲", "▣", "blue"],
  ].map(([value, label, icon, tone]) => `<div class="summary-item ${tone}">
    <span class="summary-icon" aria-hidden="true">${icon}</span>
    <div><strong>${value}</strong><span>${label}</span></div>
  </div>`).join("");
  serversElement.innerHTML = servers.length
    ? servers.map(serverCard).join("")
    : '<div class="empty">当前筛选的服务器不在清单中</div>';
  updatedElement.textContent = localTime(data.generated_at);
}

async function loadDashboard() {
  if (state.loading) {
    state.pending = true;
    return;
  }
  state.loading = true;
  refreshButton.disabled = true;
  try {
    const response = await fetch(`/api/v1/dashboard?period=${encodeURIComponent(state.period)}`, { cache: "no-store" });
    if (!response.ok) throw new Error(`服务返回 HTTP ${response.status}`);
    state.dashboard = await response.json();
    render(state.dashboard);
    errorElement.hidden = true;
  } catch (error) {
    errorElement.textContent = `监控数据读取失败：${error.message}`;
    errorElement.hidden = false;
  } finally {
    state.loading = false;
    refreshButton.disabled = false;
    if (state.pending) {
      state.pending = false;
      scheduleDashboardReload();
    }
  }
}

function scheduleDashboardReload() {
  if (document.hidden) return;
  clearTimeout(state.reloadTimer);
  state.reloadTimer = setTimeout(loadDashboard, 100);
}

function connectDashboardEvents() {
  const events = new EventSource("/api/v1/events");
  events.addEventListener("dashboard", scheduleDashboardReload);
  events.addEventListener("ready", scheduleDashboardReload);
}

function chart(points) {
  if (!points.length) return '<div class="empty">最近 24 小时暂无采样</div>';
  const width = 700;
  const height = 220;
  const pad = 30;
  const usableWidth = width - pad * 2;
  const usableHeight = height - pad * 2;
  const coords = points.map((point, index) => ({
    x: pad + (points.length === 1 ? 0 : index * usableWidth / (points.length - 1)),
    y: pad + usableHeight * (1 - clamp(point.utilization) / 100),
  }));
  const line = coords.map((point, index) => `${index ? "L" : "M"}${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(" ");
  const area = `${line} L${coords.at(-1).x.toFixed(1)},${height - pad} L${coords[0].x.toFixed(1)},${height - pad} Z`;
  const grid = [0, 25, 50, 75, 100].map((value) => {
    const y = pad + usableHeight * (1 - value / 100);
    return `<line class="grid" x1="${pad}" y1="${y}" x2="${width - pad}" y2="${y}"/><text x="2" y="${y + 3}">${value}%</text>`;
  }).join("");
  return `<svg class="chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="最近 24 小时 GPU 使用率曲线">${grid}<path class="area" d="${area}"/><path class="line" d="${line}"/></svg>
    <p>从 ${localTime(points[0].time)} 到 ${localTime(points.at(-1).time)}，共 ${points.length} 个聚合点。</p>`;
}

async function openHistory(button) {
  document.querySelector("#history-title").textContent = button.dataset.label;
  const content = document.querySelector("#history-content");
  content.textContent = "正在加载…";
  dialog.showModal();
  try {
    const endpoint = `/api/v1/history/${encodeURIComponent(button.dataset.server)}/${encodeURIComponent(button.dataset.uuid)}?hours=24`;
    const response = await fetch(endpoint, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    content.innerHTML = chart((await response.json()).points || []);
  } catch (error) {
    content.innerHTML = `<div class="error">历史数据读取失败：${escapeHtml(error.message)}</div>`;
  }
}

function openDiskDetails(button) {
  const server = state.dashboard?.servers?.find((item) => item.id === button.dataset.diskServer);
  if (!server) return;
  diskTitleElement.textContent = `${button.dataset.diskLabel || server.name || server.id} · 磁盘详情`;
  diskContentElement.innerHTML = diskDetails(server.system);
  diskDialog.showModal();
}

document.querySelectorAll("[data-period]").forEach((button) => {
  button.addEventListener("click", () => {
    state.period = button.dataset.period;
    document.querySelectorAll("[data-period]").forEach((item) => item.classList.toggle("active", item === button));
    loadDashboard();
  });
});
serverFilterElement.addEventListener("click", (event) => {
  const button = event.target.closest("[data-server-filter]");
  if (!button || !serverFilterElement.contains(button)) return;
  state.serverFilter = button.dataset.serverFilter;
  serverFilterElement.querySelectorAll("[data-server-filter]").forEach((item) => {
    const active = item === button;
    item.classList.toggle("active", active);
    item.setAttribute("aria-pressed", String(active));
  });
  if (state.dashboard) render(state.dashboard);
});
refreshButton.addEventListener("click", loadDashboard);
serversElement.addEventListener("click", (event) => {
  const diskButton = event.target.closest(".disk-button");
  if (diskButton) {
    openDiskDetails(diskButton);
    return;
  }
  const button = event.target.closest(".history-button");
  if (button) openHistory(button);
});
document.querySelector("#history-close").addEventListener("click", () => dialog.close());
dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
document.querySelector("#disk-close").addEventListener("click", () => diskDialog.close());
diskDialog.addEventListener("click", (event) => { if (event.target === diskDialog) diskDialog.close(); });

loadDashboard();
connectDashboardEvents();
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) loadDashboard();
});
setInterval(() => { if (!document.hidden) loadDashboard(); }, 60_000);
