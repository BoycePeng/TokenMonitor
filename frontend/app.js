/**
 * TokenMonitor Frontend App
 *
 * Architecture:
 *   1. Toast notification system (showToast)
 *   2. Constants & global state
 *   3. Browser state management (multi-provider tabs, inner pages)
 *   4. Auth state & login flow (token management, login polling)
 *   5. Navigation (page switching)
 *   6. Auth-aware fetch wrapper (401 handling)
 *   7. Capture trigger & status polling
 *   8. Dashboard data fetchers (CodeBuddy, GLM, Bailian)
 *   9. Capture logs display
 *  10. History tables with pagination
 *  11. Members table
 *  12. XSS-safe DOM helpers
 *  13. Flip card interaction (platform management cards)
 *  14. Embedded browser API (launch, close, status)
 *  15. Browser status polling
 *  16. Browser page: Canvas + WebSocket streaming
 *  17. Canvas input forwarding (mouse, keyboard, wheel)
 *  18. Browser toolbar controls
 *  19. GLM config (settings page)
 *  20. GLM & Bailian capture triggers
 *  21. Helper utilities (formatNum, formatTime, setBar, etc.)
 *  22. Auto-refresh loop
 *  23. Settings management
 *  24. Initialization (checkAuth)
 */

// ========== Toast Notification ==========
function showToast(message, type = 'error') {
  let container = document.getElementById('toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toast-container';
    container.style.cssText = 'position:fixed;top:20px;right:20px;z-index:10000;display:flex;flex-direction:column;gap:8px;';
    document.body.appendChild(container);
  }
  const toast = document.createElement('div');
  toast.style.cssText = `padding:12px 20px;border-radius:8px;color:#fff;font-size:14px;max-width:360px;word-break:break-word;opacity:1;transition:opacity 0.3s;${type === 'error' ? 'background:#c62828;' : type === 'success' ? 'background:#2e7d32;' : 'background:#424242;'}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => { toast.style.opacity = '0'; setTimeout(() => toast.remove(), 300); }, 3000);
}

const REFRESH_INTERVAL = 15;

// HTTP 状态码
const HTTP_UNAUTHORIZED = 401;

// 轮询间隔 (ms)
const LOGIN_POLL_INTERVAL = 3000;
const CAPTURE_STATUS_POLL_INTERVAL = 5000;
const BROWSER_STATUS_POLL_INTERVAL = 5000;

let captureInterval = REFRESH_INTERVAL;
let countdown = REFRESH_INTERVAL;
let historyPage = 0;
const HISTORY_PAGE_SIZE = 20;
let refreshTimer = null;
let loginPollTimer = null;
let _pollTimer = null;

// ========== Browser State ==========
let browserProvider = 'codebuddy';
let browserPollTimer = null;
const browserInstances = {};
const _wsReconnectAttempts = {};
const _wsReconnectTimers = {};
const WS_MAX_RECONNECT = 3;
const WS_RECONNECT_BASE_DELAY = 1000;

function getBrowserInst(provider) {
  if (!browserInstances[provider]) {
    browserInstances[provider] = { ws: null, connected: false, provider, currentPage: 'main', minimized: false };
  }
  return browserInstances[provider];
}

// ========== Browser Provider Switching ==========
function switchBrowserProvider(provider) {
  browserProvider = provider;
  document.querySelectorAll('.browser-tab').forEach(tab => tab.classList.toggle('active', tab.dataset.provider === provider));
  document.querySelectorAll('.browser-tab-pane').forEach(pane => pane.classList.toggle('active', pane.dataset.provider === provider));
  checkAndConnectBrowser(provider);
}

document.querySelectorAll('.browser-tab').forEach(tab => {
  tab.addEventListener('click', () => switchBrowserProvider(tab.dataset.provider));
});

// ========== Inner Page Tabs ==========
function switchInnerPage(provider, pageId) {
  const inst = getBrowserInst(provider);
  inst.currentPage = pageId;
  const tabContainer = document.querySelector(`.inner-page-tabs[data-provider="${provider}"]`);
  if (tabContainer) {
    tabContainer.querySelectorAll('.inner-page-tab').forEach(tab => tab.classList.toggle('active', tab.dataset.page === pageId));
  }
  const pageUrl = getPageUrl(provider, pageId);
  if (pageUrl) sendBrowserNavigate(provider, 'goto', pageUrl);
}

function getPageUrl(provider, pageId) {
  const urls = {
    'codebuddy': { 'main': 'https://www.codebuddy.ai/enterprise/usage' },
    'glm': { 'main': 'https://open.bigmodel.cn/' },
    'bailian': { 'main': 'https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/token-plan', 'coding-plan': 'https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan', 'ram-login': 'https://signin.aliyun.com/login.htm' },
  };
  return urls[provider]?.[pageId] || null;
}

function addInnerPage(provider, title, url) {
  const tabContainer = document.querySelector(`.inner-page-tabs[data-provider="${provider}"]`);
  if (!tabContainer) return;
  const pageId = 'page-' + Date.now();
  const addBtn = tabContainer.querySelector('.inner-page-add');
  const tab = document.createElement('button');
  tab.className = 'inner-page-tab';
  tab.dataset.provider = provider;
  tab.dataset.page = pageId;
  // 使用 DOM 操作避免 XSS（title 来自用户输入）
  const dotSpan = document.createElement('span');
  dotSpan.className = 'page-dot';
  const titleSpan = document.createElement('span');
  titleSpan.className = 'page-title';
  titleSpan.textContent = title || '新页面';
  const closeSpan = document.createElement('span');
  closeSpan.className = 'page-close';
  closeSpan.dataset.provider = provider;
  closeSpan.dataset.page = pageId;
  closeSpan.title = '关闭';
  closeSpan.textContent = '×';
  tab.appendChild(dotSpan);
  tab.appendChild(titleSpan);
  tab.appendChild(closeSpan);
  tabContainer.insertBefore(tab, addBtn);
  const inst = getBrowserInst(provider);
  if (!inst.pageUrls) inst.pageUrls = {};
  inst.pageUrls[pageId] = url || '';
  tab.addEventListener('click', (e) => { if (e.target.classList.contains('page-close')) return; switchInnerPage(provider, pageId); });
  tab.querySelector('.page-close').addEventListener('click', (e) => { e.stopPropagation(); removeInnerPage(provider, pageId); });
  switchInnerPage(provider, pageId);
}

function removeInnerPage(provider, pageId) {
  const tabContainer = document.querySelector(`.inner-page-tabs[data-provider="${provider}"]`);
  if (!tabContainer) return;
  const tab = tabContainer.querySelector(`.inner-page-tab[data-page="${pageId}"]`);
  if (!tab) return;
  if (tab.classList.contains('active')) switchInnerPage(provider, 'main');
  tab.remove();
}

document.querySelectorAll('.inner-page-tab').forEach(tab => {
  tab.addEventListener('click', (e) => { if (e.target.classList.contains('page-close')) return; switchInnerPage(tab.dataset.provider, tab.dataset.page); });
});
document.querySelectorAll('.inner-page-tab .page-close').forEach(btn => {
  btn.addEventListener('click', (e) => { e.stopPropagation(); removeInnerPage(btn.dataset.provider, btn.dataset.page); });
});
document.querySelectorAll('.inner-page-add').forEach(btn => {
  btn.addEventListener('click', () => {
    const provider = btn.dataset.provider;
    const url = prompt('请输入要打开的 URL:');
    if (url) {
      try { new URL(url); } catch { showToast('请输入有效的 URL（如 https://example.com）'); return; }
      addInnerPage(provider, url.replace(/^https?:\/\//, '').slice(0, 30), url);
    }
  });
});

// ========== Auth State ==========
let activeProvider = null;

function getToken() { return localStorage.getItem('tm_token'); }
function setToken(token) { localStorage.setItem('tm_token', token); }
function clearToken() { localStorage.removeItem('tm_token'); localStorage.removeItem('tm_provider'); }
function getProvider() { return localStorage.getItem('tm_provider'); }
function setProvider(p) { localStorage.setItem('tm_provider', p); }

function showLogin() {
  // 登录页面已移除，直接跳转到仪表盘
  showDashboard();
}

function showDashboard() {
  document.getElementById('app-shell').classList.remove('hidden');
  if (loginPollTimer) { clearInterval(loginPollTimer); loginPollTimer = null; }
  loadSettings();
  fetchLatest();
  fetchGLMLatest();
  fetchBailianLatest();
  fetchCaptureLogs();
  startRefreshLoop();
  startBrowserStatusPoll();
  triggerCapture();
}

function showWaiting() {
  // 登录等待页面已移除，直接跳转到仪表盘
  showDashboard();
}

function checkAuth() {
  // 跳过登录页面，直接进入仪表盘
  showDashboard();
}

// ========== Login Flow (removed - login overlay deleted) ==========

document.getElementById('btn-capture').addEventListener('click', async () => {
  const btn = document.getElementById('btn-capture');
  btn.disabled = true; btn.innerHTML = '<span class="material-symbols-outlined text-[16px]">hourglass_empty</span> 采集中...';
  await triggerCapture();
  setTimeout(() => { btn.disabled = false; btn.innerHTML = '<span class="material-symbols-outlined text-[16px]">sync</span> 立即采集'; }, 3000);
});

// ========== Navigation ==========
document.querySelectorAll('.nav-item').forEach(item => {
  item.addEventListener('click', () => {
    document.querySelectorAll('.nav-item').forEach(n => { n.classList.remove('active'); n.classList.add('text-on-surface-variant'); });
    item.classList.add('active'); item.classList.remove('text-on-surface-variant');
    const page = item.dataset.page;
    document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
    document.getElementById('page-' + page).classList.add('active');
    if (page === 'history') switchHistoryTab(currentHistoryTab);
    if (page === 'members') loadMembers();
    if (page === 'platform') initBrowserPage();
    if (page === 'settings') loadGLMConfig();
  });
});

// ========== Auth-aware fetch ==========
let _isLoggingOut = false;

async function authFetch(url, opts = {}) {
  const token = getToken();
  const headers = { ...(opts.headers || {}) };
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const res = await fetch(url, { ...opts, headers });
  if (res.status === HTTP_UNAUTHORIZED && !_isLoggingOut) {
    console.warn('Unauthorized response received, ignoring (login removed)');
  }
  return res;
}

// ========== Capture Trigger ==========
async function triggerCapture() {
  // 采集开始时所有卡片设为更新中（黄色）
  setCardStatus('cb-dot', 'cb-status-badge', 'updating');
  setCardStatus('glm-dot', 'glm-status-badge', 'updating');
  setCardStatus('bl-cp-dot', 'bl-cp-status-badge', 'updating');
  setCardStatus('bl-tp-dot', 'bl-tp-status-badge', 'updating');
  try {
    const res = await authFetch('/api/capture/trigger', { method: 'POST' });
    const json = await res.json();
    pollCaptureStatus();
  } catch (err) { console.error('Capture trigger failed:', err); }
}

function pollCaptureStatus() {
  if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; }
  _pollTimer = setInterval(async () => {
    try {
      const res = await authFetch('/api/capture/status');
      const json = await res.json();
      if (!json.running) {
        clearInterval(_pollTimer);
        _pollTimer = null;
        // 先获取最新数据
        await Promise.all([fetchLatest(), fetchGLMLatest(), fetchBailianLatest(), fetchCaptureLogs()]);
        // 再根据采集状态覆盖呼吸灯：LOGIN_REQUIRED 显示红色
        const platforms = json.platforms || {};
        if (platforms.codebuddy === 'LOGIN_REQUIRED') setCardStatus('cb-dot', 'cb-status-badge', 'error');
        if (platforms.glm === 'LOGIN_REQUIRED') setCardStatus('glm-dot', 'glm-status-badge', 'error');
        if (platforms.bailian === 'LOGIN_REQUIRED') {
          setCardStatus('bl-cp-dot', 'bl-cp-status-badge', 'error');
          setCardStatus('bl-tp-dot', 'bl-tp-status-badge', 'error');
        }
      }
    } catch { clearInterval(_pollTimer); _pollTimer = null; }
  }, CAPTURE_STATUS_POLL_INTERVAL);
}

// ========== Dashboard: CodeBuddy ==========
async function fetchLatest() {
  try {
    const res = await authFetch('/api/snapshots/latest');
    const json = await res.json();
    const d = json.data;
    if (!d) return;

    document.getElementById('enterprise-name').textContent = d.enterprise_name || 'Token Monitor';
    document.getElementById('last-capture').textContent = formatTime(d.captured_at);

    // CodeBuddy card
    const seatUsed = d.seat_used ?? 0, seatSize = d.seat_size ?? 0;
    const usedQ = d.used_quota ?? 0, totalQ = d.total_quota ?? 0;
    const remaining = d.remaining_quota ?? 0;
    const boostUsed = d.boost_used ?? 0, boostTotal = d.boost_total ?? 0;

    const quotaPct = totalQ > 0 ? ((usedQ / totalQ) * 100) : 0;
    const boostPct = boostTotal > 0 ? ((boostUsed / boostTotal) * 100) : 0;
    const remainPct = totalQ > 0 ? ((remaining / totalQ) * 100) : 0;

    setElText('cb-quota-pct', quotaPct.toFixed(1) + '%');
    setBar('cb-quota-bar', quotaPct);
    setElText('cb-boost-pct', formatNum(d.boost_remaining ?? 0));
    setElText('cb-remaining', formatNum(remaining));
    setBar('cb-remaining-bar', remainPct);

    const licExp = d.license_expiration_date || d.license_expire_at;
    setElText('cb-expire', licExp ? formatTime(licExp).slice(0, 10) : '--');
    setCardStatus('cb-dot', 'cb-status-badge', 'ok');
    setElText('cb-last-capture', d.captured_at ? formatTime(d.captured_at) : '--');

    // Color bars
    _colorBar('cb-quota-bar', quotaPct);
    _colorBar('cb-remaining-bar', 100 - remainPct);

    document.getElementById('sidebar-status').textContent = '运行中';
    document.getElementById('footer-status').textContent = 'Stable';
  } catch {
    console.error('CodeBuddy fetch failed');
    document.getElementById('sidebar-status').textContent = '连接失败';
    document.getElementById('footer-status').textContent = 'Disconnected';
    setCardStatus('cb-dot', 'cb-status-badge', 'error');
  }
}

// ========== Dashboard: GLM ==========
async function fetchGLMLatest() {
  try {
    const res = await authFetch('/api/glm/snapshots/latest');
    const json = await res.json();
    const snapshots = json.data || [];
    if (snapshots.length === 0) { return; }

    // 取 id 最大的（最新采集的）快照
    const latest = snapshots.reduce((a, b) => (a.id > b.id ? a : b), snapshots[0]);

    // Dashboard card
    const tokenPct = latest.token_usage_percentage;
    const weeklyPct = latest.weekly_usage_percentage;
    const mcpPct = latest.mcp_usage_percentage;

    setElText('glm-5h-pct', tokenPct != null ? tokenPct.toFixed(1) + '%' : '--');
    setBar('glm-5h-bar', tokenPct);
    _colorBar('glm-5h-bar', tokenPct);
    if (latest.token_usage_reset_at) setElText('glm-5h-reset', '重置: ' + formatTime(latest.token_usage_reset_at));

    setElText('glm-week-pct', weeklyPct != null ? weeklyPct.toFixed(1) + '%' : '--');
    setBar('glm-week-bar', weeklyPct);
    _colorBar('glm-week-bar', weeklyPct);
    if (latest.weekly_usage_reset_at) setElText('glm-week-reset', '重置: ' + formatTime(latest.weekly_usage_reset_at));

    setElText('glm-mcp-pct', mcpPct != null ? mcpPct.toFixed(1) + '%' : '--');
    setBar('glm-mcp-bar', mcpPct);
    _colorBar('glm-mcp-bar', mcpPct);
    if (latest.mcp_usage_reset_at) setElText('glm-mcp-reset', '重置: ' + formatTime(latest.mcp_usage_reset_at));

    setElText('glm-last-capture', latest.captured_at ? formatTime(latest.captured_at) : '--');
    setCardStatus('glm-dot', 'glm-status-badge', 'ok');

    // Flip card data
    const tokenEl = document.getElementById('flip-token-glm');
    const mcpEl = document.getElementById('flip-mcp-glm');
    const activityEl = document.getElementById('flip-activity-glm');
    if (tokenEl && tokenPct != null) tokenEl.textContent = tokenPct.toFixed(1) + '%';
    if (mcpEl && mcpPct != null) mcpEl.textContent = mcpPct.toFixed(1) + '%';
    if (activityEl && latest.captured_at) activityEl.textContent = formatTime(latest.captured_at);

    updateFlipCardStatus('glm', 'connected');
  } catch {
    setCardStatus('glm-dot', 'glm-status-badge', 'error');
  }
}

// ========== Dashboard: Bailian ==========
async function fetchBailianLatest() {
  try {
    const res = await authFetch('/api/bailian/snapshots/latest');
    const json = await res.json();
    const d = json.data;
    if (!d) return;

    _updateBailianCodingPlan(d);
    _updateBailianTokenPlan(d);
    _updateBailianFlipCard(d);

    updateFlipCardStatus('bailian', 'connected');
  } catch {
    setCardStatus('bl-cp-dot', 'bl-cp-status-badge', 'error');
    setCardStatus('bl-tp-dot', 'bl-tp-status-badge', 'error');
  }
}

function _updateBailianCodingPlan(d) {
  const pct5h = d.per_5h_pct;
  const pctWeek = d.per_week_pct;
  const pctMonth = d.per_month_pct;

  setElText('bl-5h-pct', pct5h != null ? pct5h.toFixed(1) + '%' : '--');
  setBar('bl-5h-bar', pct5h); _colorBar('bl-5h-bar', pct5h);
  setElText('bl-5h-reset', d.per_5h_next_refresh ? formatTime(d.per_5h_next_refresh) : '');

  setElText('bl-week-pct', pctWeek != null ? pctWeek.toFixed(1) + '%' : '--');
  setBar('bl-week-bar', pctWeek); _colorBar('bl-week-bar', pctWeek);
  setElText('bl-week-reset', d.per_week_next_refresh ? formatTime(d.per_week_next_refresh) : '');

  setElText('bl-month-pct', pctMonth != null ? pctMonth.toFixed(1) + '%' : '--');
  setBar('bl-month-bar', pctMonth); _colorBar('bl-month-bar', pctMonth);
  setElText('bl-month-reset', d.per_month_next_refresh ? formatTime(d.per_month_next_refresh) : '');

  const cpExpire = d.instance_end_time ? formatTime(d.instance_end_time).slice(0, 10) : (d.remaining_days != null ? d.remaining_days + ' 天后' : '--');
  setElText('bl-cp-expire', cpExpire);
  setCardStatus('bl-cp-dot', 'bl-cp-status-badge', 'ok');
  setElText('bl-cp-last', d.captured_at ? formatTime(d.captured_at) : '--');
}

function _updateBailianTokenPlan(d) {
  const totalVal = d.token_total_value ?? d.total_quota ?? 0;
  const surplusVal = d.token_surplus_value ?? d.remaining_quota ?? 0;
  const usedVal = d.token_used_value ?? d.used_quota ?? 0;

  setElText('bl-tp-total', totalVal > 0 ? formatNum(Math.round(totalVal)) : '--');
  setElText('bl-tp-surplus', surplusVal != null ? formatNum(Math.round(surplusVal)) : '--');
  const tpPct = totalVal > 0 ? ((usedVal / totalVal) * 100) : 0;
  setElText('bl-tp-used-pct', tpPct.toFixed(1) + '%');
  setBar('bl-tp-bar', tpPct); _colorBar('bl-tp-bar', tpPct);
  setElText('bl-tp-last', d.captured_at ? formatTime(d.captured_at) : '--');
  setCardStatus('bl-tp-dot', 'bl-tp-status-badge', 'ok');
}

function _updateBailianFlipCard(d) {
  const totalVal = d.token_total_value ?? d.total_quota ?? 0;
  const surplusVal = d.token_surplus_value ?? d.remaining_quota ?? 0;
  const tokenEl = document.getElementById('flip-token-bailian');
  const daysEl = document.getElementById('flip-days-bailian');
  const activityEl = document.getElementById('flip-activity-bailian');
  if (tokenEl && totalVal > 0) tokenEl.textContent = formatNum(Math.round(surplusVal)) + ' / ' + formatNum(Math.round(totalVal));
  if (daysEl && d.remaining_days != null) daysEl.textContent = d.remaining_days + ' 天';
  if (activityEl && d.captured_at) activityEl.textContent = formatTime(d.captured_at);
}

// ========== Capture Logs ==========
async function fetchCaptureLogs() {
  try {
    const res = await authFetch('/api/capture/logs?limit=5');
    const json = await res.json();
    const logs = json.data || json.logs || [];
    const tbody = document.getElementById('logs-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    if (logs.length === 0) {
      const emptyTr = document.createElement('tr');
      const emptyTd = document.createElement('td');
      emptyTd.colSpan = 3;
      emptyTd.className = 'py-md px-sm text-on-surface-variant text-center';
      emptyTd.textContent = '暂无采集记录';
      emptyTr.appendChild(emptyTd);
      tbody.appendChild(emptyTr);
      return;
    }
    logs.forEach(log => {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      const status = log.status || log.level || 'info';
      const statusClass = status.toLowerCase().includes('error') || status.toLowerCase().includes('fail') ? 'text-error' :
                          status.toLowerCase().includes('warn') ? 'text-tertiary' : 'text-primary';
      const platformLabel = { 'codebuddy_enterprise': 'CodeBuddy', 'glm_coding_plan': 'GLM', 'aliyun_bailian': '百炼' }[log.platform] || log.platform || '--';
      const timeStr = formatTime(log.captured_at || log.created_at || log.timestamp || log.time);
      const td1 = document.createElement('td'); td1.className = 'py-sm px-sm text-on-surface'; td1.textContent = timeStr;
      const td2 = document.createElement('td'); td2.className = 'py-sm px-sm text-on-surface'; td2.textContent = platformLabel;
      const td3 = document.createElement('td'); td3.className = 'py-sm px-sm ' + statusClass; td3.textContent = status;
      tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
      tbody.appendChild(tr);
    });
  } catch {
    await _fetchCaptureLogsFallback();
  }
}

async function _fetchCaptureLogsFallback() {
  try {
    const res = await authFetch('/api/snapshots/history?limit=5');
    const json = await res.json();
    const rows = json.data || [];
    const tbody = document.getElementById('logs-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    rows.forEach(r => {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      const td1 = document.createElement('td'); td1.className = 'py-sm px-sm text-on-surface'; td1.textContent = formatTime(r.captured_at);
      const td2 = document.createElement('td'); td2.className = 'py-sm px-sm text-on-surface'; td2.textContent = 'CodeBuddy';
      const td3 = document.createElement('td'); td3.className = 'py-sm px-sm text-primary'; td3.textContent = 'Success';
      tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
      tbody.appendChild(tr);
    });
  } catch { /* ignore */ }
}

// ========== History ==========
let currentHistoryTab = 'codebuddy';
let glmHistoryPage = 0;
let bailianHistoryPage = 0;

function switchHistoryTab(platform) {
  currentHistoryTab = platform;
  // Update tab styles
  document.querySelectorAll('.history-tab').forEach(btn => {
    if (btn.dataset.platform === platform) {
      btn.classList.add('active', 'bg-primary', 'text-on-primary');
      btn.classList.remove('bg-transparent', 'border', 'border-outline-variant', 'text-on-surface-variant');
    } else {
      btn.classList.remove('active', 'bg-primary', 'text-on-primary');
      btn.classList.add('bg-transparent', 'border', 'border-outline-variant', 'text-on-surface-variant');
    }
  });
  // Show/hide tables
  document.querySelectorAll('.history-table').forEach(el => el.style.display = 'none');
  document.getElementById('history-' + platform).style.display = '';
  // Load data
  if (platform === 'codebuddy') loadHistory(historyPage);
  else if (platform === 'glm') loadGLMHistory(glmHistoryPage);
  else if (platform === 'bailian') loadBailianHistory(bailianHistoryPage);
}

// History tab 事件委托（替代 HTML 内联 onclick）
document.addEventListener('click', (e) => {
  const tab = e.target.closest('.history-tab');
  if (tab && tab.dataset.platform) switchHistoryTab(tab.dataset.platform);
});

function renderPagination(containerId, currentPage, totalPages, loadFn) {
  const pag = document.getElementById(containerId);
  if (!pag) return;
  pag.innerHTML = '';
  const fn = window[loadFn];
  if (typeof fn !== 'function') return;

  const prevBtn = document.createElement('button');
  prevBtn.className = 'px-sm py-xs bg-transparent border border-outline-variant rounded text-on-surface-variant cursor-pointer text-label-md';
  prevBtn.textContent = '上一页';
  prevBtn.disabled = currentPage === 0;
  prevBtn.addEventListener('click', () => fn(currentPage - 1));
  pag.appendChild(prevBtn);

  for (let i = 0; i < totalPages && i < 10; i++) {
    const btn = document.createElement('button');
    btn.className = i === currentPage
      ? 'px-sm py-xs bg-primary text-on-primary rounded cursor-pointer text-label-md'
      : 'px-sm py-xs bg-transparent border border-outline-variant text-on-surface-variant rounded cursor-pointer text-label-md';
    btn.textContent = String(i + 1);
    btn.addEventListener('click', () => fn(i));
    pag.appendChild(btn);
  }

  const nextBtn = document.createElement('button');
  nextBtn.className = 'px-sm py-xs bg-transparent border border-outline-variant rounded text-on-surface-variant cursor-pointer text-label-md';
  nextBtn.textContent = '下一页';
  nextBtn.disabled = currentPage >= totalPages - 1;
  nextBtn.addEventListener('click', () => fn(currentPage + 1));
  pag.appendChild(nextBtn);
}

async function loadHistory(page) {
  historyPage = page;
  const offset = page * HISTORY_PAGE_SIZE;
  try {
    const res = await authFetch(`/api/snapshots/history?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`);
    const json = await res.json();
    const rows = json.data || [];
    const tbody = document.getElementById('history-tbody');
    tbody.innerHTML = '';
    rows.forEach(r => {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      tr.appendChild(createTd(formatTime(r.captured_at)));
      tr.appendChild(createTd(r.enterprise_name || '--'));
      tr.appendChild(createTd(formatNum(r.total_quota)));
      tr.appendChild(createTd(formatNum(r.used_quota)));
      tr.appendChild(createTd(formatNum(r.remaining_quota)));
      tr.appendChild(createTd(formatNum(r.boost_remaining)));
      tbody.appendChild(tr);
    });
    const total = json.total || 0;
    const totalPages = Math.ceil(total / HISTORY_PAGE_SIZE);
    renderPagination('history-pagination', page, totalPages, 'loadHistory');
  } catch (err) { console.error('History load failed', err); }
}

async function loadGLMHistory(page) {
  glmHistoryPage = page;
  const offset = page * HISTORY_PAGE_SIZE;
  try {
    const res = await authFetch(`/api/glm/snapshots/history?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`);
    const json = await res.json();
    const rows = json.data || [];
    const tbody = document.getElementById('glm-history-tbody');
    tbody.innerHTML = '';
    rows.forEach(r => {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      tr.appendChild(createTd(formatTime(r.captured_at)));
      tr.appendChild(createTd(r.account_label || r.account_id || '--'));
      tr.appendChild(createTd(r.token_usage_percentage != null ? r.token_usage_percentage.toFixed(1) + '%' : '--'));
      tr.appendChild(createTd(r.weekly_usage_percentage != null ? r.weekly_usage_percentage.toFixed(1) + '%' : '--'));
      tr.appendChild(createTd(r.mcp_usage_percentage != null ? r.mcp_usage_percentage.toFixed(1) + '%' : '--'));
      tbody.appendChild(tr);
    });
    const total = json.total || 0;
    const totalPages = Math.ceil(total / HISTORY_PAGE_SIZE);
    renderPagination('glm-history-pagination', page, totalPages, 'loadGLMHistory');
  } catch (err) { console.error('GLM History load failed', err); }
}

async function loadBailianHistory(page) {
  bailianHistoryPage = page;
  const offset = page * HISTORY_PAGE_SIZE;
  try {
    const res = await authFetch(`/api/bailian/snapshots/history?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`);
    const json = await res.json();
    const rows = json.data || [];
    const tbody = document.getElementById('bailian-history-tbody');
    tbody.innerHTML = '';
    rows.forEach(r => {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      tr.appendChild(createTd(formatTime(r.captured_at)));
      tr.appendChild(createTd(formatNum(r.token_total_value)));
      tr.appendChild(createTd(formatNum(r.token_surplus_value)));
      tr.appendChild(createTd(formatNum(r.addon_surplus_value)));
      tr.appendChild(createTd(r.per_5h_pct != null ? r.per_5h_pct.toFixed(1) + '%' : '--'));
      tr.appendChild(createTd(r.per_week_pct != null ? r.per_week_pct.toFixed(1) + '%' : '--'));
      tr.appendChild(createTd(r.per_month_pct != null ? r.per_month_pct.toFixed(1) + '%' : '--'));
      tr.appendChild(createTd(r.remaining_days_cp != null ? r.remaining_days_cp + '天' : '--'));
      tr.appendChild(createTd(r.remaining_days != null ? r.remaining_days + '天' : '--'));
      tbody.appendChild(tr);
    });
    const total = json.total || 0;
    const totalPages = Math.ceil(total / HISTORY_PAGE_SIZE);
    renderPagination('bailian-history-pagination', page, totalPages, 'loadBailianHistory');
  } catch (err) { console.error('Bailian History load failed', err); }
}

// ========== Members ==========
async function loadMembers() {
  try {
    const res = await authFetch('/api/members/latest');
    const json = await res.json();
    const rows = json.data || [];
    const tbody = document.getElementById('members-tbody');
    tbody.innerHTML = '';
    rows.forEach(m => {
      const used = m.used_credits ?? 0, limit = m.limit_credits ?? 0;
      const pct = limit > 0 ? Math.min((used / limit) * 100, 100) : 0;
      const color = pct > 80 ? '#ffb4ab' : pct > 50 ? '#ffc857' : '#6bd8cb';
      const tr = document.createElement('tr');
      tr.className = 'border-b border-outline-variant/30 hover:bg-surface-bright/50 transition-colors';
      tr.appendChild(createTd(m.member_name || '--'));
      tr.appendChild(createTd(m.member_email || '--'));
      tr.appendChild(createTd(formatNum(used)));
      tr.appendChild(createTd(formatNum(limit)));
      tr.appendChild(createTd(formatNum(m.remain_credits ?? 0)));
      const tdUsage = document.createElement('td');
      tdUsage.className = 'py-sm px-md';
      const bar = document.createElement('span');
      bar.className = 'usage-bar';
      const fill = document.createElement('span');
      fill.className = 'usage-bar-fill';
      fill.style.width = pct + '%'; fill.style.background = color;
      bar.appendChild(fill);
      tdUsage.appendChild(bar);
      tdUsage.appendChild(document.createTextNode(' ' + pct.toFixed(1) + '%'));
      tr.appendChild(tdUsage);
      tbody.appendChild(tr);
    });
  } catch (err) { console.error('Members load failed', err); }
}

// ========== XSS-safe DOM helpers ==========
function createTd(text) {
  const td = document.createElement('td');
  td.className = 'py-sm px-md text-on-surface';
  td.textContent = text;
  return td;
}

// ========== Flip Card Interaction ==========
document.querySelectorAll('.flip-card').forEach(card => {
  card.addEventListener('click', (e) => {
    if (e.target.closest('.flip-action-btn')) return;
    card.classList.toggle('flipped');
  });
});

document.querySelectorAll('.flip-action-btn').forEach(btn => {
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    const action = btn.dataset.action, provider = btn.dataset.provider;
    if (!action || !provider) return;
    switch (action) {
      case 'launch': await launchEmbeddedBrowser(provider); break;
      case 'open-viewer':
        document.querySelectorAll('.nav-item').forEach(n => { n.classList.remove('active'); n.classList.add('text-on-surface-variant'); });
        document.querySelector('.nav-item[data-page="platform"]').classList.add('active');
        document.querySelector('.nav-item[data-page="platform"]').classList.remove('text-on-surface-variant');
        document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
        document.getElementById('page-platform').classList.add('active');
        switchBrowserProvider(provider);
        break;
      case 'capture':
        if (provider === 'glm') await triggerGLMCapture();
        else if (provider === 'bailian') await triggerBailianCapture();
        else await triggerCapture();
        break;
      case 'config':
        if (provider === 'glm') {
          // Navigate to settings page
          document.querySelectorAll('.nav-item').forEach(n => { n.classList.remove('active'); n.classList.add('text-on-surface-variant'); });
          document.querySelector('.nav-item[data-page="settings"]').classList.add('active');
          document.querySelector('.nav-item[data-page="settings"]').classList.remove('text-on-surface-variant');
          document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
          document.getElementById('page-settings').classList.add('active');
          loadGLMConfig();
        }
        break;
      case 'close': await closeEmbeddedBrowser(provider); break;
      case 'ram-login':
        // Navigate to platform page and open RAM login tab for bailian
        document.querySelectorAll('.nav-item').forEach(n => { n.classList.remove('active'); n.classList.add('text-on-surface-variant'); });
        document.querySelector('.nav-item[data-page="platform"]').classList.add('active');
        document.querySelector('.nav-item[data-page="platform"]').classList.remove('text-on-surface-variant');
        document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
        document.getElementById('page-platform').classList.add('active');
        switchBrowserProvider('bailian');
        // Switch to RAM login inner tab
        setTimeout(() => switchInnerPage('bailian', 'ram-login'), 300);
        break;
    }
  });
});

// ========== Embedded Browser API ==========
async function launchEmbeddedBrowser(provider, headless = true) {
  try {
    const res = await authFetch(`/api/browser/${provider}/launch?headless=${headless}`, { method: 'POST' });
    const json = await res.json();
    if (res.ok) { updateFlipCardStatus(provider, 'running'); }
    else { showToast(json.detail || '启动浏览器失败'); }
  } catch (err) { console.error('Launch error:', err); }
}

async function closeEmbeddedBrowser(provider) {
  try {
    const res = await authFetch(`/api/browser/${provider}/close`, { method: 'POST' });
    const json = await res.json();
    if (res.ok) { updateFlipCardStatus(provider, 'stopped'); disconnectBrowser(provider); }
  } catch (err) { console.error('Close error:', err); }
}

async function getBrowserStatus(provider) {
  try {
    const res = await authFetch(`/api/browser/${provider}/status`);
    const json = await res.json();
    return json.data || json;
  } catch { return { state: 'stopped' }; }
}

function updateFlipCardStatus(provider, state) {
  const dot = document.getElementById(`flip-dot-${provider}`);
  const text = document.getElementById(`flip-status-text-${provider}`);
  const browserEl = document.getElementById(`flip-browser-${provider}`);
  if (!dot || !text) return;
  dot.className = 'w-2 h-2 rounded-full';
  switch (state) {
    case 'running': dot.classList.add('bg-primary'); text.textContent = '运行中'; if (browserEl) browserEl.textContent = '内嵌浏览器'; break;
    case 'starting': dot.classList.add('bg-primary'); text.textContent = '启动中...'; break;
    case 'connected': dot.classList.add('bg-primary'); text.textContent = '已连接'; break;
    case 'error': dot.classList.add('bg-error'); text.textContent = '错误'; break;
    default: dot.classList.add('bg-outline-variant'); text.textContent = '未启动'; if (browserEl) browserEl.textContent = '--';
  }
}

// ========== Browser Status Polling ==========
function startBrowserStatusPoll() {
  pollBrowserStatusOnce();
  if (browserPollTimer) clearInterval(browserPollTimer);
  browserPollTimer = setInterval(async () => { await pollBrowserStatusOnce(); }, BROWSER_STATUS_POLL_INTERVAL);
}

async function pollBrowserStatusOnce() {
  const providers = ['codebuddy', 'glm', 'bailian'];
  for (const p of providers) {
    try {
      const status = await getBrowserStatus(p);
      if (status.state) updateFlipCardStatus(p, status.state);
      const activityEl = document.getElementById(`flip-activity-${p}`);
      const uptimeEl = document.getElementById(`flip-uptime-${p}`);
      if (activityEl && status.last_activity) activityEl.textContent = status.last_activity_str || formatTime(String(status.last_activity));
      if (uptimeEl && status.uptime_seconds) {
        const mins = Math.floor(status.uptime_seconds / 60);
        const hrs = Math.floor(mins / 60);
        uptimeEl.textContent = hrs > 0 ? `${hrs}h ${mins % 60}m` : `${mins}m`;
      }
      if (status.state === 'running') {
        const inst = getBrowserInst(p);
        updateTabStatus(p, inst.connected ? 'connected' : 'running');
      } else {
        updateTabStatus(p, '');
      }
    } catch { /* ignore */ }
  }
}

// ========== Browser Page: Canvas + WebSocket ==========
function initBrowserPage() { checkAndConnectBrowser(browserProvider); }

async function checkAndConnectBrowser(provider) {
  provider = provider || browserProvider;
  const status = await getBrowserStatus(provider);
  const pane = document.querySelector(`.browser-tab-pane[data-provider="${provider}"]`);
  const prompt = pane ? pane.querySelector('.browser-launch-prompt') : null;
  const canvasWrapper = pane ? pane.querySelector('.browser-canvas-wrapper') : null;
  const toolbar = pane ? pane.querySelector('.browser-toolbar') : null;
  const statusBar = pane ? pane.querySelector('.browser-status-bar') : null;
  const inst = getBrowserInst(provider);

  if (status.state === 'running') {
    if (canvasWrapper && !inst.minimized) canvasWrapper.classList.remove('hidden');
    if (toolbar) { toolbar.classList.remove('hidden'); toolbar.style.display = 'flex'; }
    if (statusBar) { statusBar.classList.remove('hidden'); statusBar.style.display = 'flex'; }
    if (prompt) prompt.style.display = 'none';
    // 收起状态只显示收起栏
    const minimizedBar = pane ? pane.querySelector('.browser-minimized-bar') : null;
    if (inst.minimized) {
      if (canvasWrapper) canvasWrapper.classList.add('hidden');
      if (minimizedBar) { minimizedBar.classList.remove('hidden'); minimizedBar.style.display = 'flex'; }
    } else {
      if (minimizedBar) { minimizedBar.classList.add('hidden'); minimizedBar.style.display = 'none'; }
      if (!inst.connected) connectBrowserStream(provider);
    }
  } else {
    if (canvasWrapper) canvasWrapper.classList.add('hidden');
    if (toolbar) toolbar.classList.add('hidden');
    if (statusBar) statusBar.classList.add('hidden');
    if (prompt) prompt.style.display = '';
    showBrowserOverlay(provider, '等待浏览器启动...');
  }
}

function connectBrowserStream(provider) {
  provider = provider || browserProvider;
  const inst = getBrowserInst(provider);
  if (inst.ws && inst.ws.readyState === WebSocket.OPEN) return;

  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const token = getToken();
  // SECURITY NOTE: Token is passed via URL query parameter for WebSocket authentication.
  // This is a known risk — tokens may appear in server logs and browser history.
  // TODO: Round 4 cross-review — evaluate migrating to first-message auth (requires backend sync).
  const wsUrl = `${protocol}//${location.host}/ws/browser/${provider}/stream?token=${encodeURIComponent(token)}`;
  inst.ws = new WebSocket(wsUrl);
  inst.ws.binaryType = 'arraybuffer';
  showBrowserOverlay(provider, '正在连接浏览器画面...');

  inst.ws.onopen = () => {
    _wsReconnectAttempts[provider] = 0;
    if (_wsReconnectTimers[provider]) { clearTimeout(_wsReconnectTimers[provider]); _wsReconnectTimers[provider] = null; }
    inst.connected = true;
    hideBrowserOverlay(provider);
    updateBrowserStatusBar(provider, true);
    updateTabStatus(provider, 'connected');
  };

  inst.ws.onmessage = (event) => {
    if (event.data instanceof ArrayBuffer) {
      const blob = new Blob([event.data], { type: 'image/jpeg' });
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        const canvas = document.querySelector(`.browser-canvas[data-provider="${provider}"]`);
        if (canvas) { const ctx = canvas.getContext('2d'); ctx.clearRect(0, 0, canvas.width, canvas.height); ctx.drawImage(img, 0, 0, canvas.width, canvas.height); }
        URL.revokeObjectURL(url);
      };
      img.onerror = () => { URL.revokeObjectURL(url); };
      img.src = url;
    } else if (typeof event.data === 'string') {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === 'error') showBrowserOverlay(provider, msg.message);
        else if (msg.type === 'session_expired') {
          showBrowserOverlay(provider, '登录态已失效，正在尝试自动恢复...');
          showToast('检测到登录态失效，系统正在自动恢复', 'warning');
        }
        else if (msg.type === 'session_recovered') {
          hideBrowserOverlay(provider);
          showToast('登录态已自动恢复', 'success');
        }
        else if (msg.type === 'session_failed') {
          showBrowserOverlay(provider, '登录态恢复失败，请手动重新登录');
          showToast('自动恢复失败，请手动登录', 'error');
        }
      } catch { /* ignore */ }
    }
  };

  inst.ws.onclose = () => {
    inst.connected = false;
    updateBrowserStatusBar(provider, false);
    updateTabStatus(provider, '');
    const attempts = (_wsReconnectAttempts[provider] || 0) + 1;
    if (attempts <= WS_MAX_RECONNECT) {
      _wsReconnectAttempts[provider] = attempts;
      const delay = WS_RECONNECT_BASE_DELAY * Math.pow(2, attempts - 1);
      showBrowserOverlay(provider, `连接断开，${delay / 1000}秒后重试 (${attempts}/${WS_MAX_RECONNECT})...`);
      _wsReconnectTimers[provider] = setTimeout(() => { _wsReconnectTimers[provider] = null; connectBrowserStream(provider); }, delay);
    } else {
      showBrowserOverlay(provider, '浏览器连接已断开，请手动重连');
      _wsReconnectAttempts[provider] = 0;
    }
  };
  inst.ws.onerror = () => { showBrowserOverlay(provider, '连接失败，请确认浏览器已启动'); updateTabStatus(provider, 'error'); };
}

