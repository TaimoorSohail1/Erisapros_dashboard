"""Small primary-read CAS store shared by durable commands and import ownership."""
import asyncio
from copy import deepcopy
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.read_preferences import ReadPreference

def _matches(document, query):
    for key, expected in query.items():
        if key == '$or':
            if not any(_matches(document, q) for q in expected):return False
            continue
        if key == '$and':
            if not all(_matches(document, q) for q in expected):return False
            continue
        actual=document.get(key)
        if not isinstance(expected,dict):
            if actual!=expected:return False
            continue
        for op,value in expected.items():
            if op=='$in' and actual not in value:return False
            if op=='$ne' and actual==value:return False
            if op=='$exists' and (key in document)!=value:return False
            if op=='$lte' and (actual is None or actual>value):return False
            if op=='$lt' and (actual is None or actual>=value):return False
            if op not in {'$in','$ne','$exists','$lte','$lt'}:raise ValueError('Unsupported memory CAS predicate')
    return True

class AtomicRecords:
    def __init__(self,repo,name):
        self.collection=repo.db.get_collection(name,read_preference=ReadPreference.PRIMARY) if hasattr(repo,'db') else None
        if self.collection is None:
            if not hasattr(repo,'_atomic_records'):repo._atomic_records={};repo._atomic_lock=asyncio.Lock()
            self.records=repo._atomic_records.setdefault(name,{})
            self.lock=repo._atomic_lock

    async def get(self,key):
        if self.collection is not None:return await self.collection.find_one({'_id':key})
        async with self.lock:return deepcopy(self.records.get(key))

    async def insert(self,key,document):
        doc={**deepcopy(document),'_id':key}
        if self.collection is not None:
            try:
                return await self.collection.find_one_and_update(
                    {'_id':key},{'$setOnInsert':doc},upsert=True,return_document=ReturnDocument.AFTER)
            except DuplicateKeyError:
                return await self.get(key)
        async with self.lock:
            self.records.setdefault(key,doc);return deepcopy(self.records[key])

    async def update(self,key,values,where=None):
        query={'_id':key,**(where or {})}
        if self.collection is not None:
            return await self.collection.find_one_and_update(query,{'$set':values},return_document=ReturnDocument.AFTER)
        async with self.lock:
            doc=self.records.get(key)
            if not doc or not _matches(doc,query):return None
            doc.update(deepcopy(values));return deepcopy(doc)

    async def find(self,query,limit=100):
        if self.collection is not None:
            return await self.collection.find(query).sort('created_at',1).limit(limit).to_list(limit)
        async with self.lock:
            return deepcopy(sorted([d for d in self.records.values() if _matches(d,query)],key=lambda d:d.get('created_at',''))[:limit])

    async def add_to_set(self, key, field, values):
        if self.collection is not None:
            return await self.collection.find_one_and_update(
                {'_id': key}, {'$addToSet': {field: {'$each': values}}}, return_document=ReturnDocument.AFTER)
        async with self.lock:
            doc = self.records.get(key)
            if doc is None:
                return None
            target = doc.setdefault(field, [])
            for value in values:
                if value not in target:
                    target.append(deepcopy(value))
            return deepcopy(doc)
