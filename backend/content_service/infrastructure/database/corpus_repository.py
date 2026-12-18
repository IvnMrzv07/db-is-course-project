"""Mongo persistence for the stage 9–12 corpus; transactions are scoped per batch."""
import asyncio
from copy import copy
import os
from contracts.shard_routes import destinations, ledger_name, ChunkMap
import re
import time
from datetime import datetime, timezone, timedelta
from uuid import UUID
from beanie import UpdateResponse, init_beanie
from pymongo.errors import PyMongoError
from content_service.application.dtos.document_query import DocumentQuery
from content_service.application.ports.corpus_store import DocumentNotEditable, EditConflict, StoreUnavailable
from content_service.application.services.commands.search_index_events import DOCUMENT_FIELDS, index_event
from content_service.infrastructure.database.availability import is_unavailable
from content_service.infrastructure.database.read_preference import WRITE_PATH
from content_service.infrastructure.database.models.corpus_document import CorpusDocument
from contracts.load_ids import LOAD_SCOPE
from contracts.resilience import jitter
from contracts.messages import SEARCH_INDEX_QUEUE

# Лічильники шардів на панелі: вибірка, що не вклалася в SAMPLE_SECONDS, робить шард недоступним лише тоді, коли він
# мовчить довше за SLOW_GRACE_SECONDS. Під MAX-записом на ноутбуці справному шарду іноді треба ~2 с, і панель показувала
# «Немає зв'язку» для другого шарда поруч зі справді зупиненим (18.12.2026).
SAMPLE_SECONDS = 1.5
SLOW_GRACE_SECONDS = 10.0

# One counter document per scope makes concurrent batch transactions conflict on it (measured: 4 writers were
# slower than 1). Each batch increments one of these slots instead; readers sum them.
COUNTER_SLOTS = 64
# Sent outbox rows are only kept for inspection; without a TTL they grow with the corpus.
OUTBOX_SENT_TTL_SECONDS = 24 * 3600
BASE_INDEXES = ((('corpus_scope', 1), ('publication_status', 1), ('_id', 1)),
                (('corpus_scope', 1), ('metadata.document_type', 1), ('_id', 1)))
# The common paged match/map list can find its keys without fetching player arrays
# for skipped rows. The partial index adds no entries for the load generator.
FACTUAL_PAGE_INDEX = [('corpus_scope', 1), ('metadata.document_type', 1), ('publication_status', 1), ('_id', 1)]
FACTUAL_DATE_INDEX = [('corpus_scope', 1), ('publication_status', 1), ('metadata.played_at', 1), ('_id', 1)]
DOMAIN_INDEXES = tuple(((f'metadata.{field}', 1), ('_id', 1)) for field in ('tournament', 'team1', 'team2', 'played_at'))
# "Lean" domain indexes skip load documents: fewer B-trees per write. Chosen when the store is (re)created.
LEAN_SUFFIX = '_factual'
SNAPSHOT_FIELDS = ('snapshot_sha256', 'template_version')
CORPUS_SCOPES = ('kaggle-cs', 'synthetic-cs', LOAD_SCOPE)
# Load documents are not searched, and their index events would copy every text once more into the outbox.
INDEXED_SCOPES = ('kaggle-cs', 'synthetic-cs')
# Driver-side limit of one batch transaction. `with_transaction` alone retries for 120 s when a shard is absent,
# whatever timeout is configured on the client (measured), and would hold every consumer slot that long.
COMMIT_TIMEOUT_SECONDS = 20
LOAD_COUNT_LIMIT = 10_000
MIGRATION_COMMAND = 'python tools/ops/schema_migrate.py apply --snapshot <snapshot_id>'  # filtered `load-cs` lists count at most this many matches


def counter_id(scope: str, batch_id: str) -> str:
    """Deterministic slot of a batch: a retried transaction touches the same document."""
    return f'{scope}#{UUID(batch_id).int % COUNTER_SLOTS:02d}'


def counters_by_scope(rows) -> dict:
    """Sum slot documents (`scope#NN`) with the per-scope base document (`scope`)."""
    totals: dict[str, int] = {}
    for row in rows:
        scope = row['_id'].split('#', 1)[0]
        totals[scope] = totals.get(scope, 0) + row['stored_documents']
    return totals


def require_same_snapshot(existing: dict, document: dict) -> None:
    known = existing.get('metadata') or {}
    if any(known.get(field) != document['metadata'].get(field) for field in SNAPSHOT_FIELDS):
        raise ValueError(f'Existing document belongs to another snapshot/template; migration required: {MIGRATION_COMMAND}')


