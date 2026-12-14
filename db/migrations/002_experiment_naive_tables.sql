-- 實驗三（ARCHITECTURE.md §9）天真寫法對照用隔離資料表
--
-- 用途：驗證「先 SELECT 再 UPDATE」在高併發下確實會發生超賣（remaining 變成負數），
-- 作為正式防超賣寫法（原子條件 UPDATE）的 baseline 對照組。
--
-- 設計重點：
-- 1. 刻意不加 CHECK (remaining >= 0)，讓超賣現象能被完整觀測與量化。
-- 2. 與正式表 listings / reservations 完全隔離，絕不削弱正式表的資料庫層防線。

CREATE TABLE exp_naive_listings (
    id              BIGSERIAL PRIMARY KEY,
    store_id        BIGINT NOT NULL REFERENCES stores(id),
    title           TEXT NOT NULL,
    food_type       TEXT NOT NULL,
    quantity_total  INT NOT NULL CHECK (quantity_total > 0),
    remaining       INT NOT NULL,                      -- 刻意不設 >= 0，供實驗三觀測超賣
    price           INT NOT NULL DEFAULT 0 CHECK (price >= 0),
    pickup_start    TIMESTAMPTZ NOT NULL,
    pickup_end      TIMESTAMPTZ NOT NULL CHECK (pickup_end > pickup_start),
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'sold_out', 'expired', 'withdrawn')),
    version         INT NOT NULL DEFAULT 1,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE exp_naive_reservations (
    id           BIGSERIAL PRIMARY KEY,
    listing_id   BIGINT NOT NULL REFERENCES exp_naive_listings(id) ON DELETE CASCADE,
    user_id      UUID NOT NULL REFERENCES users(id),
    qty          INT NOT NULL CHECK (qty > 0),
    status       TEXT NOT NULL DEFAULT 'held'
                 CHECK (status IN ('held', 'picked_up', 'released', 'cancelled')),
    pickup_code  TEXT NOT NULL,
    hold_until   TIMESTAMPTZ NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX exp_naive_reservations_listing_idx ON exp_naive_reservations (listing_id);
