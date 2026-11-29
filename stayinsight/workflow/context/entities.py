"""从业务库维表读取实体名称/ID映射；解析归一化与查询校验共用同一真值，不在提示词硬编码。"""
import sqlite3
from contextlib import closing

# 过滤列 -> (维表, ID列, 名称列)
ENTITY_SOURCES = {
    'channel_id': ('dim_channel', 'channel_id', 'channel_name'),
    'agent_id': ('dim_agent', 'agent_id', 'agent_name'),
    'hotel_id': ('dim_hotel', 'hotel_id', 'hotel_name'),
}


def load_entities(database):
    entities = {}
    with closing(sqlite3.connect('file:' + str(database).replace('\\', '/') + '?mode=ro', uri=True)) as conn:
        for column, (table, id_column, name_column) in ENTITY_SOURCES.items():
            rows = conn.execute(f'SELECT {id_column},{name_column} FROM {table}').fetchall()
            entities[column] = {str(ident): str(name) for ident, name in rows}
    return entities


def normalize_filters(filters, entities):
    """把过滤值中的实体名称确定性转换为ID；返回(新filters, 转换说明)。未知值原样保留，交给下游校验。"""
    normalized = dict(filters)
    notes = []
    for column, value in filters.items():
        mapping = entities.get(column)
        if not mapping:
            continue
        names = {name: ident for ident, name in mapping.items()}
        values = value if isinstance(value, list) else [value]
        converted = []
        for item in values:
            if isinstance(item, str) and item not in mapping and item in names:
                converted.append(names[item])
                notes.append(f'{column}: {item}→{names[item]}')
            else:
                converted.append(item)
        normalized[column] = converted if isinstance(value, list) else converted[0]
    return normalized, notes