-- TimescaleDB uzantısını aktif et
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- ─── Trafik Noktaları ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS traffic_locations (
    id          SERIAL PRIMARY KEY,
    name        VARCHAR(100) NOT NULL,
    code        VARCHAR(50) UNIQUE NOT NULL,   -- "FSM_AVRUPA", "OSMANGAZI_WEST" vs.
    lat         DOUBLE PRECISION NOT NULL,
    lon         DOUBLE PRECISION NOT NULL,
    type        VARCHAR(50) DEFAULT 'bridge',  -- bridge | intersection | highway
    is_active   BOOLEAN DEFAULT TRUE,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

-- Başlangıç verisi: FSM Boğaz Köprüsü
INSERT INTO traffic_locations (name, code, lat, lon, type) VALUES
    ('FSM Boğaz Köprüsü - Avrupa Girişi', 'FSM_AVRUPA', 41.0879, 29.0544, 'bridge'),
    ('FSM Boğaz Köprüsü - Anadolu Girişi', 'FSM_ANADOLU', 41.0743, 29.0606, 'bridge')
ON CONFLICT (code) DO NOTHING;

-- ─── Trafik Ölçümleri (TimescaleDB Hypertable) ────────────────────────────────
CREATE TABLE IF NOT EXISTS traffic_measurements (
    time            TIMESTAMPTZ NOT NULL,
    location_id     INTEGER NOT NULL REFERENCES traffic_locations(id),
    vehicle_count   INTEGER,              -- Araç sayısı
    average_speed   FLOAT,               -- Ortalama hız (km/h)
    density_index   FLOAT,               -- 0-1 arası yoğunluk indeksi
    direction       VARCHAR(20),         -- avrupa_to_anadolu | anadolu_to_avrupa
    source          VARCHAR(50)          -- ibb_api | sensor | manual
);

SELECT create_hypertable('traffic_measurements', 'time', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_traffic_location_time 
    ON traffic_measurements (location_id, time DESC);

-- ─── Hava Durumu Verileri ─────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS weather_data (
    time            TIMESTAMPTZ NOT NULL,
    location_id     INTEGER NOT NULL REFERENCES traffic_locations(id),
    temperature     FLOAT,               -- °C
    precipitation   FLOAT,              -- mm (rain)
    snowfall        FLOAT,              -- cm
    wind_speed      FLOAT,              -- km/h
    visibility      FLOAT,              -- metres
    weather_code    INTEGER,            -- WMO weather code
    is_forecast     BOOLEAN DEFAULT FALSE,
    fetched_at      TIMESTAMPTZ DEFAULT NOW()
);

SELECT create_hypertable('weather_data', 'time', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_weather_location_time 
    ON weather_data (location_id, time DESC);

-- ─── Tahmin Sonuçları ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS predictions (
    id              BIGSERIAL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    target_time     TIMESTAMPTZ NOT NULL,
    location_id     INTEGER NOT NULL REFERENCES traffic_locations(id),
    horizon_hours   INTEGER NOT NULL CHECK (horizon_hours IN (1, 2, 3, 6, 12, 24)),
    predicted_count INTEGER,
    predicted_speed FLOAT,
    density_index   FLOAT CHECK (density_index BETWEEN 0 AND 1),
    confidence      FLOAT CHECK (confidence BETWEEN 0 AND 1),
    model_name      VARCHAR(50),
    model_version   VARCHAR(50),
    features_used   JSONB               -- Hangi feature'lar kullanıldı
);

SELECT create_hypertable('predictions', 'created_at', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_predictions_target_time 
    ON predictions (location_id, target_time DESC);
CREATE INDEX IF NOT EXISTS idx_predictions_horizon 
    ON predictions (horizon_hours, created_at DESC);

-- ─── Model Versiyonları ───────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS model_registry (
    id              SERIAL PRIMARY KEY,
    name            VARCHAR(50) NOT NULL,
    version         VARCHAR(50) NOT NULL,
    location_id     INTEGER REFERENCES traffic_locations(id),
    horizon_hours   INTEGER,
    metrics         JSONB,               -- MAE, RMSE, R2 vs.
    artifact_path   VARCHAR(500),        -- Model dosyasının yolu
    is_active       BOOLEAN DEFAULT FALSE,
    trained_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(name, version, location_id, horizon_hours)
);

COMMENT ON TABLE traffic_measurements IS 'Raw traffic sensor data from Istanbul bridges and intersections';
COMMENT ON TABLE predictions IS 'Multi-horizon traffic density predictions (1h to 24h ahead)';
COMMENT ON TABLE weather_data IS 'Hourly weather observations and forecasts for traffic locations';
