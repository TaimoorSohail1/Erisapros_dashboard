"""Immutable import history in file storage; Mongo retains a small hash-bound reference."""
import asyncio
import gzip
import hashlib
import json
from datetime import datetime

from app.services.atomic_records import AtomicRecords
from app.services.storage import StorageService


async def save_import_history(repo, key, snapshot):
    records = AtomicRecords(repo, 'filing_import_snapshots')
    previous = await records.get(key)
    if previous:
        return previous
    content = json.dumps(snapshot, sort_keys=True, separators=(',', ':')).encode()
    compressed = gzip.compress(content, mtime=0)
    storage = await asyncio.to_thread(
        StorageService().save_file, 'import-history-' + key + '.json.gz', 'application/gzip', compressed)
    return await records.insert(key, {
        'filing_id': snapshot['filing_id'], 'created_at': datetime.utcnow(),
        's3_key': storage['key'], 's3_bucket': storage.get('bucket'), 'storage_path': storage.get('local_path'),
        'sha256': hashlib.sha256(compressed).hexdigest(), 'file_size': len(compressed),
        'content_sha256': hashlib.sha256(content).hexdigest(),
    })


async def load_import_history(record):
    # Backward compatible with initial local fixtures; no production inline
    # records are required for the staged rollout.
    if 'filing' in record:
        return record
    compressed = await asyncio.to_thread(StorageService().load_pdf, record['s3_key'],
                                         record.get('s3_bucket'), record.get('storage_path'))
    if hashlib.sha256(compressed).hexdigest() != record['sha256']:
        raise ValueError('Import history checksum does not match its stored reference.')
    content = gzip.decompress(compressed)
    if hashlib.sha256(content).hexdigest() != record['content_sha256']:
        raise ValueError('Import history content does not match its stored reference.')
    return json.loads(content)