function disconnectBrowser(provider) {
  if (provider) {
    const inst = getBrowserInst(provider);
    if (inst.ws) { inst.ws.close(); inst.ws = null; }
    inst.connected = false;
    if (_wsReconnectTimers[provider]) { clearTimeout(_wsReconnectTimers[provider]); _wsReconnectTimers[provider] = null; }
    _wsReconnectAttempts[provider] = 0;
  } else {
    for (const p of Object.keys(browserInstances)) {
      const inst = browserInstances[p];
      if (inst.ws) { inst.ws.close(); inst.ws = null; }
      inst.connected = false;
      if (_wsReconnectTimers[p]) { clearTimeout(_wsReconnectTimers[p]); _wsReconnectTimers[p] = null; }
      _wsReconnectAttempts[p] = 0;
    }
  }
}

function showBrowserOverlay(provider, text) {
  const overlay = document.querySelector(`.browser-canvas-overlay[data-provider="${provider}"]`);
  const overlayText = document.querySelector(`.browser-overlay-text[data-provider="${provider}"]`);
  if (overlay) { overlay.style.display = 'flex'; if (overlayText) overlayText.textContent = text; }
}

function hideBrowserOverlay(provider) {
  const overlay = document.querySelector(`.browser-canvas-overlay[data-provider="${provider}"]`);
  if (overlay) overlay.style.display = 'none';
}

