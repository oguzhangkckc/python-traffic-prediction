const BASE = (import.meta.env.VITE_API_URL ?? "http://localhost:8001") + "/api/v1";

async function getErrorMessage(res) {
  const text = await res.text()
  if (!text) return `HTTP ${res.status}`

  try {
    const body = JSON.parse(text)
    return body.detail || body.message || text
  } catch {
    return text
  }
}

export async function fetchHealth() {
  const res = await fetch(`${BASE}/health`);
  return res.json();
}

export async function fetchLocations() {
  const res = await fetch(`${BASE}/locations`);
  return res.json();
}

export async function fetchPredictions(locationCode, horizon = null) {
  const url = horizon
    ? `${BASE}/predictions/${locationCode}/${horizon}h`
    : `${BASE}/predictions/${locationCode}`;
  const res = await fetch(url);
  if (!res.ok) {
    const message = await getErrorMessage(res)
    throw Object.assign(new Error(message), { status: res.status })
  }
  return res.json();
}

export async function fetchLiveSegments() {
  const res = await fetch(`${BASE}/segments/live`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function fetchSegmentGeometry() {
  const res = await fetch(`${BASE}/segments/geometry`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function fetchSegmentTraffic() {
  const res = await fetch(`${BASE}/segments/traffic`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

// Yanıt: {version, issued_at, horizon_min, served, target_start, target_end, segments: [[id, hız, sınıf], ...]}
export async function fetchSegmentForecast(horizonMin) {
  const res = await fetch(`${BASE}/segments/forecast?horizon=${encodeURIComponent(horizonMin)}`);
  if (!res.ok) {
    const message = await getErrorMessage(res)
    throw Object.assign(new Error(message), { status: res.status })
  }
  return res.json();
}

export async function fetchComparison(locationCode) {
  const res = await fetch(`${BASE}/predictions/${locationCode}/comparison`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

// ── Admin ────────────────────────────────────────────────────────────────────

function adminHeaders() {
  const token = localStorage.getItem('admin_token');
  return { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) };
}

async function adminFetch(url, opts = {}) {
  const res = await fetch(url, { ...opts, headers: { ...adminHeaders(), ...opts.headers } });
  if (res.status === 401) {
    localStorage.removeItem('admin_token');
    throw Object.assign(new Error('Oturum süresi doldu'), { status: 401 });
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || res.statusText);
  }
  return res.json();
}

export async function adminLogin(username, password) {
  return adminFetch(`${BASE}/admin/login`, {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  });
}

export async function adminListTables() {
  return adminFetch(`${BASE}/admin/tables`);
}

export async function adminGetTable(tableName, { page = 1, pageSize = 50, sortCol, sortDir = 'desc' } = {}) {
  const params = new URLSearchParams({ page, page_size: pageSize, sort_dir: sortDir });
  if (sortCol) params.set('sort_col', sortCol);
  return adminFetch(`${BASE}/admin/${tableName}?${params}`);
}

export async function adminListCalendarOverrides() {
  return adminFetch(`${BASE}/admin/calendar-overrides`);
}

export async function adminSaveCalendarOverride({ date, kind, note }) {
  return adminFetch(`${BASE}/admin/calendar-overrides`, {
    method: 'POST',
    body: JSON.stringify({ date, kind, note: note || null }),
  });
}

export async function adminDeleteCalendarOverride(date) {
  return adminFetch(`${BASE}/admin/calendar-overrides/${date}`, { method: 'DELETE' });
}
