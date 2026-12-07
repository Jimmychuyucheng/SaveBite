-- SaveBite 初始資料表結構（依 docs/ARCHITECTURE.md §5 定案規格）
-- 目標資料庫：PostgreSQL 16

-- 1. 使用者表（對應 Cognito sub；登入後由後端 upsert，壓測時由腳本預先寫入）
CREATE TABLE users (
    id            UUID PRIMARY KEY,
    display_name  TEXT NOT NULL,
    email         TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. 店家表（開放資料匯入或提供者於地圖點選註冊）
CREATE TABLE stores (
    id             BIGSERIAL PRIMARY KEY,
    owner_user_id  UUID REFERENCES users(id),          -- 開放資料匯入的店家為 NULL
    source         TEXT NOT NULL CHECK (source IN ('open_data', 'user')),
    source_ref     TEXT,                               -- 開放資料原始 ID（支援冪等重匯）
    name           TEXT NOT NULL,
    category       TEXT,                               -- 餐飲分類（如觀光署 Class 或自訂）
    address        TEXT NOT NULL,
    lat            DOUBLE PRECISION NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng            DOUBLE PRECISION NOT NULL CHECK (lng BETWEEN -180 AND 180),
    geohash5       TEXT NOT NULL,                      -- 推播頻道 area:{geohash5} 與 SNS 過濾用
    phone          TEXT,
    opening_hours  TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, source_ref)
);

-- 附近店家 bounding box 查詢與區域查詢
CREATE INDEX stores_lat_lng_idx ON stores (lat, lng);
CREATE INDEX stores_geohash5_idx ON stores (geohash5);

-- 3. 剩食貼文表
CREATE TABLE listings (
    id              BIGSERIAL PRIMARY KEY,
    store_id        BIGINT NOT NULL REFERENCES stores(id),
    title           TEXT NOT NULL,
    food_type       TEXT NOT NULL,
    description     TEXT,
    photo_key       TEXT,                              -- S3 object key（photos/{uuid}.{ext}）
    quantity_total  INT NOT NULL CHECK (quantity_total > 0),
    remaining       INT NOT NULL CHECK (remaining >= 0 AND remaining <= quantity_total),
    price           INT NOT NULL DEFAULT 0 CHECK (price >= 0),
    original_price  INT CHECK (original_price IS NULL OR original_price >= 0),
    pickup_start    TIMESTAMPTZ NOT NULL,
    pickup_end      TIMESTAMPTZ NOT NULL CHECK (pickup_end > pickup_start),
    conditions      TEXT,                              -- 領取條件或備註
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'sold_out', 'expired', 'withdrawn')),
    version         INT NOT NULL DEFAULT 1,            -- 每次庫存或狀態變動 +1，前端丟棄舊訊息用
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 篩選有效貼文與到期下架掃描
CREATE INDEX listings_status_end_idx ON listings (status, pickup_end);
CREATE INDEX listings_store_active_idx
    ON listings (store_id, pickup_end)
    WHERE status = 'active';

-- 4. 預約交易表
CREATE TABLE reservations (
    id           BIGSERIAL PRIMARY KEY,
    listing_id   BIGINT NOT NULL REFERENCES listings(id),
    user_id      UUID NOT NULL REFERENCES users(id),
    qty          INT NOT NULL CHECK (qty > 0),
    status       TEXT NOT NULL DEFAULT 'held'
                 CHECK (status IN ('held', 'picked_up', 'released', 'cancelled')),
    pickup_code  TEXT NOT NULL,
    hold_until   TIMESTAMPTZ NOT NULL,                 -- 不超過貼文的 pickup_end
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 同一人對同一則貼文只能有一筆有效預約（取消或釋出後可再預約）
CREATE UNIQUE INDEX reservations_one_active_idx
    ON reservations (listing_id, user_id)
    WHERE status IN ('held', 'picked_up');

-- 安全網掃描逾時未取預約用（ARCHITECTURE.md §6.3）
CREATE INDEX reservations_held_until_idx
    ON reservations (hold_until)
    WHERE status = 'held';

-- 查詢使用者的預約清單（GET /me/reservations）
CREATE INDEX reservations_user_created_idx
    ON reservations (user_id, created_at DESC);

-- 5. 區域通知訂閱表（對應 SNS filter policy，每人一筆）
CREATE TABLE subscriptions (
    id                    BIGSERIAL PRIMARY KEY,
    user_id               UUID NOT NULL UNIQUE REFERENCES users(id),
    lat                   DOUBLE PRECISION NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng                   DOUBLE PRECISION NOT NULL CHECK (lng BETWEEN -180 AND 180),
    radius_km             NUMERIC(4,1) NOT NULL DEFAULT 2.0
                          CHECK (radius_km > 0 AND radius_km <= 5.0),
    food_types            TEXT[],                      -- NULL 表示全部分類
    geohash5_cells        TEXT[] NOT NULL,             -- 涵蓋半徑的 geohash5 格子
    sns_subscription_arn  TEXT,                        -- 使用者點確認信前為 'pending confirmation'
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