function updateBrowserStatusBar(provider, connected) {
  const dot = document.querySelector(`.browser-status-dot[data-provider="${provider}"]`);
  const text = document.querySelector(`.browser-status-text[data-provider="${provider}"]`);
  if (dot) dot.className = connected ? 'dot browser-status-dot w-1.5 h-1.5 rounded-full bg-primary' : 'dot inactive browser-status-dot w-1.5 h-1.5 rounded-full bg-outline-variant';
  if (text) text.textContent = connected ? '已连接' : '未连接';
}

function updateTabStatus(provider, state) {
  const el = document.getElementById('tab-dot-' + provider);
  if (!el) return;
  el.className = 'inline-block w-2 h-2 rounded-full mr-1';
  if (state === 'connected' || state === 'running') el.classList.add('bg-primary');
  else if (state === 'error') el.classList.add('bg-error');
  else el.classList.add('bg-outline-variant');
}

// ========== Canvas Input Forwarding ==========
(function setupCanvasInput() {
  document.querySelectorAll('.browser-canvas').forEach(canvas => {
    const provider = canvas.dataset.provider;
    if (!provider) return;

    function getScale() {
      const rect = canvas.getBoundingClientRect();
      return { scaleX: 1280 / rect.width, scaleY: 720 / rect.height, offsetX: rect.left, offsetY: rect.top };
    }
    function sendInput(data) {
      const inst = getBrowserInst(provider);
      if (inst.ws && inst.ws.readyState === WebSocket.OPEN) inst.ws.send(JSON.stringify(data));
    }

    canvas.addEventListener('mousedown', (e) => { e.preventDefault(); canvas.focus(); const s = getScale(); sendInput({ type: 'mousedown', x: (e.clientX - s.offsetX) * s.scaleX, y: (e.clientY - s.offsetY) * s.scaleY, button: ['left', 'middle', 'right'][e.button] || 'left' }); });
    canvas.addEventListener('mouseup', (e) => { e.preventDefault(); const s = getScale(); sendInput({ type: 'mouseup', x: (e.clientX - s.offsetX) * s.scaleX, y: (e.clientY - s.offsetY) * s.scaleY, button: ['left', 'middle', 'right'][e.button] || 'left' }); });
    let _lastMoveSend = 0;
    const MOVE_THROTTLE_MS = 16;
    canvas.addEventListener('mousemove', (e) => { const now = Date.now(); if (now - _lastMoveSend < MOVE_THROTTLE_MS) return; _lastMoveSend = now; const s = getScale(); sendInput({ type: 'mousemove', x: (e.clientX - s.offsetX) * s.scaleX, y: (e.clientY - s.offsetY) * s.scaleY }); });
    canvas.addEventListener('wheel', (e) => { e.preventDefault(); const s = getScale(); sendInput({ type: 'wheel', x: (e.clientX - s.offsetX) * s.scaleX, y: (e.clientY - s.offsetY) * s.scaleY, deltaX: e.deltaX, deltaY: e.deltaY }); }, { passive: false });
    canvas.addEventListener('contextmenu', (e) => e.preventDefault());
    canvas.setAttribute('tabindex', '0');

    canvas.addEventListener('keydown', async (e) => {
      if (e.ctrlKey && !e.altKey && !e.metaKey) {
        const key = e.key.toLowerCase();
        if (key === 'v') { e.preventDefault(); try { const text = await navigator.clipboard.readText(); if (text) sendInput({ type: 'paste', text }); } catch { sendInput({ type: 'keydown', key: e.key, code: e.code, text: '', modifiers: ['ctrl'] }); } return; }
        if (key === 'c') { e.preventDefault(); sendInput({ type: 'keydown', key: e.key, code: e.code, text: '', modifiers: ['ctrl'] }); return; }
        if (key === 'a' || key === 'x') { e.preventDefault(); const modifiers = ['ctrl']; if (e.shiftKey) modifiers.push('shift'); sendInput({ type: 'keydown', key: e.key, code: e.code, text: '', modifiers }); return; }
      }
      e.preventDefault();
      const modifiers = []; if (e.altKey) modifiers.push('alt'); if (e.ctrlKey) modifiers.push('ctrl'); if (e.metaKey) modifiers.push('meta'); if (e.shiftKey) modifiers.push('shift');
      sendInput({ type: 'keydown', key: e.key, code: e.code, text: e.key.length === 1 ? e.key : '', modifiers });
    });
    canvas.addEventListener('keyup', (e) => {
      e.preventDefault();
      const modifiers = []; if (e.altKey) modifiers.push('alt'); if (e.ctrlKey) modifiers.push('ctrl'); if (e.metaKey) modifiers.push('meta'); if (e.shiftKey) modifiers.push('shift');
      sendInput({ type: 'keyup', key: e.key, code: e.code, modifiers });
    });
  });
})();

