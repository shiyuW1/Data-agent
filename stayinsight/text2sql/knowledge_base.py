"""BGE-M3 dense语义检索＋Milvus向量数据库，按ddl/description/qsql三类知识分层召回。"""
import json
import os
import re
from .corpus import build_documents,load_config

# 将文本编码为高维向量
class BGEEmbedder:
    def __init__(self,settings):
        from sentence_transformers import SentenceTransformer
        model=os.getenv('BGE_M3_MODEL_PATH') or settings['embedding_model']
        kwargs={'device':settings['embedding_device'],'trust_remote_code':False}
        if settings['embedding_revision']:
            kwargs['revision']=settings['embedding_revision']
        self.model=SentenceTransformer(model,**kwargs)
        self.model.max_seq_length=settings['embedding_max_length']
        self.batch_size=settings['embedding_batch_size']
        self.dim=self.model.get_sentence_embedding_dimension()
        if self.dim!=1024:
            raise ValueError('要求BGE-M3的1024维dense向量，不能替换为其他模型。')

    def encode(self,texts):
        return self.model.encode(texts,batch_size=self.batch_size,normalize_embeddings=True,show_progress_bar=False).tolist()

# 创建向量数据库，编码知识并写入
class SimpleKnowledgeBase:
    def __init__(self,root,embedder=None,client=None):
        settings,self.catalog,_=load_config(root)
        self.settings=settings
        self.documents,self.version=build_documents(root)
        prefix=settings['collection_prefix']
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,80}',prefix):
            raise ValueError('非法Milvus集合前缀。')
        self.collection_name=prefix+'_'+self.version[:16]
        # 先连服务，避免Milvus未开就下载/加载大型模型。
        if client is None:
            from pymilvus import MilvusClient
            kwargs={'uri':os.getenv('MILVUS_URI') or settings['milvus_uri'],'timeout':10}
            if os.getenv('MILVUS_TOKEN'):kwargs['token']=os.getenv('MILVUS_TOKEN')
            client=MilvusClient(**kwargs)
        self.client=client
        self.embedder=embedder

    def _embedding(self):
        if self.embedder is None:self.embedder=BGEEmbedder(self.settings)
        return self.embedder

    # 创建索引，编码知识并写入向量数据库
    def index(self):
        from pymilvus import DataType
        emb=self._embedding()
        if not self.client.has_collection(self.collection_name):
            schema=self.client.create_schema(auto_id=False,enable_dynamic_field=False)
            schema.add_field(field_name='id',datatype=DataType.VARCHAR,is_primary=True,max_length=64)
            schema.add_field(field_name='type',datatype=DataType.VARCHAR,max_length=32)
            schema.add_field(field_name='source',datatype=DataType.VARCHAR,max_length=256)
            schema.add_field(field_name='content',datatype=DataType.VARCHAR,max_length=16000)
            schema.add_field(field_name='dense_vector',datatype=DataType.FLOAT_VECTOR,dim=emb.dim)
            indexes=self.client.prepare_index_params()
            indexes.add_index(field_name='dense_vector',index_type='AUTOINDEX',metric_type='COSINE')
            self.client.create_collection(collection_name=self.collection_name,schema=schema,index_params=indexes,consistency_level='Strong')
        # 相同版本按稳定ID upsert，不drop其他集合。内容变更自动使用新版本集合。
        for start in range(0,len(self.documents),16):
            batch=self.documents[start:start+16]
            vectors=emb.encode([d['content'] for d in batch])
            self.client.upsert(collection_name=self.collection_name,data=[{**d,'dense_vector':v} for d,v in zip(batch,vectors)])
        self.client.flush(collection_name=self.collection_name)
        self.client.load_collection(collection_name=self.collection_name)
        return {'collection':self.collection_name,'documents':len(self.documents),'embedding_dim':emb.dim,'version':self.version}

    # 编码用户问题，并从三类知识向量数据库中进行索引
    def search(self,question):
        if not self.client.has_collection(self.collection_name):
            raise RuntimeError('当前知识版本未建索引。请先运行python -m scripts.build_text2sql_kb。')
        self.client.load_collection(collection_name=self.collection_name)
        # 检测不完整的初始化，避免中途失败的集合被当作完整知识库。
        for start in range(0,len(self.documents),100):
            ids=[d['id'] for d in self.documents[start:start+100]]
            found=self.client.get(collection_name=self.collection_name,ids=ids,output_fields=['id'])
            if {x['id'] for x in found}!=set(ids):
                raise RuntimeError('知识集合不完整，请重新执行索引构建。')
        vector=self._embedding().encode([question])[0]
        results=[]
        for kind in ['ddl','description','qsql']:
            hits=self.client.search(collection_name=self.collection_name,data=[vector],anns_field='dense_vector',
                filter=f'type == "{kind}"',limit=self.settings['top_k_per_type'],search_params={'metric_type':'COSINE'},
                output_fields=['id','content','type','source'])
            for hit in hits[0]:
                results.append({**hit['entity'],'id':str(hit['id']),'score':float(hit['distance'])})
        return results

    # 关闭连接
    def close(self):
        self.client.close()
