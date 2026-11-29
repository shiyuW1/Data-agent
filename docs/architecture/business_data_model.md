# StayInsight 合成业务数据底座 v1

本库为个人Data Agent项目的合成数据，不来自美团或其他企业，也不代表其正式口径。固定随机种子20261111，支持重复生成逻辑相同的数据。SQLite文件本身的二进制哈希可能随SQLite版本变化。

## 数据范围与结构

- 下单日期、房态统计日期：2026-08-01至2026-10-29，共90天。
- 数据快照截至2026-11-10。所有订单最终状态已确定，不包含待入住状态。
- 12家虚构代理商、4个虚构渠道、36家虚构酒店、6座城市、3种酒店档次。
- 每个代理商在每个城市覆盖一家酒店，并分发到4个渠道：共288条供给路径。
- 代理商类型是一手/二手；供给方式是路径属性，而不是代理商的固定属性。
- 金额以整数分存储，人民币展示时除以100，避免浮点货币累计误差。

```mermaid
erDiagram
    dim_agent ||--o{ dim_supply_route : supplies
    dim_channel ||--o{ dim_supply_route : distributes
    dim_hotel ||--o{ dim_supply_route : sells
    dim_supply_route ||--o{ fact_order : books
    dim_supply_route ||--o{ fact_availability_daily : compares
    dim_date ||--o{ fact_order : booking_and_stay_dates
    dim_date ||--o{ fact_availability_daily : stat_date
```

|表|一行表示什么|主键与关键字段|
|---|---|---|
|dim_date|一个自然日|date，星期、周末、模拟活动期标记|
|dim_agent|一家代理商|agent_id，agent_type，region|
|dim_channel|一个分销渠道|channel_id，channel_name，channel_category|
|dim_hotel|一家酒店|hotel_id，city，hotel_tier，reference_price_cents|
|dim_supply_route|代理商×渠道×酒店×供给方式的一条路径|route_id，4个业务字段组合唯一|
|fact_order|一笔酒店订单，可订多间房多晚|order_id，route_id，下单/入住/离店日期，房间数、晚数、金额、最终状态|
|fact_availability_daily|一天在一条供给路径上的房态比较汇总|stat_date＋route_id，sample_count，lose_count|
|dataset_metadata|一项生成配置|key，value（JSON编码）|

日期维度覆盖到快照日，包括订单入住、离店和取消日期。dim_date.is_campaign只是模拟活动期标记，不是法定节假日日历。酒店参考价是生成参数，不是实际成交均价。

## 提供两个分析视图

- v_order_detail：订单明细连接路径、代理商、渠道、酒店，同时计算预订间夜、完成间夜和扣退款金额。
- v_availability_detail：房态采样汇总连接相关维度。

视图是SQL逻辑层，不另存一份数据。各事实表关联维度都是多对一，生成时校验关联前后的记录数和总额，避免重复计数。

禁止直接按route_id把两张事实明细表连接后汇总。订单可以一天多笔，而房态是一日一路径一行，连接后sample_count会被重复多次。需要比较两类指标时，先各自聚合到相同粒度（如日期＋渠道），再连接，参考business_examples.sql的Q09。

## 指标口径 v1

默认按booking_date选取订单队列；房态使用stat_date。两个日期概念不可混用。

|指标|定义|注意|
|下单量|COUNT(*)|包括后来取消的订单|
|完成订单量|order_status='completed'的订单数|快照时最终状态|
|预订GMV|SUM(booked_amount_cents)/100|包括取消订单的原预订金额|
|扣退款GMV|SUM(booked_amount_cents-refund_amount_cents)/100|本样例取消全退；不是平台收入或利润|
|预订间夜|SUM(room_count*nights)|包括取消订单|
|完成间夜|仅completed订单的room_count*nights之和|是完成订单的间夜，非酒店所有可售房间|
|取消率|取消订单数/下单量|按下单日队列统计最终取消率，不是当天发生的取消事件率|
|预订客单价|预订GMV/下单量|元/订单，受间数和晚数影响|
|已完成每间夜交易额|扣退款GMV/完成间夜|元/间夜；此处取消全额退款|
|房态lose率|SUM(lose_count)/SUM(sample_count)|先汇总分子分母，不能AVG每日或分组lose率|

入住日分析需显式使用checkin_date。Q10把订单的所有间夜归到入住日，不能称为每天实际在住间夜；若要在住日分布，需将每笔订单按入住到离店前逐日展开。

本库没有曝光/点击/访问会话，也没有可售房间库存。因此不能计算真实浏览转化率、入住率。房态sample_count不能当作订单转化率分母。订单与房态采样独立生成，不能仅根据二者同期变化得出因果结论。

## 当前简化

不包含支付失败、部分退款、改期、跨币种、税费佣金、代理商历史归属变化、酒店房型和原始采样事件。维度在90天内保持不变。酒店名与代理商名均显式标为模拟。

这套粒度已足够做多指标查询、趋势、排行、周期对比、城市/渠道/供给方式/代理商类型下钻和只读SQL评估。后续扩展围绕目标问题增加真实所需字段，不必先堆很多空表。