def mongo_filter(query: DocumentQuery) -> dict:
    result = {"corpus_scope": query.corpus_scope, "publication_status": "published"}
    conditions = []
    if query.q.strip():
        literal = {"$regex": re.escape(query.q.strip()), "$options": "i"}
        conditions.append({"$or": [{"title": literal}, {"text": literal}]})
    if query.document_type:
        result["metadata.document_type"] = query.document_type
    if query.tournament:
        result["metadata.tournament"] = query.tournament
    if query.team and query.team.strip():
        # Case-insensitive part of the name: «vitality» finds «Team Vitality» (both team fields).
        team = {"$regex": re.escape(query.team.strip()), "$options": "i"}
        conditions.append({"$or": [{"metadata.team1": team}, {"metadata.team2": team}]})
    if query.date_from or query.date_to:
        bounds = {}
        if query.date_from:
            bounds["$gte"] = query.date_from
        if query.date_to:
            bounds["$lt"] = (datetime.fromisoformat(query.date_to) + timedelta(days=1)).date().isoformat()
        result["metadata.played_at"] = bounds
    if conditions:
        result["$and"] = conditions
    return result


def public(document):
    if document is None:
        return None
    return {**{k: v for k, v in document.items() if k != "_id"}, "id": document["_id"]}


SORT_ORDERS = {'id': {'_id': 1},
               # Same direction on both keys: the date index is walked backwards instead of sorting in memory.
               'newest': {'metadata.played_at': -1, '_id': -1},
               'oldest': {'metadata.played_at': 1, '_id': 1}}


async def read_page(db, preference, where, offset, limit, *, allow_partial=False, timeout_ms=2000, sort='id'):
    """Merge narrow keys first on deep pages. Only fetch the selected page's documents."""
    order = SORT_ORDERS[sort]
    projection_keys = {'_id': 1, **({'metadata.played_at': 1} if sort != 'id' else {})}

    async def fetch(query, skip, projection):
        reply = await db.command({'find': 'source_documents', 'filter': query, 'projection': projection,
                                  'sort': order, 'skip': skip, 'limit': limit, 'singleBatch': True,
                                  'allowPartialResults': allow_partial, 'maxTimeMS': timeout_ms},
                                 read_preference=preference)
        cursor = reply['cursor']
        return cursor['firstBatch'], bool(cursor.get('partialResultsReturned'))

    if offset < 100:
        return await fetch(where, offset, {'text': 0})
    # mongos sends skip + limit to each shard before merging its sorted results.
    # Preserve all filters on the second read in case a record changed between reads.
    keys, incomplete = await fetch(where, offset, projection_keys)
    if not keys:
        return [], incomplete
    ids = [row['_id'] for row in keys]
    docs, partial = await fetch({**where, '_id': {'$in': ids}}, 0, {'text': 0})
    return docs, incomplete or partial