// ========== Browser Toolbar ==========
document.querySelectorAll('.browser-back').forEach(btn => { btn.addEventListener('click', () => sendBrowserNavigate(btn.dataset.provider, 'back')); });
document.querySelectorAll('.browser-forward').forEach(btn => { btn.addEventListener('click', () => sendBrowserNavigate(btn.dataset.provider, 'forward')); });
document.querySelectorAll('.browser-refresh').forEach(btn => { btn.addEventListener('click', () => sendBrowserNavigate(btn.dataset.provider, 'refresh')); });
document.querySelectorAll('.browser-goto').forEach(btn => {
  const provider = btn.dataset.provider;
  btn.addEventListener('click', () => { const url = document.querySelector(`.browser-url-bar[data-provider="${provider}"]`).value.trim(); if (url) sendBrowserNavigate(provider, 'goto', url); });
});
document.querySelectorAll('.browser-url-bar').forEach(input => {
  const provider = input.dataset.provider;
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { const url = e.target.value.trim(); if (url) sendBrowserNavigate(provider, 'goto', url); } });
});
document.querySelectorAll('.browser-fullscreen').forEach(btn => {
  const provider = btn.dataset.provider;
  btn.addEventListener('click', () => { const wrapper = document.querySelector(`.browser-canvas-wrapper[data-provider="${provider}"]`); if (wrapper && wrapper.requestFullscreen) wrapper.requestFullscreen(); });
});
// 收起画面按钮 — 断开 WebSocket 停止帧流
document.querySelectorAll('.browser-minimize').forEach(btn => {
  const provider = btn.dataset.provider;
  btn.addEventListener('click', () => minimizeBrowser(provider));
});
// 展开画面按钮 — 重新连接 WebSocket
document.querySelectorAll('.browser-restore').forEach(btn => {
  const provider = btn.closest('[data-provider]')?.dataset.provider;
  btn.addEventListener('click', () => { if (provider) restoreBrowser(provider); });
});

