-- Q01 渠道经营概览：按下单日统计，金额单位元
SELECT channel_name, COUNT(*) AS booked_orders,
 SUM(booked_amount_cents)/100.0 AS booked_gmv_yuan,
 SUM(net_amount_cents)/100.0 AS net_gmv_yuan,
 SUM(stayed_room_nights) AS stayed_room_nights,
 AVG(CASE WHEN order_status='cancelled' THEN 1.0 ELSE 0 END) AS cancellation_rate
FROM v_order_detail WHERE booking_date BETWEEN '2026-10-01' AND '2026-10-29'
GROUP BY channel_id,channel_name ORDER BY net_gmv_yuan DESC;

-- Q02 每周订单趋势，strftime的%W表示周一开始的周编号，不是ISO周编号
SELECT strftime('%Y-W%W',booking_date) AS week, channel_name, COUNT(*) AS orders
FROM v_order_detail GROUP BY week,channel_id,channel_name ORDER BY week,channel_id;

-- Q03 代理商净GMV排行和整体占比
WITH grouped AS (
 SELECT agent_id,agent_name,SUM(net_amount_cents) AS net_gmv_cents
 FROM v_order_detail WHERE booking_date BETWEEN '2026-10-01' AND '2026-10-29'
 GROUP BY agent_id,agent_name
)
SELECT *,net_gmv_cents*1.0/NULLIF(SUM(net_gmv_cents) OVER(),0) AS share
FROM grouped ORDER BY net_gmv_cents DESC LIMIT 10;

-- Q04 城市、代理商类型、供给方式的取消率（最少50单）
SELECT city,agent_type,supply_mode,COUNT(*) AS booked_orders,
 SUM(CASE WHEN order_status='cancelled' THEN 1 ELSE 0 END) AS cancelled_orders,
 AVG(CASE WHEN order_status='cancelled' THEN 1.0 ELSE 0 END) AS cancellation_rate
FROM v_order_detail GROUP BY city,agent_type,supply_mode HAVING COUNT(*)>=50
ORDER BY cancellation_rate DESC;

-- Q05 渠道A代理商房态lose率，两周对比
SELECT agent_id,agent_type,
 SUM(CASE WHEN stat_date BETWEEN '2026-10-01' AND '2026-10-07' THEN lose_count ELSE 0 END) AS baseline_lose,
 SUM(CASE WHEN stat_date BETWEEN '2026-10-01' AND '2026-10-07' THEN sample_count ELSE 0 END) AS baseline_samples,
 SUM(CASE WHEN stat_date BETWEEN '2026-10-08' AND '2026-10-14' THEN lose_count ELSE 0 END) AS current_lose,
 SUM(CASE WHEN stat_date BETWEEN '2026-10-08' AND '2026-10-14' THEN sample_count ELSE 0 END) AS current_samples
FROM v_availability_detail
WHERE channel_id='CH01' AND stat_date BETWEEN '2026-10-01' AND '2026-10-14'
GROUP BY agent_id,agent_type;

-- Q06 渠道B每日取消率
SELECT booking_date,COUNT(*) AS orders,
 AVG(CASE WHEN order_status='cancelled' THEN 1.0 ELSE 0 END) AS cancellation_rate
FROM v_order_detail WHERE channel_id='CH02' AND booking_date BETWEEN '2026-10-08' AND '2026-10-21'
GROUP BY booking_date ORDER BY booking_date;

-- Q07 城市、酒店档次的已完成每间夜交易额
SELECT city,hotel_tier,SUM(stayed_room_nights) AS stayed_room_nights,
 SUM(net_amount_cents)/100.0/NULLIF(SUM(stayed_room_nights),0) AS amount_per_stayed_room_night_yuan
FROM v_order_detail GROUP BY city,hotel_tier ORDER BY city,hotel_tier;

-- Q08 杭州活动前后每日下单量
SELECT booking_date,COUNT(*) AS orders,SUM(booked_amount_cents)/100.0 AS booked_gmv_yuan
FROM v_order_detail WHERE city='杭州' AND booking_date BETWEEN '2026-09-24' AND '2026-10-07'
GROUP BY booking_date ORDER BY booking_date;

-- Q09 两事实表按日期、渠道分别聚合后连接，避免明细多对多造成重复计数
WITH orders AS (
 SELECT booking_date AS day,channel_id,COUNT(*) AS orders,SUM(net_amount_cents) AS net_gmv_cents
 FROM v_order_detail GROUP BY booking_date,channel_id
), availability AS (
 SELECT stat_date AS day,channel_id,SUM(lose_count) AS lose_count,SUM(sample_count) AS sample_count
 FROM v_availability_detail GROUP BY stat_date,channel_id
)
SELECT a.day,a.channel_id,COALESCE(o.orders,0) AS orders,COALESCE(o.net_gmv_cents,0)/100.0 AS net_gmv_yuan,
 a.lose_count*1.0/a.sample_count AS lose_rate
FROM availability a LEFT JOIN orders o ON o.day=a.day AND o.channel_id=a.channel_id
ORDER BY a.day,a.channel_id;

-- Q10 按入住日而非下单日查看已完成间夜，该口径与下单周期不同
SELECT checkin_date,city,SUM(stayed_room_nights) AS stayed_room_nights
FROM v_order_detail WHERE order_status='completed'
GROUP BY checkin_date,city ORDER BY checkin_date,city;
