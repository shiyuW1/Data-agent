"""Reviewed method memory: SQLite source of truth, separate Milvus vector collection."""
import json
import sqlite3
from stayinsight.workflow.persistence.storage import digest
from stayinsight.workflow.persistence.evidence import EvidenceStore


class ExperienceMemory:
    def __init__(self, path, knowledge_base=None):
        self.conn=sqlite3.connect(path)
        self.conn.execute('''CREATE TABLE IF NOT EXISTS experiences (
            id TEXT PRIMARY KEY, owner TEXT, metric_version TEXT, status TEXT,
            metrics TEXT, text TEXT, source_run TEXT, review_note TEXT)''');self.conn.commit()
        self.kb=knowledge_base
        model_tag=digest({k:knowledge_base.settings[k] for k in ['embedding_model','embedding_revision','embedding_max_length']})[:12] if knowledge_base else 'offline'
        self.collection='stayinsight_experience_'+model_tag

    def close(self):self.conn.close()

    def candidate(self,run):
        accepted=EvidenceStore.accepted(run)
        if run['status']!='completed' or run['mode']!='live' or not accepted:return None
        methods=sorted({v['tool'] for v in accepted.values()})
        text='适用指标：'+', '.join(run['task']['metric_ids'])+'。已执行方法：'+', '.join(methods)+\
             '。只作为方法候选，需重新取数；不包含旧结果作为新任务答案。'
        eid='M_'+digest([run['owner'],run['run_id']])[:20]
        with self.conn:self.conn.execute('INSERT OR IGNORE INTO experiences VALUES (?,?,?,?,?,?,?,?)',
            (eid,run['owner'],run['metric_version'],'candidate',json.dumps(run['task']['metric_ids']),text,run['run_id'],''))
        return eid

    # 按用户列出全部经验记录
    def list(self,owner):
        self.conn.row_factory=sqlite3.Row
        return [dict(r) for r in self.conn.execute('SELECT * FROM experiences WHERE owner=? ORDER BY id',(owner,))]

    def review(self,eid,owner,approve,note):
        if not note.strip():raise ValueError('审核或撤回必须填写说明')
        row=self.conn.execute('SELECT owner FROM experiences WHERE id=?',(eid,)).fetchone()
        if not row or row[0]!=owner:raise PermissionError('经验不属于当前用户')
        with self.conn:self.conn.execute('UPDATE experiences SET status=?,review_note=? WHERE id=?',
            ('approved' if approve else 'retired',note,eid))

    def index(self,owner):
        if self.kb is None:raise ValueError('索引需要Milvus与BGE-M3')
        from pymilvus import DataType
        client=self.kb.client
        if not client.has_collection(self.collection):
            schema=client.create_schema(auto_id=False,enable_dynamic_field=False)
            schema.add_field(field_name='id',datatype=DataType.VARCHAR,is_primary=True,max_length=64)
            schema.add_field(field_name='vector',datatype=DataType.FLOAT_VECTOR,dim=1024)
            indexes=client.prepare_index_params();indexes.add_index(field_name='vector',index_type='AUTOINDEX',metric_type='COSINE')
            client.create_collection(collection_name=self.collection,schema=schema,index_params=indexes,consistency_level='Strong')
        rows=[r for r in self.list(owner) if r['status']=='approved']
        if rows:
            vectors=self.kb._embedding().encode([r['text'] for r in rows])
            client.upsert(collection_name=self.collection,data=[{'id':r['id'],'vector':v} for r,v in zip(rows,vectors)])
            client.flush(collection_name=self.collection)
        return len(rows)

    def search(self,question,owner,metric_version,metrics):
        # 先在sqlite 做硬过滤：同 owner、approved、相同 metric_version、指标集合有交集
        allowed=[r for r in self.list(owner) if r['status']=='approved' and r['metric_version']==metric_version
                 and set(json.loads(r['metrics'])) & set(metrics)]
        if not allowed:return []
        # 再到 Milvus：把候选 id 放进 id in [..] 过滤，向量召回 top‑3
        if self.kb is None:raise ValueError('经验检索需要真实向量库，不回退为假检索')
        if not self.kb.client.has_collection(self.collection):raise ValueError('已审核经验尚未建立向量索引')
        ids=[r['id'] for r in allowed]
        self.kb.client.load_collection(collection_name=self.collection)
        hits=self.kb.client.search(collection_name=self.collection,
            data=self.kb._embedding().encode([question]),anns_field='vector',
            filter='id in '+json.dumps(ids),limit=3,output_fields=['id'],search_params={'metric_type':'COSINE'})
        by_id={r['id']:r for r in allowed}
        # 返回：id、method 文本、审核备注、相似度分数（distance）
        return [{'id':str(h['id']),'method':by_id[str(h['id'])]['text'],
                 'review_note':by_id[str(h['id'])]['review_note'],'score':float(h['distance'])}
                for h in hits[0] if str(h['id']) in by_id]