function minimizeBrowser(provider) {
  const inst = getBrowserInst(provider);
  // 断开 WebSocket 停止帧流
  if (inst.ws) { inst.ws.close(); inst.ws = null; }
  inst.connected = false;
  inst.minimized = true;
  // 隐藏画面，显示收起栏
  const canvasWrapper = document.querySelector(`.browser-canvas-wrapper[data-provider="${provider}"]`);
  const minimizedBar = document.querySelector(`.browser-minimized-bar[data-provider="${provider}"]`);
  if (canvasWrapper) canvasWrapper.classList.add('hidden');
  if (minimizedBar) { minimizedBar.classList.remove('hidden'); minimizedBar.style.display = 'flex'; }
  updateBrowserStatusBar(provider, false);
  showToast('画面已收起，浏览器继续后台运行', 'success');
}

function restoreBrowser(provider) {
  const inst = getBrowserInst(provider);
  inst.minimized = false;
  // 隐藏收起栏，显示画面
  const canvasWrapper = document.querySelector(`.browser-canvas-wrapper[data-provider="${provider}"]`);
  const minimizedBar = document.querySelector(`.browser-minimized-bar[data-provider="${provider}"]`);
  if (minimizedBar) { minimizedBar.classList.add('hidden'); minimizedBar.style.display = 'none'; }
  if (canvasWrapper) canvasWrapper.classList.remove('hidden');
  // 重新连接 WebSocket
  connectBrowserStream(provider);
}
document.querySelectorAll('.btn-quick-launch').forEach(btn => {
  const provider = btn.dataset.provider;
  btn.addEventListener('click', async () => { await launchEmbeddedBrowser(provider); setTimeout(() => checkAndConnectBrowser(provider), 3000); });
});