class MongoCorpusRepository:
    def __init__(self, database, *, index_events: bool = False, index_scopes=INDEXED_SCOPES,
                 commit_timeout: float = COMMIT_TIMEOUT_SECONDS, read_preference=WRITE_PATH):
        self.db = database
        self.ledgers = {'': self}
        self.routing = None
        self.last_stats = {}
        self.last_ok = {}  # напрям → time.monotonic() останньої успішної вибірки
        self.documents = database.source_documents
        # Read-only paths (document lists, counters, write-rate statistics) follow READ_PREFERENCE. Transactions,
        # the outbox and the point read (it shows a document right after its edit) keep the PRIMARY handles above.
        self.read_preference = read_preference
        self.read_documents = self.documents.with_options(read_preference=read_preference)
        self.read_counters = database.corpus_counters.with_options(read_preference=read_preference)
        self.read_batches = database.committed_batches.with_options(read_preference=read_preference)
        # Beanie binds database settings to the class. Give each repository its own binding.
        class BoundCorpusDocument(CorpusDocument):
            pass

        self.document_model = BoundCorpusDocument
        # When enabled (cs-sharded stand), every committed batch also stages a `search.index` event
        # in the same transaction, so the search index can never miss a committed document.
        self.index_events = index_events
        self.index_scopes = frozenset(index_scopes)
        self.commit_timeout = commit_timeout
        # Direct callers can bypass the AMQP consumer's prefetch limit. Bound the
        # number of simultaneous transactions on each destination independently.
        self._batch_concurrency = max(1, int(os.getenv('CONTENT_CONCURRENCY', '4')))
        self._batch_slots = asyncio.Semaphore(self._batch_concurrency)

    def bind_ledgers(self):
        if destinations():
            self.routing = ChunkMap(self.db.client)
        for lane in destinations():
            ledger = copy(self)
            ledger._batch_slots = asyncio.Semaphore(self._batch_concurrency)
            ledger.db = self.db.client[ledger_name(lane)]
            ledger.read_counters = ledger.db.corpus_counters.with_options(read_preference=self.read_preference)
            ledger.read_batches = ledger.db.committed_batches.with_options(read_preference=self.read_preference)
            self.ledgers[lane] = ledger

    async def initialize(self, *, lean_indexes: bool | None = None):
        if lean_indexes is None:  # services keep whichever profile the store was created with
            lean_indexes = any(name.endswith(LEAN_SUFFIX) for name in await self.documents.index_information())
        for fields in BASE_INDEXES:
            await self.documents.create_index(list(fields))
        for fields in (FACTUAL_PAGE_INDEX, FACTUAL_DATE_INDEX):
            await self.documents.create_index(fields, partialFilterExpression={'corpus_scope': 'kaggle-cs'})
        for fields in DOMAIN_INDEXES:
            options = {'name': '_'.join(f'{field}_{order}' for field, order in fields) + LEAN_SUFFIX,
                       'partialFilterExpression': {'corpus_scope': {'$in': list(INDEXED_SCOPES)}}} if lean_indexes else {}
            await self.documents.create_index(list(fields), **options)
        for ledger in self.ledgers.values():
            await ledger.initialize_ledger()
        await init_beanie(database=self.db, document_models=[self.document_model], skip_indexes=True)

    async def initialize_ledger(self):
        await self.db.committed_batches.create_index([('committed_at', 1)])
        await self.db.outbox.create_index([('sent', 1)])
        await self.db.outbox.create_index([('sent_at', 1)], expireAfterSeconds=OUTBOX_SENT_TTL_SECONDS)
        # Pre-create collections before the first transaction.
        for name in ('committed_batches', 'outbox', 'corpus_counters'):
            if name not in await self.db.list_collection_names():
                from pymongo.errors import CollectionInvalid, OperationFailure
                try:
                    await self.db.create_collection(name)
                except CollectionInvalid:
                    pass
                except OperationFailure as exc:
                    if exc.code != 48:
                        raise
        for scope in CORPUS_SCOPES:
            await self.db.corpus_counters.update_one({'_id':scope}, {'$setOnInsert':{'stored_documents':0}}, upsert=True)

    async def browse(self, query):
        where = mongo_filter(query)
        offset = (query.page - 1) * query.page_size
        # With a shard absent the others still answer; mongos reports the gap instead of failing the list.
        rows, degraded = await read_page(self.db, self.read_preference, where, offset, query.page_size,
                                         allow_partial=True, sort=query.sort)
        items = [public(d) for d in rows]
        total = await self._degraded_total(query, offset + len(items)) if degraded else await self._total(query, where)
        return {'items': items, 'total': total, 'page': query.page, 'page_size': query.page_size, 'degraded': degraded}

    async def _counters(self):
        if len(self.ledgers) > 1:
            return (await self.statistics())['stored_by_scope']
        return await self._local_counts()

    async def _local_counts(self):
        return counters_by_scope([row async for row in self.read_counters.find({}, max_time_ms=2000)])

    async def _total(self, query, where):
        """Counting millions of load documents does not fit the read time limit: use counters or a bounded count."""
        if query.corpus_scope != LOAD_SCOPE:
            return await self.read_documents.count_documents(where, maxTimeMS=2000)
        if query.is_whole_scope:
            return (await self._counters()).get(LOAD_SCOPE, 0)
        return await self.read_documents.count_documents(where, limit=LOAD_COUNT_LIMIT, maxTimeMS=2000)

    async def _degraded_total(self, query, seen):
        """An exact count needs every shard: use the counters if they are reachable, otherwise what was returned."""
        if not query.is_whole_scope:
            return seen
        try:
            return (await self._counters()).get(query.corpus_scope, 0)
        except PyMongoError:
            return seen

    async def read(self, document_id: UUID):
        document = await self.document_model.find_one(
            {'_id': str(document_id), 'publication_status': 'published'}, max_time_ms=2000,
        )
        return document.model_dump(exclude_unset=True, by_alias=False) if document is not None else None

    async def statistics(self):
        if len(self.ledgers) == 1:
            return await self._local_statistics()

        async def sample(lane, ledger):
            try:
                async with asyncio.timeout(SAMPLE_SECONDS):
                    self.last_stats[lane] = await ledger._local_statistics()
                self.last_ok[lane] = time.monotonic()
                return dict(self.last_stats[lane], available=True)
            except TimeoutError:
                # Навантажений, але справний шард може не вкластися в 1,5 с: це «повільно», а не «недоступний».
                if lane in self.last_stats and time.monotonic() - self.last_ok.get(lane, float('-inf')) < SLOW_GRACE_SECONDS:
                    return dict(self.last_stats[lane], available=True, slow=True)
                return dict(self.last_stats.get(lane, {}), available=False, durable_documents_per_second=0)
            except PyMongoError:
                return dict(self.last_stats.get(lane, {}), available=False, durable_documents_per_second=0)

        values = await asyncio.gather(*(sample(k, v) for k, v in self.ledgers.items()))
        totals = {scope: sum(v.get('stored_by_scope', {}).get(scope, 0) for v in values) for scope in CORPUS_SCOPES}
        return {'stored_documents': sum(totals.values()), 'stored_by_scope': totals,
                'durable_documents_per_second': sum(v['durable_documents_per_second'] for v in values),
                'sampled_at': datetime.now(timezone.utc).isoformat(), 'degraded': any(not v['available'] for v in values),
                'ledgers': dict(zip(self.ledgers, values))}

    async def _local_statistics(self):
        now = datetime.now(timezone.utc)
        samples = await self.read_batches.aggregate([
            {'$match': {'committed_at': {'$gte': now - timedelta(seconds=10)}}},
            {'$group': {'_id': None, 'inserted': {'$sum': '$inserted'}}}], maxTimeMS=2000)
        rows = await samples.to_list()
        # Slots are summed per corpus scope; the total keeps its stage 9-12 meaning for kaggle-only stacks.
        counters = await self._local_counts()
        extra = {}
        if self.routing:
            extra['outbox_pending'] = await self.db.outbox.count_documents({'sent': False}, maxTimeMS=800)
        return {**extra, 'stored_documents': sum(counters.values()), 'stored_by_scope': counters,
                'durable_documents_per_second': (rows[0]['inserted'] if rows else 0) / 10,
                'sampled_at': now.isoformat()}

    async def persist_batch(self, batch):
        # A stable lane is part of the durable receipt identity. mongos remains authoritative on moves.
        ledger = self.ledgers[batch.get('lane', '')]
        async with ledger._batch_slots:
            return await ledger._persist(batch)

    async def _persist(self, batch):
        async def transaction(session):
            receipt = await self.db.committed_batches.find_one({'_id': batch['batch_id']}, session=session)
            if receipt:
                return receipt['result']
            now = datetime.now(timezone.utc)
            unique: dict[str, dict] = {}
            for source in batch['documents']:
                document = dict(source)
                document['_id'] = document.pop('id')
                document['retrieved_at'] = batch['prepared_at']
                document['stored_at'] = now
                # The same ID twice in one batch is a duplicate, exactly as if the first copy was already stored.
                require_same_snapshot(unique.setdefault(document['_id'], document), document)
            # One read and one bulk insert per batch. Two statements per document cost ~200 round trips through
            # mongos per 100 documents and limited a writer to ~1,000 documents/s.
            index_ids = {key for key, doc in unique.items() if doc['corpus_scope'] in self.index_scopes} if self.index_events else set()
            projection = {f'metadata.{field}': 1 for field in SNAPSHOT_FIELDS}
            if index_ids:
                # Replays must publish the latest persisted revision, including edits.
                projection = dict.fromkeys((*DOCUMENT_FIELDS, 'version', 'publication_status'), 1)
            stored = {}
            async for existing in self.documents.find({'_id': {'$in': list(unique)}}, projection, session=session):
                require_same_snapshot(existing, unique[existing['_id']])
                stored[existing['_id']] = existing
            new = [document for key, document in unique.items() if key not in stored]
            if new:
                await self.documents.insert_many(new, ordered=False, session=session)
            by_scope: dict[str, int] = {}
            for document in new:
                by_scope[document['corpus_scope']] = by_scope.get(document['corpus_scope'], 0) + 1
            inserted = len(new)
            result = {'job_id': batch['job_id'], 'batch_id': batch['batch_id'], 'checkpoint': batch['checkpoint'],
                      'inserted': inserted, 'duplicates': len(batch['documents']) - inserted, 'rejected': 0}
            for scope, count in sorted(by_scope.items()):
                await self.db.corpus_counters.update_one({'_id': counter_id(scope, batch['batch_id'])},
                    {'$inc': {'stored_documents': count}}, upsert=True, session=session)
            await self.db.committed_batches.insert_one({'_id': batch['batch_id'], 'committed_at': now,
                'inserted': inserted, 'result': result}, session=session)
            await self.db.outbox.insert_one({'_id': batch['batch_id'], 'payload': result, 'sent': False}, session=session)
            indexable = [stored.get(key, doc) for key, doc in unique.items() if key in index_ids]
            if indexable:
                # All batch documents (new and duplicate): indexing is idempotent by id + external version,
                # so a replay of an already stored snapshot also repairs a lagging or rebuilt index.
                await self.db.outbox.insert_one({'_id': 'index:' + batch['batch_id'], 'queue': SEARCH_INDEX_QUEUE,
                                                 'payload': index_event(batch['batch_id'], indexable, now=now),
                                                 'sent': False}, session=session)
            return result
        return await self._write_transaction(transaction)

    async def edit(self, document_id: UUID, version: int, title: str, text: str) -> dict:
        """Optimistic edit through Beanie: the `version` field is the revision checked in the update filter."""
        key = str(document_id)
        model = self.document_model
        ledger = self.ledgers[(await self.routing.current()).owner(key)] if self.routing else self

        async def transaction(session):
            now = datetime.now(timezone.utc)
            updated = await model.find_one({
                '_id': key, 'version': version, 'corpus_scope': 'synthetic-cs',
                'is_synthetic': True, 'publication_status': 'published',
            }, session=session).update(
                {'$set': {'title': title, 'text': text, 'edited_at': now}, '$inc': {'version': 1}},
                session=session, response_type=UpdateResponse.NEW_DOCUMENT)
            if updated is None:
                current = await model.find_one({'_id': key, 'publication_status': 'published'}, session=session)
                if current is None:
                    raise LookupError('Document not found')
                if current.corpus_scope != 'synthetic-cs' or getattr(current, 'is_synthetic', None) is not True:
                    raise DocumentNotEditable('Only published synthetic-cs documents can be edited')
                raise EditConflict('Document version changed. Reopen the document before saving.')

            document = updated.model_dump(exclude_unset=True, by_alias=False)
            index_queued = self.index_events and updated.corpus_scope in self.index_scopes
            if index_queued:
                event_id = f"index:edit:{key}:{updated.version}"
                payload = index_event(key, [document], origin='edit', event_id=event_id, now=now)
                await ledger.db.outbox.insert_one({'_id': event_id, 'queue': SEARCH_INDEX_QUEUE,
                                                 'payload': payload, 'sent': False}, session=session)
            return {'document': document, 'index_queued': index_queued}

        return await self._write_transaction(transaction)

    async def _write_transaction(self, transaction):
        from pymongo.write_concern import WriteConcern
        from pymongo.read_concern import ReadConcern

        # A killed writer can leave a conflicting transaction until MongoDB expires it.
        # PyMongo may immediately re-enter the callback. Pace only those retries,
        # leaving commit-result retries and transaction labels to the driver.
        delay = 0.0

        async def attempt(session):
            nonlocal delay
            if delay:
                await asyncio.sleep(jitter(delay))
            delay = min(1.0, delay * 2) if delay else 0.05
            return await transaction(session)

        try:
            async with asyncio.timeout(self.commit_timeout):
                async with self.db.client.start_session() as session:
                    return await session.with_transaction(attempt, read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority'))
        except TimeoutError as exc:
            # The commit may still have succeeded: the retry then finds the receipt and repeats its result.
            raise StoreUnavailable(f'No commit within {self.commit_timeout} s') from exc
        except PyMongoError as exc:
            if is_unavailable(exc):
                raise StoreUnavailable(f'{type(exc).__name__}: {str(exc)[:200]}') from exc
            raise

    async def unsent(self, limit):
        return [row async for row in self.db.outbox.find({'sent': False}).limit(limit)]

    async def mark_sent(self, rows):
        """Confirmed by the broker: completions are marked, index events (they carry document text) are removed."""
        finished = [row['_id'] for row in rows if row.get('queue') == SEARCH_INDEX_QUEUE]
        marked = [row['_id'] for row in rows if row.get('queue') != SEARCH_INDEX_QUEUE]
        if finished:
            await self.db.outbox.delete_many({'_id': {'$in': finished}})
        if marked:
            await self.db.outbox.update_many({'_id': {'$in': marked}},
                                             {'$set': {'sent': True, 'sent_at': datetime.now(timezone.utc)}})
