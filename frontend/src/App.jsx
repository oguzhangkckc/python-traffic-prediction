import { useState, useEffect } from "react";
import { fetchHealth, fetchLocations, fetchPredictions } from "./api";

function densityColor(d) {
  if (d < 0.3) return "#22c55e";
  if (d < 0.6) return "#f59e0b";
  if (d < 0.8) return "#f97316";
  return "#ef4444";
}

function densityLabel(d) {
  if (d < 0.3) return "Açık";
  if (d < 0.6) return "Orta";
  if (d < 0.8) return "Yoğun";
  return "Tıkanık";
}

function formatTime(iso) {
  return new Date(iso).toLocaleString("tr-TR", {
    timeZone: "Europe/Istanbul",
    month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

function HealthTab() {
  const [data, setData] = useState(null);
  useEffect(() => {
    fetchHealth().then(setData).catch(() => setData({ status: "error" }));
  }, []);
  if (!data) return <p className="loading">Yükleniyor…</p>;
  const rows = [
    { label: "API Durumu", value: data.status === "healthy" ? "Sağlıklı" : "Hatalı", ok: data.status === "healthy" },
    { label: "Veritabanı", value: data.database ? "Bağlı" : "Bağlantı yok", ok: data.database },
    { label: "Redis Cache", value: data.cache ? "Bağlı" : "Bağlantı yok", ok: data.cache },
    { label: "Versiyon", value: data.version, ok: true },
  ];
  return (
    <div className="status-list">
      {rows.map((r) => (
        <div className="status-row" key={r.label}>
          <span className="status-label">{r.label}</span>
          <span className={`badge ${r.ok ? "ok" : "err"}`}>
            <span className="dot" />{r.value}
          </span>
        </div>
      ))}
    </div>
  );
}

function LocationsTab() {
  const [locs, setLocs] = useState(null);
  useEffect(() => {
    fetchLocations().then(setLocs).catch(() => setLocs([]));
  }, []);
  if (!locs) return <p className="loading">Yükleniyor…</p>;
  return (
    <div className="loc-list">
      {locs.map((l) => (
        <div className="loc-card" key={l.code}>
          <div>
            <div className="loc-name">{l.name}</div>
            <div className="loc-meta">{l.code} · {l.lat.toFixed(4)}, {l.lon.toFixed(4)}</div>
          </div>
          <span className="loc-badge">{l.type}</span>
        </div>
      ))}
    </div>
  );
}

function PredictionsTab() {
  const [location, setLocation] = useState("FSM_AVRUPA");
  const [locs, setLocs] = useState([]);
  const [preds, setPreds] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [generatedAt, setGeneratedAt] = useState(null);
  const [showRaw, setShowRaw] = useState(false);

  useEffect(() => {
    fetchLocations().then(setLocs).catch(() => {});
  }, []);

  function generate() {
    setLoading(true);
    setError(null);
    setPreds(null);
    fetchPredictions(location)
      .then((d) => {
        const arr = Array.isArray(d) ? d : [d];
        setPreds(arr);
        setGeneratedAt(new Date());
      })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }

  const fromCache = preds && preds.every((p) => p.cached);

  return (
    <>
      {/* Lokasyon seçici + buton */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16, flexWrap: "wrap", gap: 10 }}>
        <div className="selector" style={{ margin: 0 }}>
          {locs.map((l) => (
            <button
              key={l.code}
              className={`sel-btn${location === l.code ? " active" : ""}`}
              onClick={() => { setLocation(l.code); setPreds(null); setGeneratedAt(null); }}
            >
              {l.code}
            </button>
          ))}
        </div>
        <button className="tab active" style={{ whiteSpace: "nowrap" }} onClick={generate} disabled={loading}>
          {loading ? "Üretiliyor…" : "Tahmin Oluştur"}
        </button>
      </div>

      {/* Durum satırı */}
      {generatedAt && !loading && (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
          <span style={{ fontSize: "0.8rem", color: "#64748b" }}>
            Oluşturuldu: {generatedAt.toLocaleTimeString("tr-TR")}
            {fromCache && <span className="cached-tag" style={{ marginLeft: 8 }}>⚡ Tümü cache'den</span>}
          </span>
          <button
            className="sel-btn"
            style={{ fontSize: "0.75rem", padding: "4px 10px" }}
            onClick={() => setShowRaw((v) => !v)}
          >
            {showRaw ? "Kartları Göster" : "Ham JSON"}
          </button>
        </div>
      )}

      {loading && (
        <div style={{ textAlign: "center", padding: "48px 0" }}>
          <div style={{ fontSize: "2rem", marginBottom: 12 }}>⚙️</div>
          <p className="loading">Model çalışıyor, tahminler üretiliyor…</p>
        </div>
      )}
      {error && <p className="error">Hata: {error}</p>}

      {!loading && !error && !preds && (
        <div style={{ textAlign: "center", padding: "64px 0", color: "#334155" }}>
          <div style={{ fontSize: "3rem", marginBottom: 12 }}>🚦</div>
          <p>Lokasyon seçip <strong style={{ color: "#60a5fa" }}>Tahmin Oluştur</strong>'a bas.</p>
        </div>
      )}

      {/* Ham JSON görünümü */}
      {!loading && !error && preds && showRaw && (
        <pre style={{
          background: "#0d1520", border: "1px solid #1e3a5f", borderRadius: 10,
          padding: 20, fontSize: "0.75rem", color: "#7dd3fc",
          overflowX: "auto", lineHeight: 1.6,
        }}>
          {JSON.stringify(preds, null, 2)}
        </pre>
      )}

      {/* Kart görünümü */}
      {!loading && !error && preds && !showRaw && (
        <div className="cards">
          {preds.map((p) => {
            const d = p.density_index;
            const color = densityColor(d);
            const speed = ((1 - d) * 120).toFixed(1);
            return (
              <div className="card" key={p.horizon_hours}>
                <div className="card-header">
                  <span className="card-title">Tahmin</span>
                  <span className="horizon-pill">{p.horizon_hours}h sonra</span>
                </div>
                <div>
                  <div className="card-value" style={{ color }}>
                    {(d * 100).toFixed(1)}%
                  </div>
                  <div className="card-sub">Yoğunluk · {densityLabel(d)}</div>
                </div>
                <div className="density-bar">
                  <div className="density-fill" style={{ width: `${d * 100}%`, background: color }} />
                </div>
                <div className="card-sub" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <span>⏱ {formatTime(p.target_time)} (IST)</span>
                  <span>🚗 ~{speed} km/h</span>
                  <span>🤖 {p.model_name} · güven %{(p.confidence * 100).toFixed(0)}</span>
                </div>
                {p.cached && <span className="cached-tag">⚡ Redis cache</span>}
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}

export default function App() {
  const [tab, setTab] = useState("predictions");
  const [health, setHealth] = useState(null);

  useEffect(() => {
    fetchHealth().then(setHealth).catch(() => setHealth({ status: "error" }));
  }, []);

  const isOk = health?.status === "healthy";

  return (
    <div className="app">
      <div className="header">
        <h1>Istanbul <span>Trafik Tahmin</span> Sistemi</h1>
        <span className={`badge ${isOk ? "ok" : "err"}`}>
          <span className="dot" />
          {health ? (isOk ? "API Sağlıklı" : "API Hatalı") : "Bağlanıyor…"}
        </span>
      </div>

      <div className="tabs">
        {[
          { id: "predictions", label: "Tahminler" },
          { id: "locations",   label: "Lokasyonlar" },
          { id: "health",      label: "Sistem Durumu" },
        ].map((t) => (
          <button key={t.id} className={`tab${tab === t.id ? " active" : ""}`} onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      {tab === "predictions" && <PredictionsTab />}
      {tab === "locations"   && <LocationsTab />}
      {tab === "health"      && <HealthTab />}
    </div>
  );
}