async function sendBrowserNavigate(provider, action, url) {
  try { await authFetch(`/api/browser/${provider}/navigate`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, url }) }); } catch (err) { console.error('Navigate error:', err); }
}

// ========== GLM Config (Settings Page) ==========
async function loadGLMConfig() {
  try {
    const res = await authFetch('/api/glm/config');
    const json = await res.json();
    const cfg = json.data || {};
    const accounts = cfg.accounts || [];
    const tokenInput = document.getElementById('glm-auth-token');
    const tokenStatus = document.getElementById('glm-token-status');
    if (tokenInput && accounts.length > 0 && accounts[0].auth_token_masked) {
      tokenInput.value = '';
      tokenInput.placeholder = '已配置: ' + accounts[0].auth_token_masked;
    }
    if (tokenStatus) {
      tokenStatus.textContent = accounts.length > 0 && accounts[0].auth_token_masked ? '(已配置)' : '(未配置)';
    }
  } catch {
    const tokenStatus = document.getElementById('glm-token-status');
    if (tokenStatus) tokenStatus.textContent = '(未配置)';
  }
}

document.getElementById('glm-config-save').addEventListener('click', async () => {
  const btn = document.getElementById('glm-config-save');
  const tokenInput = document.getElementById('glm-auth-token');
  const authToken = tokenInput ? tokenInput.value.trim() : '';
  if (!authToken) {
    showToast('请输入 Auth Token');
    return;
  }
  btn.disabled = true; btn.textContent = '保存中...';
  try {
    const accounts = [{ account_id: 'account_1', account_label: 'GLM账号', auth_token: authToken }];
    const res = await authFetch('/api/glm/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ accounts }) });
    const json = await res.json();
    if (res.ok) {
      btn.textContent = '已保存';
      tokenInput.value = '';
      tokenInput.placeholder = '已保存';
      setTimeout(() => { btn.disabled = false; btn.textContent = '保存配置'; loadGLMConfig(); }, 1000);
    } else {
      showToast(json.detail || '保存失败');
      btn.disabled = false; btn.textContent = '保存配置';
    }
  } catch (err) {
    showToast('保存失败: ' + err.message);
    btn.disabled = false; btn.textContent = '保存配置';
  }
});

// ========== GLM Capture ==========
async function triggerGLMCapture() {
  try {
    updateFlipCardStatus('glm', 'running');
    const res = await authFetch('/api/glm/capture/trigger', { method: 'POST' });
    const json = await res.json();
    setTimeout(() => fetchGLMLatest(), 5000);
  } catch (err) { console.error('GLM Capture trigger failed:', err); updateFlipCardStatus('glm', 'error'); }
}

// ========== Bailian Capture ==========
async function triggerBailianCapture() {
  try {
    updateFlipCardStatus('bailian', 'running');
    const res = await authFetch('/api/bailian/capture/trigger', { method: 'POST' });
    const json = await res.json();
    setTimeout(() => fetchBailianLatest(), 5000);
  } catch (err) { console.error('Bailian Capture trigger failed:', err); updateFlipCardStatus('bailian', 'error'); }
}

// ========== Helpers ==========
function formatNum(n) { if (n == null) return '--'; return Number(n).toLocaleString('zh-CN'); }

/**
 * 设置卡片状态灯和 badge
 * @param {string} dotId   - 状态灯元素 id (如 'cb-dot')
 * @param {string} badgeId - badge 元素 id (如 'cb-status-badge')
 * @param {'ok'|'updating'|'error'|'none'} status
 */
function setCardStatus(dotId, badgeId, status) {
  const dot = document.getElementById(dotId);
  const badge = document.getElementById(badgeId);
  const classMap = { ok: 'status-dot-ok', updating: 'status-dot-updating', error: 'status-dot-error', none: 'status-dot-none' };
  const labelMap = { ok: '已连接', updating: '更新中', error: '未登录', none: '未采集' };
  const colorMap = { ok: 'text-primary', updating: 'text-tertiary', error: 'text-error', none: 'text-on-surface-variant' };
  if (dot) { dot.className = 'w-2 h-2 rounded-full ' + (classMap[status] || classMap.none); }
  if (badge) { badge.textContent = labelMap[status] || '--'; badge.className = 'px-sm py-xs text-label-md font-label-md rounded ' + (colorMap[status] || ''); }
}
function formatTime(t) {
  if (!t) return '--';
  if (typeof t === 'number' || /^\d+(\.\d+)?$/.test(String(t))) {
    let ts = Number(t); if (ts < 1e12) ts *= 1000;
    const d = new Date(ts);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
  }
  return t.replace('T', ' ').replace(/[+-]\d{2}:\d{2}$/, '').replace(/Z$/, '').slice(0, 19);
}
function setBar(id, pct) { const el = document.getElementById(id); if (el) el.style.width = Math.min(pct || 0, 100) + '%'; }
function setElText(id, text) { const el = document.getElementById(id); if (el) el.textContent = text ?? '--'; }
function _colorBar(barId, pct) {
  const barEl = document.getElementById(barId);
  if (barEl && pct != null) {
    if (pct >= 80) barEl.style.background = 'var(--danger)';
    else if (pct >= 50) barEl.style.background = 'var(--warning)';
    else barEl.style.background = 'var(--accent)';
  }
}

// ========== Auto-refresh loop (auto-capture every N seconds) ==========
function isPlatformPageActive() {
  const page = document.getElementById('page-platform');
  return page && page.classList.contains('active');
}

function startRefreshLoop() {
  if (refreshTimer) clearInterval(refreshTimer);
  countdown = captureInterval;
  refreshTimer = setInterval(() => {
    countdown--;
    const el = document.getElementById('countdown');
    if (el) el.textContent = countdown;
    if (countdown <= 0) {
      // 平台管理页面时跳过自动采集，避免导航干扰用户操作
      if (isPlatformPageActive()) {
        countdown = captureInterval;
        return;
      }
      countdown = captureInterval;
      triggerCapture();
    }
  }, 1000);
}

// ========== Settings ==========
async function loadSettings() {
  try {
    const res = await authFetch('/api/settings');
    const json = await res.json();
    const s = json.data || {};
    captureInterval = s.capture_interval || 15;
    const intervalInput = document.getElementById('setting-capture-interval');
    const modeSelect = document.getElementById('setting-browser-mode');
    const retentionInput = document.getElementById('setting-data-retention');
    if (intervalInput) intervalInput.value = captureInterval;
    if (modeSelect) modeSelect.value = s.browser_mode || 'headless';
    if (retentionInput) retentionInput.value = s.data_retention || 90;
    // Update countdown display
    const countdownEl = document.getElementById('countdown');
    if (countdownEl) countdownEl.textContent = captureInterval;
  } catch { /* ignore */ }
}

document.getElementById('settings-save').addEventListener('click', async () => {
  const btn = document.getElementById('settings-save');
  const intervalInput = document.getElementById('setting-capture-interval');
  const modeSelect = document.getElementById('setting-browser-mode');
  const retentionInput = document.getElementById('setting-data-retention');
  const settings = {
    capture_interval: parseInt(intervalInput?.value || '15'),
    browser_mode: modeSelect?.value || 'headless',
    data_retention: parseInt(retentionInput?.value || '90'),
  };
  btn.disabled = true; btn.textContent = '保存中...';
  try {
    const res = await authFetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings) });
    if (res.ok) {
      captureInterval = settings.capture_interval;
      btn.textContent = '已保存';
      setTimeout(() => { btn.disabled = false; btn.textContent = '保存设置'; }, 1000);
    } else {
      showToast('保存设置失败');
      btn.disabled = false; btn.textContent = '保存设置';
    }
  } catch {
    showToast('保存设置失败，请检查网络连接');
    btn.disabled = false; btn.textContent = '保存设置';
  }
});

// ========== Init ==========
checkAuth();
