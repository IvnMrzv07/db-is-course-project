"""MongoDB's BSONElementHasher for string _id and the live ownership table from config.chunks."""
from bisect import bisect_right
from dataclasses import dataclass
import hashlib
import os
import struct
import time


def hashed_id(identifier: str) -> int:
    value = identifier.encode('utf-8') + b'\x00'
    # seed 0, canonical BSON string type 15, BSON length includes the terminating zero
    digest = hashlib.md5(struct.pack('<iii', 0, 15, len(value)) + value, usedforsecurity=False).digest()
    return struct.unpack_from('<q', digest)[0]


def destinations():
    return tuple(os.getenv('WRITE_SHARDS', '').split())


def queue_for(shard):
    return 'corpus.store' + ('.' + shard if shard else '')


def ledger_name(shard):
    return 'content_' + shard.replace('-', '_') if shard else 'content'


@dataclass(frozen=True)
class Routes:
    bounds: tuple
    owners: tuple

    def owner(self, identifier):
        return self.owners[bisect_right(self.bounds, hashed_id(identifier))]


class ChunkMap:
    def __init__(self, router):
        self.router = router
        self.updated = 0
        self.routes = None

    async def current(self):
        if self.routes and time.monotonic() - self.updated < 5:
            return self.routes
        meta = await self.router.config.collections.find_one({'_id': 'content.source_documents'})
        if not meta or meta['key'] != {'_id': 'hashed'}:
            raise RuntimeError('Expected hashed content.source_documents')
        chunks = await self.router.config.chunks.find({'uuid': meta['uuid']}).sort('min', 1).to_list()
        if not chunks or any(c['shard'] not in destinations() for c in chunks):
            raise RuntimeError('Chunk ownership disagrees with WRITE_SHARDS')
        self.routes = Routes(tuple(int(c['min']['_id']) for c in chunks[1:]), tuple(c['shard'] for c in chunks))
        self.updated = time.monotonic()
        return self.routes
