"""SQL response protocol validation, independent of orchestration."""
from datetime import date

def validate_response(response,context,retrieved):
    fields={'status','message','sql','params','date_ranges','knowledge_ids'}
    if not isinstance(response,dict) or set(response)!=fields:
        raise ValueError('模型JSON字段不符合约定。')
    if response['status'] not in ('query','clarify','unsupported') or not isinstance(response['message'],str):
        raise ValueError('模型状态或说明不合法。')
    ids=response['knowledge_ids']
    if not isinstance(ids,list) or any(not isinstance(x,str) for x in ids) or len(ids)!=len(set(ids)) or not set(ids).issubset({r['id'] for r in retrieved}):
        raise ValueError('模型引用了不存在或重复的知识编号。')
    if response['status']!='query':
        if response['sql']!='' or response['params']!={} or response['date_ranges']!=[]:
            raise ValueError('澄清/不支持状态不得携带可执行SQL。')
        return
    if not ids:
        raise ValueError('执行SQL需要引用真实检索知识。')
    ranges=response['date_ranges']
    if not isinstance(ranges,list) or not ranges:
        raise ValueError('必须声明查询的时间口径和范围。')
    catalog=context['catalog']
    spans={'booking_date':catalog['booking_date_range'],'stat_date':catalog['stat_date_range'],'checkin_date':context['checkin_date_range']}
    for r in ranges:
        if not isinstance(r,dict) or set(r)!={'column','start','end'} or not isinstance(r['column'],str) or r['column'] not in spans:
            raise ValueError('时间口径声明错误。')
        start=date.fromisoformat(r['start']);end=date.fromisoformat(r['end'])
        if str(start)!=r['start'] or str(end)!=r['end'] or start>end:
            raise ValueError('日期必须为YYYY-MM-DD，且起始不晚于结束。')
        lo,hi=spans[r['column']]
        if r['start']<lo or r['end']>hi:
            raise ValueError(f'日期超出{r["column"]}覆盖{lo}至{hi}，应澄清，不能替换周期。')

