PRAGMA foreign_keys=ON;
CREATE TABLE dim_date (
 date TEXT PRIMARY KEY, year INTEGER NOT NULL, month INTEGER NOT NULL,
 day_of_week INTEGER NOT NULL CHECK(day_of_week BETWEEN 1 AND 7),
 is_weekend INTEGER NOT NULL CHECK(is_weekend IN (0,1)), is_campaign INTEGER NOT NULL CHECK(is_campaign IN (0,1))
);
CREATE TABLE dim_agent (
 agent_id TEXT PRIMARY KEY, agent_name TEXT NOT NULL,
 agent_type TEXT NOT NULL CHECK(agent_type IN ('一手','二手')),
 region TEXT NOT NULL
);
CREATE TABLE dim_channel (
 channel_id TEXT PRIMARY KEY, channel_name TEXT NOT NULL, channel_category TEXT NOT NULL
);
CREATE TABLE dim_hotel (
 hotel_id TEXT PRIMARY KEY, hotel_name TEXT NOT NULL, city TEXT NOT NULL,
 hotel_tier TEXT NOT NULL, reference_price_cents INTEGER NOT NULL CHECK(reference_price_cents>0)
);
CREATE TABLE dim_supply_route (
 route_id TEXT PRIMARY KEY,
 agent_id TEXT NOT NULL REFERENCES dim_agent(agent_id),
 channel_id TEXT NOT NULL REFERENCES dim_channel(channel_id),
 hotel_id TEXT NOT NULL REFERENCES dim_hotel(hotel_id),
 supply_mode TEXT NOT NULL CHECK(supply_mode IN ('直连','预付')),
 UNIQUE(agent_id,channel_id,hotel_id,supply_mode)
);
CREATE TABLE fact_order (
 order_id TEXT PRIMARY KEY,
 booking_date TEXT NOT NULL REFERENCES dim_date(date),
 route_id TEXT NOT NULL REFERENCES dim_supply_route(route_id),
 checkin_date TEXT NOT NULL REFERENCES dim_date(date),
 checkout_date TEXT NOT NULL REFERENCES dim_date(date),
 room_count INTEGER NOT NULL CHECK(room_count>0), nights INTEGER NOT NULL CHECK(nights>0),
 booked_amount_cents INTEGER NOT NULL CHECK(booked_amount_cents>0),
 order_status TEXT NOT NULL CHECK(order_status IN ('completed','cancelled')),
 cancelled_date TEXT REFERENCES dim_date(date),
 refund_amount_cents INTEGER NOT NULL CHECK(refund_amount_cents>=0),
 CHECK(checkin_date>booking_date),
 CHECK(julianday(checkout_date)-julianday(checkin_date)=nights),
 CHECK((order_status='completed' AND cancelled_date IS NULL AND refund_amount_cents=0)
 OR (order_status='cancelled' AND cancelled_date>=booking_date AND cancelled_date<=checkin_date
     AND refund_amount_cents=booked_amount_cents))
);
CREATE TABLE fact_availability_daily (
 stat_date TEXT NOT NULL REFERENCES dim_date(date),
 route_id TEXT NOT NULL REFERENCES dim_supply_route(route_id),
 sample_count INTEGER NOT NULL CHECK(sample_count>0),
 lose_count INTEGER NOT NULL CHECK(lose_count BETWEEN 0 AND sample_count),
 PRIMARY KEY(stat_date,route_id)
);
CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX idx_order_date_route ON fact_order(booking_date,route_id);
CREATE INDEX idx_order_route_date ON fact_order(route_id,booking_date);
CREATE INDEX idx_route_channel_agent ON dim_supply_route(channel_id,agent_id);
CREATE INDEX idx_availability_route_date ON fact_availability_daily(route_id,stat_date);
CREATE VIEW v_order_detail AS
 SELECT o.*, r.agent_id,a.agent_name,a.agent_type,r.channel_id,c.channel_name,
 r.hotel_id,h.hotel_name,h.city,h.hotel_tier,r.supply_mode,
 o.room_count*o.nights AS booked_room_nights,
 CASE WHEN o.order_status='completed' THEN o.room_count*o.nights ELSE 0 END AS stayed_room_nights,
 o.booked_amount_cents-o.refund_amount_cents AS net_amount_cents
 FROM fact_order o JOIN dim_supply_route r USING(route_id)
 JOIN dim_agent a USING(agent_id) JOIN dim_channel c USING(channel_id) JOIN dim_hotel h USING(hotel_id);
CREATE VIEW v_availability_detail AS
 SELECT f.*,r.agent_id,a.agent_name,a.agent_type,r.channel_id,c.channel_name,
 r.hotel_id,h.hotel_name,h.city,h.hotel_tier,r.supply_mode
 FROM fact_availability_daily f JOIN dim_supply_route r USING(route_id)
 JOIN dim_agent a USING(agent_id) JOIN dim_channel c USING(channel_id) JOIN dim_hotel h USING(hotel_id);
