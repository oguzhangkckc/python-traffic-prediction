const BASE = (import.meta.env.VITE_API_URL ?? "http://localhost:8001") + "/api/v1";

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
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function fetchLiveSegments() {
  const res = await fetch(`${BASE}/segments/live`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}
