# Stages 9–12 query catalogue

## Content MongoDB queries

Content reads its own collections and uses MongoDB sessions for batch writes. Public queries have explicit time limits. `_id` is a stable UUID string. The sharded stand configures the shard key through `deploy/mongo-sharded-init.sh`. The operator command `content_service.manage reset` recreates the sharded collection after dropping it.

### Public reads and filters

`GET /documents?q=Alpha&document_type=map&page=1&page_size=20` returns `{items, total, page, page_size, degraded}`. `degraded: true` means at least one shard did not answer and the list is partial. `GET /documents/{id}` loads a published document through Beanie or returns 404. Literal search is escaped before `$regex` with option `i`. Dates include the full end date. Exact team matching covers both team fields. Each list query has one `corpus_scope`, defaulting to `kaggle-cs`. The `synthetic-cs` prepared corpus and the generated `load-cs` corpus are separate scopes. `GET /corpus/statistics` returns total and per-scope committed counts.

### Distributed map-reduce (`GET /distributed/map-reduce`)

Read-only aggregation runs on published documents with `metadata.template_version = "2"` in `kaggle-cs`, `synthetic-cs` or both (`corpus_scope=all` by default). Parameters include `metric`, `document_type`, `engine=aggregate|mapreduce|both`, `limit` (1–100 for `top_players` and `top_teams`) and `explain` (default `true`). The ordinary plans use the indexes on `(corpus_scope, metadata.document_type, _id)` or `(corpus_scope, publication_status, _id)` to apply the scope and type filters.

| `metric` | Documents | Group key | Raw sums |
|---|---|---|---|
| `map_pool` | `map` only (fixed) | `metadata.map_name` (null kept) | maps, scored, rounds, margin, team1/team2 wins, draws |
| `document_types` | optional type filter | `(corpus_scope, document_type)` | documents, with_players, player_rows, wins |
| `series_scores` | `series` only (fixed) | `(best_of, "max:min")` | documents, wins |
| `top_players` | `document_type` **required** | `metadata.players.player_id` after `$unwind` | name (`$max`), documents, kills, deaths, assists, ADR/KAST sum and count |
| `top_teams` | `series` only (fixed) | `(corpus_scope, team_id, unidentified_name)` | team name, series, wins, losses, draws |

- Series totals already include their maps, so player and score metrics never mix the two types; `document_types` only counts them in separate rows. Invalid combinations return 422.
- `aggregate`: mongos splits the pipeline into `shardsPart` (`$match` + partial `$group`, i.e. map + combine) and `mergerPart` (`$mergeCursors` + merging `$group` + `$sort`; for `top_players` the `$limit` is folded into the sort).
- `mapreduce`: the `mapReduce` command with JavaScript map/reduce and `out: {inline: 1}`. MongoDB 7 runs it as `$_internalJsEmit` / `$_internalJsReduce` with the same split. It cannot sort or limit its output, so Content sorts and cuts it with the same order as the pipeline's `$sort`.
- Missing values are treated identically by both engines: missing score → not counted in `scored`/`rounds`; missing `map_name`/`best_of` → `null` key; non-numeric player stat → 0 and not counted in ADR/KAST averages.
- Derived indicators (averages, shares, K/D) are computed once in the application layer from the raw sums.
- Response: `rows`, `matched_documents` (`countDocuments` with the same filter), `coverage` (Σ group counter = matched), `comparison` (`aggregate` vs `mapreduce`, field by field; floats with `rel_tol 1e-9`), `executions[]` (`elapsed_ms`, `groups_returned`, `plan` = per-shard summary of `explain` with `executionStats`), `topology` (`$collStats {count: {}}` per shard).
- Limits: `maxTimeMS = 60000`; nginx allows 90 s on `/api/v1/distributed/`. `explain=true` executes the query a second time.

### content_service/infrastructure/database/corpus_repository.py — mongo_filter

```python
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
    if query.team:
        conditions.append({"$or": [{"metadata.team1": query.team}, {"metadata.team2": query.team}]})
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
```

### content_service/infrastructure/database/corpus_repository.py — initialize

```python
async def initialize(self, *, lean_indexes: bool | None = None):
        if lean_indexes is None:  # services keep whichever profile the store was created with
            lean_indexes = any(name.endswith(LEAN_SUFFIX) for name in await self.documents.index_information())
        for fields in BASE_INDEXES:
            await self.documents.create_index(list(fields))
        for fields in DOMAIN_INDEXES:
            options = {'name': '_'.join(f'{field}_{order}' for field, order in fields) + LEAN_SUFFIX,
                       'partialFilterExpression': {'corpus_scope': {'$in': list(INDEXED_SCOPES)}}} if lean_indexes else {}
            await self.documents.create_index(list(fields), **options)
        await self.db.committed_batches.create_index([('committed_at', 1)])
        await self.db.outbox.create_index([('sent', 1)])
        await self.db.outbox.create_index([('sent_at', 1)], expireAfterSeconds=OUTBOX_SENT_TTL_SECONDS)
        # Pre-create collections before the first transaction.
        for name in ('source_documents', 'committed_batches', 'outbox', 'corpus_counters'):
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
        await init_beanie(database=self.db, document_models=[self.document_model], skip_indexes=True)
```

### content_service/infrastructure/database/corpus_repository.py — browse

```python
async def browse(self, query):
        where = mongo_filter(query)
        offset = (query.page - 1) * query.page_size
        # With a shard absent the others still answer; mongos reports the gap instead of failing the list.
        reply = await self.db.command({'find': 'source_documents', 'filter': where, 'projection': {'text': 0},
            'sort': {'_id': 1}, 'skip': offset, 'limit': query.page_size, 'singleBatch': True,
            'allowPartialResults': True, 'maxTimeMS': 2000}, read_preference=self.read_preference)
        items = [public(d) for d in reply['cursor']['firstBatch']]
        degraded = bool(reply['cursor'].get('partialResultsReturned'))
        total = await self._degraded_total(query, offset + len(items)) if degraded else await self._total(query, where)
        return {'items': items, 'total': total, 'page': query.page, 'page_size': query.page_size, 'degraded': degraded}
```

### content_service/infrastructure/database/corpus_repository.py — _counters

```python
async def _counters(self):
        return counters_by_scope([row async for row in self.read_counters.find({}, max_time_ms=2000)])
```

### content_service/infrastructure/database/corpus_repository.py — _total

```python
async def _total(self, query, where):
        """Counting millions of load documents does not fit the read time limit: use counters or a bounded count."""
        if query.corpus_scope != LOAD_SCOPE:
            return await self.read_documents.count_documents(where, maxTimeMS=2000)
        if query.is_whole_scope:
            return (await self._counters()).get(LOAD_SCOPE, 0)
        return await self.read_documents.count_documents(where, limit=LOAD_COUNT_LIMIT, maxTimeMS=2000)
```

### content_service/infrastructure/database/corpus_repository.py — read

```python
async def read(self, document_id: UUID):
        document = await self.document_model.find_one(
            {'_id': str(document_id), 'publication_status': 'published'}, max_time_ms=2000,
        )
        return document.model_dump(exclude_unset=True, by_alias=False) if document is not None else None
```

### content_service/infrastructure/database/corpus_repository.py — statistics

```python
async def statistics(self):
        now = datetime.now(timezone.utc)
        samples = await self.read_batches.aggregate([
            {'$match': {'committed_at': {'$gte': now - timedelta(seconds=10)}}},
            {'$group': {'_id': None, 'inserted': {'$sum': '$inserted'}}}], maxTimeMS=2000)
        rows = await samples.to_list()
        # Slots are summed per corpus scope; the total keeps its stage 9-12 meaning for kaggle-only stacks.
        counters = await self._counters()
        return {'stored_documents': sum(counters.values()), 'stored_by_scope': counters,
                'durable_documents_per_second': (rows[0]['inserted'] if rows else 0) / 10,
                'sampled_at': now.isoformat()}
```

### content_service/infrastructure/database/corpus_repository.py — persist_batch

```python
async def persist_batch(self, batch):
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
```

### content_service/infrastructure/database/corpus_repository.py — edit

```python
async def edit(self, document_id: UUID, version: int, title: str, text: str) -> dict:
        """Optimistic edit through Beanie: the `version` field is the revision checked in the update filter."""
        key = str(document_id)
        model = self.document_model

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
                await self.db.outbox.insert_one({'_id': event_id, 'queue': SEARCH_INDEX_QUEUE,
                                                 'payload': payload, 'sent': False}, session=session)
            return {'document': document, 'index_queued': index_queued}

        return await self._write_transaction(transaction)
```

### content_service/infrastructure/database/corpus_repository.py — unsent

```python
async def unsent(self, limit):
        return [row async for row in self.db.outbox.find({'sent': False}).limit(limit)]
```

### content_service/infrastructure/database/corpus_repository.py — mark_sent

```python
async def mark_sent(self, rows):
        """Confirmed by the broker: completions are marked, index events (they carry document text) are removed."""
        finished = [row['_id'] for row in rows if row.get('queue') == SEARCH_INDEX_QUEUE]
        marked = [row['_id'] for row in rows if row.get('queue') != SEARCH_INDEX_QUEUE]
        if finished:
            await self.db.outbox.delete_many({'_id': {'$in': finished}})
        if marked:
            await self.db.outbox.update_many({'_id': {'$in': marked}},
                                             {'$set': {'sent': True, 'sent_at': datetime.now(timezone.utc)}})
```

### content_service/infrastructure/database/cluster_status.py — replica_set_view

```python
def replica_set_view(status: dict) -> dict:
    members = status.get('members', [])
    primary = next((m for m in members if m.get('stateStr') == 'PRIMARY' and m.get('health', 1) == 1), None)
    reference = primary.get('optimeDate') if primary else None
    views = []
    for member in sorted(members, key=lambda m: m.get('_id', 0)):
        healthy = member.get('health', 1) == 1
        state = member.get('stateStr', 'UNKNOWN')
        role = 'DOWN' if not healthy or state in ('(not reachable/healthy)', 'DOWN') else state
        optime = member.get('optimeDate')
        lag = None
        if healthy and role == 'SECONDARY' and isinstance(reference, datetime) and isinstance(optime, datetime):
            lag = max(0.0, (reference - optime).total_seconds())
        elif role == 'PRIMARY':
            lag = 0.0
        views.append({'address': member.get('name'), 'role': role, 'state': state, 'healthy': role != 'DOWN',
                      'reachable': role != 'DOWN', 'primary': role == 'PRIMARY', 'lag_seconds': lag,
                      'ping_ms': member.get('pingMs'), 'self': bool(member.get('self'))})
    available = primary is not None
    healthy = available and all(view['healthy'] and view['role'] in ROLES for view in views)
    return {'replica_set': status.get('set'), 'members': views, 'available': available,
            'status': 'ok' if healthy else 'degraded'}
```

### content_service/infrastructure/database/cluster_status.py — read

```python
async def read(self, address: str) -> dict | None:
        try:
            reply = await asyncio.wait_for(self._client(address).admin.command(
                {'serverStatus': 1, **SERVER_STATUS_EXCLUDE}), self.timeout)
        except (PyMongoError, TimeoutError, OSError):
            return None
        return opcounters(reply)
```

### content_service/infrastructure/database/cluster_status.py — status

```python
async def status(self) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        hello = await self._command('hello')
        if hello.get('msg') == 'isdbgrid':
            view = await self._sharded()
            await self._with_counters([member for group in (*view['shards'], *view['config_servers'])
                                       for member in group['members']])
            return {**view, 'sampled_at': now}
        if hello.get('setName'):
            view = replica_set_view(await self._command('replSetGetStatus'))
            await self._with_counters(view['members'])
            return {'topology': 'replica_set', 'shards': [], **view, 'sampled_at': now}
        available = bool(hello.get('isWritablePrimary'))
        return {'topology': 'single', 'shards': [], 'members': [], 'available': available,
                'status': 'ok' if available else 'degraded', 'sampled_at': now}
```

### content_service/infrastructure/database/cluster_status.py — _sharded

```python
async def _sharded(self) -> dict:
        shards = (await self._command('listShards'))['shards']
        pools = (await self._command('connPoolStats')).get('replicaSets', {})
        views = [shard_view(shard, pools) for shard in sorted(shards, key=lambda shard: shard['_id'])]
        primary = await self.client.config.databases.find_one({'_id': self.database}, {'primary': 1})
        available = all(view['available'] for view in views)
        counts = {}
        if available:  # $collStats needs every shard; during an outage only availability is reported
            try:
                cursor = await self.client[self.database].source_documents.aggregate(
                    [{'$collStats': {'storageStats': {}}}], maxTimeMS=COUNT_TIMEOUT_MS)
                # Owned documents only: orphans left by a chunk migration are not counted (see owned_documents).
                counts = {row['shard']: owned_documents(row) async for row in cursor}
            except PyMongoError:
                pass
        for view in views:
            # Collection metadata: after an unclean stop (SIGKILL) WiredTiger reports too few documents until
            # `validate` runs, although nothing is lost. Never use it as proof; `content_service.manage verify` is.
            view['documents_estimate'] = counts.get(view['id'])
            # Receipts, counters and the outbox are unsharded: without this shard nothing can commit.
            view['database_primary'] = bool(primary) and primary['primary'] == view['id']
        shard_ids = {view['id'] for view in views}
        # The router also monitors the config server replica set; it is the only other set in its pool.
        config = [{'id': name, 'hosts': [host['addr'] for host in pool.get('hosts', [])], **monitored_view(name, pools)}
                  for name, pool in sorted(pools.items()) if name not in shard_ids]
        healthy = all(view['status'] == 'ok' for view in (*views, *config))
        return {'topology': 'sharded', 'shards': views, 'config_servers': config, 'available': available,
                'status': 'ok' if healthy else 'degraded'}
```

### content_service/infrastructure/database/corpus_maintenance.py — verify

```python
async def verify(self, job: LoadJob, confirmed: int, produced: int) -> dict:
        """Look up every expected ID. Documents below `confirmed` must exist; up to `produced` they may be in flight."""
        if not 0 <= confirmed <= produced:
            raise ValueError('Expected 0 <= confirmed <= produced')
        limit, found, in_flight, missing = asyncio.Semaphore(PARALLEL), 0, 0, []

        async def check(start: int, end: int):
            nonlocal found, in_flight
            async with limit:
                identifiers = job.identifiers(start, end)
                present = {row['_id'] async for row in self.documents.find({'_id': {'$in': identifiers}}, {'_id': 1})}
            for offset, identifier in enumerate(identifiers, start):
                if identifier in present:
                    found, in_flight = found + (offset < confirmed), in_flight + (offset >= confirmed)
                elif offset < confirmed:
                    missing.append((offset, identifier))
        # One group of chunks at a time: millions of IDs are never in memory together.
        for group in range(0, produced, CHUNK * PARALLEL):
            await asyncio.gather(*(check(start, min(start + CHUNK, produced))
                                   for start in range(group, min(group + CHUNK * PARALLEL, produced), CHUNK)))
        missing.sort()
        unexpected = None
        if job.bounds:
            first, last = job.bounds
            unexpected = await self.documents.count_documents({'_id': {'$gte': first, '$lte': last}}) - found - in_flight
        return {'job_id': str(job.job_id), 'confirmed': confirmed, 'found': found, 'missing': len(missing),
                'missing_sample': [{'index': index, 'id': identifier} for index, identifier in missing[:SAMPLE]],
                'in_flight_found': in_flight, 'unexpected': unexpected, 'ok': not missing and not unexpected}
```

### content_service/infrastructure/database/corpus_maintenance.py — stats

```python
async def stats(self, *, exact: bool = True) -> dict:
        counters = counters_by_scope([row async for row in self.db.corpus_counters.find({})])
        shards = []
        async for row in await self.documents.aggregate([{'$collStats': {'storageStats': {}}}]):
            storage = row['storageStats']
            # `count` and `size` are metadata and stay too low after an unclean stop of a shard, until `validate`.
            shards.append({'shard': row.get('shard', 'single'), 'documents_estimate': storage['count'], 'data_bytes': storage['size'],
                           'storage_bytes': storage['storageSize'], 'index_bytes': storage['totalIndexSize'],
                           'reusable_bytes': storage.get('freeStorageSize', 0)})
        shards.sort(key=lambda row: row['shard'])
        return {'counters': counters, 'documents_exact': await self.documents.count_documents({}) if exact else None,
                'documents_estimate': sum(row['documents_estimate'] for row in shards), 'shards': shards,
                'receipts': await self.db.committed_batches.estimated_document_count(),
                'outbox': await self.db.outbox.estimated_document_count()}
```

### content_service/infrastructure/database/corpus_maintenance.py — _delete

```python
async def _delete(self, identifiers: list[str]) -> int:
        """Documents and their counter change in one transaction, so the dashboard total stays exact."""
        slot = counter_id(LOAD_SCOPE, str(uuid4()))

        async def transaction(session):
            result = await self.documents.delete_many({'_id': {'$in': identifiers}, 'corpus_scope': LOAD_SCOPE}, session=session)
            if result.deleted_count:
                await self.db.corpus_counters.update_one({'_id': slot}, {'$inc': {'stored_documents': -result.deleted_count}},
                                                         upsert=True, session=session)
            return result.deleted_count
        async with self.client.start_session() as session:
            return await session.with_transaction(transaction, read_concern=ReadConcern('snapshot'),
                                                  write_concern=WriteConcern('majority'))
```

### content_service/infrastructure/database/corpus_maintenance.py — _pages

```python
async def _pages(self, total: int):
        """Load document IDs in ID order (for ordered IDs: the oldest first)."""
        last, remaining = '', total
        while remaining > 0:
            rows = self.documents.find({'corpus_scope': LOAD_SCOPE, 'publication_status': 'published', '_id': {'$gt': last}},
                                       {'_id': 1}).sort('_id', 1).limit(min(CHUNK * PARALLEL, remaining))
            page = [row['_id'] async for row in rows]
            if not page:
                return
            last, remaining = page[-1], remaining - len(page)
            yield page
```

### content_service/infrastructure/database/corpus_maintenance.py — reset

```python
async def reset(self, *, lean_indexes: bool = False) -> dict:
        """Drop all corpus collections (disk space returns at once) and recreate them, sharded behind mongos."""
        before = await self.stats()
        for name in COLLECTIONS:
            await self.db.drop_collection(name)
        shards = 0
        if (await self.client.admin.command('hello')).get('msg') == 'isdbgrid':
            shards = len((await self.client.admin.command('listShards'))['shards'])
            await self.client.admin.command('enableSharding', self.name)
            await self.documents.create_index([('_id', 'hashed')])
            await self.client.admin.command({'shardCollection': f'{self.name}.source_documents', 'key': {'_id': 'hashed'},
                                             'numInitialChunks': CHUNKS_PER_SHARD * shards})
        await MongoCorpusRepository(self.db).initialize(lean_indexes=lean_indexes)
        return {'dropped_documents': before['documents_exact'], 'shards': shards, 'after': await self.stats()}
```

### content_service/infrastructure/database/schema_migrations.py — status

```python
async def status(self) -> dict:
        rows = await (await self.documents.aggregate([
            {'$match': {'corpus_scope': {'$in': list(SNAPSHOTS)}}},
            {'$group': {'_id': {'scope': '$corpus_scope', 'template_version': '$metadata.template_version'},
                        'documents': {'$sum': 1}}},
            {'$sort': {'_id.scope': 1, '_id.template_version': 1}}])).to_list()
        applied = await self.migrations.find({}, sort=[('started_at', 1)]).to_list()
        return {'templates': [{**row['_id'], 'documents': row['documents']} for row in rows],
                'migrations': [{**{k: v for k, v in row.items() if k != '_id'}, 'id': row['_id']} for row in applied]}
```

### content_service/infrastructure/database/schema_migrations.py — apply

```python
async def apply(self, target: PreparedTarget, *, dry_run: bool = False) -> dict:
        record = await self.migrations.find_one({'_id': target.migration_id})
        if record and record.get('status') == 'applied':
            return {'id': target.migration_id, 'status': 'already-applied', 'modified': 0, 'pending': 0}
        now = datetime.now(timezone.utc)
        if not dry_run:
            await self.migrations.update_one({'_id': target.migration_id}, {
                '$set': {'status': 'running', 'snapshot_id': target.snapshot_id,
                         'template_version': target.template_version, 'snapshot_sha256': target.snapshot_sha256,
                         'jsonl_sha256': target.jsonl_sha256},
                '$setOnInsert': {'started_at': now}}, upsert=True)
        scanned = pending = modified = 0
        for chunk in target.chunks():
            prepared = {row['id']: row for row in chunk}
            projection = {**{f'metadata.{field}': 1 for field in SNAPSHOT_FIELDS}, 'edited_at': 1}
            updates = []
            async for stored in self.documents.find({'_id': {'$in': list(prepared)}}, projection):
                update = migration_update(stored, prepared[stored['_id']], now)
                if update is not None:
                    updates.append(update)
            scanned += len(chunk)
            pending += len(updates)
            if updates and not dry_run:
                modified += (await self.documents.bulk_write(updates, ordered=False)).modified_count
        if scanned != target.documents:
            raise ValueError('Prepared corpus count mismatch')
        result = {'id': target.migration_id, 'status': 'planned' if dry_run else 'applied',
                  'scanned': scanned, 'pending': pending, 'modified': modified}
        if not dry_run:
            await self.migrations.update_one({'_id': target.migration_id}, {'$set': {
                'status': 'applied', 'applied_at': datetime.now(timezone.utc),
                'scanned': scanned, 'modified': modified}})
        return result
```

### content_service/worker.py — dispatch_once

```python
async def dispatch_once(repository, publish, limit=DISPATCH_BATCH) -> int:
    """Publish unsent rows concurrently; rows without a broker confirm stay unsent for the next cycle."""
    rows = await repository.unsent(limit)
    outcomes = await asyncio.gather(*(publish(row.get('queue', 'corpus.completed'), row['payload']) for row in rows),
                                    return_exceptions=True)
    confirmed = [row for row, outcome in zip(rows, outcomes) if not isinstance(outcome, BaseException)]
    if confirmed:
        await repository.mark_sent(confirmed)
    failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    if failures:
        raise failures[0]
    return len(confirmed)
```

### content_service/infrastructure/database/distributed_aggregation.py — build_match

```python
def build_match(query: DistributedAggregationQuery) -> dict:
    # `$in` over both scopes keeps the {corpus_scope, metadata.document_type, _id} index usable for "all".
    match = {"corpus_scope": {"$in": SCOPES} if query.corpus_scope == "all" else query.corpus_scope,
             "publication_status": "published", "metadata.template_version": "2"}
    if query.resolved_document_type:
        match["metadata.document_type"] = query.resolved_document_type
    return match
```

### content_service/infrastructure/database/distributed_aggregation.py — build_pipeline

```python
def build_pipeline(query: DistributedAggregationQuery) -> list[dict]:
    metric = query.metric
    pipeline: list[dict] = [{"$match": build_match(query)}]
    if metric == "map_pool":
        pipeline.append({"$group": {
            "_id": {"$ifNull": ["$metadata.map_name", None]}, "maps": {"$sum": 1},
            "scored": {"$sum": _if(SCORED, 1)}, "rounds": {"$sum": _if(SCORED, {"$add": [S1, S2]})},
            "margin": {"$sum": _if(SCORED, {"$abs": {"$subtract": [S1, S2]}})}, **WINS}})
    elif metric == "document_types":
        pipeline.append({"$group": {
            "_id": {"corpus_scope": "$corpus_scope", "document_type": {"$ifNull": ["$metadata.document_type", None]}},
            "documents": {"$sum": 1}, "with_players": {"$sum": _if({"$gt": [{"$size": PLAYERS}, 0]}, 1)},
            "player_rows": {"$sum": {"$size": PLAYERS}}, **WINS}})
    elif metric == "series_scores":
        score = {"$concat": [{"$toString": {"$toLong": {"$floor": {"$max": [S1, S2]}}}}, ":",
                             {"$toString": {"$toLong": {"$floor": {"$min": [S1, S2]}}}}]}
        pipeline.append({"$group": {
            "_id": {"best_of": {"$ifNull": ["$metadata.best_of", None]}, "score": _if(SCORED, score, None)},
            "documents": {"$sum": 1}, **WINS}})
    elif metric == "top_players":
        pipeline += [{"$unwind": "$metadata.players"},
                     {"$match": {"metadata.players.player_id": {"$ne": None}}},
                     {"$group": {"_id": "$metadata.players.player_id", "name": {"$max": "$metadata.players.name"},
                                 "documents": {"$sum": 1}, "kills": _player_stat("kills"),
                                 "deaths": _player_stat("deaths"), "assists": _player_stat("assists"),
                                 "adr_sum": _player_stat("adr"), "adr_n": {"$sum": _if({"$isNumber": "$metadata.players.adr"}, 1)},
                                 "kast_sum": _player_stat("kast"), "kast_n": {"$sum": _if({"$isNumber": "$metadata.players.kast"}, 1)}}}]
    elif metric == "top_teams":
        # The source assigns a different team_id to each series appearance, even for the same team.
        pipeline += [
            {"$project": {"corpus_scope": 1, "team": [_team_side("team1", "team2"), _team_side("team2", "team1")]}},
            {"$unwind": "$team"},
            {"$match": {"team.name": {"$ne": ""}}},
            {"$group": {"_id": {"corpus_scope": "$corpus_scope", "team_key": _ascii_team_key("$team.name")},
                        "name": {"$max": "$team.name"}, "series": {"$sum": 1}, "wins": {"$sum": "$team.win"},
                        "losses": {"$sum": "$team.loss"}, "draws": {"$sum": "$team.draw"}}},
        ]
    pipeline.append(_sort_stage(metric))
    if metric in TOP_METRICS:
        pipeline.append({"$limit": query.limit})
    return pipeline
```

### content_service/infrastructure/database/distributed_aggregation.py — build_map_reduce

```python
def build_map_reduce(query: DistributedAggregationQuery) -> dict:
    return {"mapReduce": "source_documents", "map": Code(map_function(query.metric)),
            "reduce": Code(REDUCE_FUNCTION), "query": build_match(query), "out": {"inline": 1}}
```

### content_service/infrastructure/database/distributed_aggregation.py — owned_documents

```python
def owned_documents(row: dict) -> int:
    """Documents a shard owns: `$collStats` counts also orphans a chunk migration left on the donor until the range
    deleter removes them (15 min by default), so `storageStats.numOrphanDocs` is subtracted."""
    storage = row.get("storageStats")
    if storage is None:
        return _number(row.get("count", 0))
    return _number(storage.get("count", 0)) - _number(storage.get("numOrphanDocs") or 0)
```

### content_service/infrastructure/database/distributed_aggregation.py — count

```python
async def count(self, query: DistributedAggregationQuery) -> int:
        return await self.documents.count_documents(build_match(query), maxTimeMS=MAX_TIME_MS)
```

### content_service/infrastructure/database/distributed_aggregation.py — execute

```python
async def execute(self, query: DistributedAggregationQuery, engine: str) -> dict:
        if engine == "aggregate":
            pipeline = build_pipeline(query)
            command = {"aggregate": "source_documents", "pipeline": pipeline, "cursor": {}, "allowDiskUse": True}
            started = time.perf_counter()
            cursor = await self.documents.aggregate(pipeline, maxTimeMS=MAX_TIME_MS, allowDiskUse=True)
            raw = await cursor.to_list()
            elapsed = time.perf_counter() - started
            rows = [normalize(query.metric, doc["_id"], {k: v for k, v in doc.items() if k != "_id"}) for doc in raw]
        elif engine == "mapreduce":
            command = build_map_reduce(query)
            started = time.perf_counter()
            result = await self.db.command({**command, "maxTimeMS": MAX_TIME_MS}, read_preference=self.read_preference)
            elapsed = time.perf_counter() - started
            raw = result["results"]
            rows = [normalize(query.metric, doc["_id"], doc["value"]) for doc in raw]
        else:
            raise ValueError("Unknown engine")
        rows = sort_rows(query.metric, rows)
        if query.metric in TOP_METRICS:
            rows = rows[:query.limit]
        plan = None
        if query.explain:
            explain = await self.db.command({"explain": command, "verbosity": "executionStats", "maxTimeMS": MAX_TIME_MS},
                                            read_preference=self.read_preference)
            plan = summarize_explain(explain)
        return {"engine": engine, "rows": rows, "elapsed_ms": round(elapsed * 1000, 1),
                "groups_returned": len(raw), "plan": plan}
```

### content_service/infrastructure/database/distributed_aggregation.py — topology

```python
async def topology(self) -> dict:
        cursor = await self.documents.aggregate([{"$collStats": {"storageStats": {}}}], maxTimeMS=MAX_TIME_MS)
        stats = await cursor.to_list()
        return {"sharded": any("shard" in row for row in stats),
                "shards": sorted(({"shard": row.get("shard", "local"), "documents": owned_documents(row)}
                                  for row in stats), key=lambda row: row["shard"])}
```

### content_service/infrastructure/database/tournament_statistics.py — _rows

```python
async def _rows(self, query: dict) -> list[dict]:
        cursor = self.documents.find({**MATCH, **query}, PROJECTION).limit(ROW_LIMIT).max_time_ms(MAX_QUERY_MS)
        return [flatten(record) async for record in cursor]
```

### content_service/infrastructure/database/tournament_statistics.py — list_tournaments

```python
async def list_tournaments(self, name: str) -> dict:
        match = {**MATCH, 'metadata.tournament': _contains(name) if name else {'$type': 'string', '$ne': ''}}
        series = {'$eq': ['$metadata.document_type', 'series']}
        result = await self._aggregate([
            {'$match': match},
            {'$group': {'_id': '$metadata.tournament',
                        'series': {'$sum': {'$cond': [series, 1, 0]}},
                        'maps': {'$sum': {'$cond': [series, 0, 1]}},
                        'first_played': {'$min': '$metadata.played_at'}, 'last_played': {'$max': '$metadata.played_at'},
                        'team1': {'$addToSet': '$metadata.team1'}, 'team2': {'$addToSet': '$metadata.team2'}}},
            {'$project': {'_id': 0, 'name': '$_id', 'series': 1, 'maps': 1, 'first_played': 1, 'last_played': 1,
                          'teams': {'$size': {'$setUnion': ['$team1', '$team2']}}}},
            _page([{'$sort': {'last_played': -1, 'name': 1}}])])
        return _unpage(result[0])
```

### content_service/infrastructure/database/tournament_statistics.py — list_teams

```python
async def list_teams(self, name: str) -> dict:
        side = lambda field: {'$cond': [{'$eq': [{'$type': field}, 'string']}, {'$trim': {'input': field}}, '']}
        pipeline = [{'$match': {**MATCH, 'metadata.document_type': 'series'}},
                    {'$project': {'played_at': '$metadata.played_at',
                                  'team': [side('$metadata.team1'), side('$metadata.team2')]}},
                    {'$unwind': '$team'}, {'$match': {'team': _contains(name) if name else {'$ne': ''}}},
                    {'$group': {'_id': '$team', 'series': {'$sum': 1}, 'last_played': {'$max': '$played_at'}}},
                    {'$project': {'_id': 0, 'name': '$_id', 'series': 1, 'last_played': 1}},
                    _page([{'$sort': {'series': -1, 'name': 1}}])]
        return _unpage((await self._aggregate(pipeline))[0])
```

### content_service/infrastructure/database/tournament_statistics.py — team_documents

```python
async def team_documents(self, name: str) -> list[dict]:
        rows = await self._rows({'$or': [{'metadata.team1': name}, {'metadata.team2': name}]})
        if rows:
            return rows
        # Case-insensitive fallback for typed names ("natus vincere"): anchored, so still one team.
        exact = {'$regex': f'^\\s*{re.escape(name)}\\s*$', '$options': 'i'}
        return await self._rows({'$or': [{'metadata.team1': exact}, {'metadata.team2': exact}]})
```

### content_service/infrastructure/database/tournament_statistics.py — team_map_results

```python
async def team_map_results(self) -> list[dict]:
        def side(own: str, team: str) -> dict:
            return {'team': {'$trim': {'input': {'$ifNull': [f'$metadata.{team}', '']}}},
                    'win': {'$cond': [{'$eq': ['$metadata.winner', own]}, 1, 0]}}
        return await self._aggregate([
            {'$match': {**MATCH, 'metadata.document_type': 'map', 'metadata.map_name': {'$type': 'string'}}},
            {'$project': {'map_name': '$metadata.map_name', 'side': [side('team1', 'team1'), side('team2', 'team2')]}},
            {'$unwind': '$side'}, {'$match': {'side.team': {'$ne': ''}}},
            {'$group': {'_id': {'team': '$side.team', 'map_name': '$map_name'}, 'played': {'$sum': 1},
                        'wins': {'$sum': '$side.win'}}},
            {'$project': {'_id': 0, 'team': '$_id.team', 'map_name': '$_id.map_name', 'played': 1, 'wins': 1}}])
```

### content_service/infrastructure/database/routing_comparison.py — point_filter

```python
def point_filter(key: dict) -> dict:
    return {'_id': key['id']}
```

### content_service/infrastructure/database/routing_comparison.py — scatter_filter

```python
def scatter_filter(key: dict) -> dict:
    return {'metadata.played_at': key['played_at'], 'source_id': key['source_id']}
```

### content_service/infrastructure/database/routing_comparison.py — sample_keys

```python
async def sample_keys(self, samples: int) -> list[dict]:
        cursor = await self.documents.aggregate([
            {'$match': {**MATCH, 'metadata.played_at': {'$type': 'string'}, 'source_id': {'$type': 'string'}}},
            {'$sample': {'size': samples}},
            {'$project': {'_id': 1, 'played_at': '$metadata.played_at', 'source_id': 1}}], maxTimeMS=MAX_TIME_MS)
        return [{'id': row['_id'], 'played_at': row['played_at'], 'source_id': row['source_id']}
                async for row in cursor]
```

### content_service/infrastructure/database/routing_comparison.py — _timed

```python
async def _timed(self, query: dict) -> dict:
        started = time.perf_counter()
        record = await self.documents.find_one(query, {'_id': 1}, max_time_ms=MAX_TIME_MS)
        return {'id': record['_id'] if record else None, 'ms': (time.perf_counter() - started) * 1000}
```

### content_service/infrastructure/database/routing_comparison.py — _explain

```python
async def _explain(self, query: dict) -> dict:
        command = {'find': 'source_documents', 'filter': query, 'projection': {'_id': 1}, 'limit': 1}
        explain = await self.db.command({'explain': command, 'verbosity': 'executionStats', 'maxTimeMS': MAX_TIME_MS},
                                        read_preference=self.read_preference)
        return summarize_find_explain(explain)
```

## Elasticsearch queries (cs-sharded only)

Search owns alias `cs-documents` -> index `cs-documents-v2` (`INDEX_DEFINITION`: 1 shard, 0 replicas, `dynamic: strict`, analyzer `cs_text` = standard + lowercase + asciifolding + `light_english` stemmer for title/text, `cs_name` without stemming for teams, players, tournaments and maps; `metadata` kept in `_source` with `enabled: false`). Writes: one `POST /_bulk` per `search.index` event, `index` actions with `_id = document_id`, `version = document version`, `version_type = external_gte` (409 = stale, skipped). Reads: `POST /cs-documents/_search` built by `build_search_body` (scoring `multi_match` + non-scoring `filter`, sorted by `_score desc` without returning scores, map filter as `post_filter`, highlight with U+E000/U+E001 markers (one 160-character fragment of title, tournament, player_names and text; `no_match_size: 240` gives the snippet, so `text` is not in `_source`), facets on the first page only, `timeout: 3s`, `track_total_hits: 1000`; `request_cache=true` when the query has filters); `GET /_cluster/health`, `GET /cs-documents/_count` and a `size: 0` terms aggregation for `/search/status`. Modes: `all` = `cross_fields` AND, `any` = `best_fields` OR, `phrase` = `phrase`, `fuzzy` = `best_fields` AND with `fuzziness: AUTO:5,9` on name fields only. Backfill source (Content, MongoDB): `find(backfill_filter(scope)).sort(_id)` in `content_service/reindex.py`.

### search_service/infrastructure/search/elasticsearch_documents.py — text_query

```python
def text_query(query: FullTextQuery) -> dict:
    text = query.text
    if not text:
        return {'match_all': {}}
    if query.mode == 'phrase':
        return {'multi_match': {'query': text, 'type': 'phrase', 'fields': list(SEARCH_FIELDS)}}
    if query.mode == 'any':
        return {'multi_match': {'query': text, 'type': 'best_fields', 'operator': 'or', 'fields': list(SEARCH_FIELDS)}}
    if query.mode == 'fuzzy':
        return {'multi_match': {'query': text, 'type': 'best_fields', 'operator': 'and', 'fuzziness': 'AUTO:5,9',
                                'prefix_length': 1, 'max_expansions': 20, 'fields': list(FUZZY_FIELDS)}}
    # all: every word must match, but words may come from different fields (team + map + player).
    return {'multi_match': {'query': text, 'type': 'cross_fields', 'operator': 'and', 'fields': list(SEARCH_FIELDS)}}
```

### search_service/infrastructure/search/elasticsearch_documents.py — scope_filters

```python
def scope_filters(query: FullTextQuery) -> list[dict]:
    filters = []
    if query.corpus_scope != 'all':
        filters.append({'term': {'corpus_scope': query.corpus_scope}})
    if not query.include_synthetic:
        filters.append({'term': {'is_synthetic': False}})
    if query.document_type:
        filters.append({'term': {'document_type': query.document_type}})
    return filters
```

### search_service/infrastructure/search/elasticsearch_documents.py — facet_aggregations

```python
def facet_aggregations(map_filter: dict | None) -> dict:
    within_map = {'filter': map_filter or {'match_all': {}}}
    return {
        'map_name': {'terms': {'field': 'map_name', 'size': 30}},
        'corpus_scope': {**within_map, 'aggs': {'values': {'terms': {'field': 'corpus_scope'}}}},
        'document_type': {**within_map, 'aggs': {'values': {'terms': {'field': 'document_type'}}}},
        'is_synthetic': {**within_map, 'aggs': {'values': {'terms': {'field': 'is_synthetic'}}}},
    }
```

### search_service/infrastructure/search/elasticsearch_documents.py — build_search_body

```python
def build_search_body(query: FullTextQuery) -> dict:
    """Query DSL: scoring query + non-scoring filters; the map filter is a post_filter so the map facet
    still lists every map for the current text query (other facets apply it explicitly)."""
    map_filter = {'term': {'map_name': query.map_name}} if query.map_name else None
    body = {
        'query': {'bool': {'must': [text_query(query)], 'filter': scope_filters(query)}},
        'from': query.offset, 'size': query.page_size, 'track_total_hits': TRACK_TOTAL_HITS, 'timeout': '3s',
        'sort': [{'_score': 'desc'}, {'played_at': {'order': 'desc', 'missing': '_last'}}, {'id': 'asc'}],
        '_source': {'excludes': SOURCE_EXCLUDES},
        'highlight': {
            'pre_tags': [HIGHLIGHT_PRE], 'post_tags': [HIGHLIGHT_POST], 'encoder': 'default',
            'number_of_fragments': 1, 'fragment_size': FRAGMENT_SIZE,
            'fields': {name: ({'no_match_size': SNIPPET_CHARACTERS} if name == 'text' else {}) for name in HIGHLIGHT_FIELDS},
        },
    }
    if query.page == 1:
        body['aggs'] = facet_aggregations(map_filter)
    if map_filter:
        body['post_filter'] = map_filter
    return body
```

### search_service/infrastructure/search/elasticsearch_documents.py — uses_request_cache

```python
def uses_request_cache(query: FullTextQuery) -> bool:
    """Shard request cache for filtered queries: the filter bitsets and the page are reused until the next
    refresh (1 s), which is when indexed edits become visible anyway."""
    return bool(scope_filters(query) or query.map_name)
```

### search_service/infrastructure/search/elasticsearch_documents.py — bulk_payload

```python
def bulk_payload(documents: list[dict], index: str = ALIAS) -> str:
    lines = []
    for document in documents:
        lines.append(json.dumps({'index': {'_index': index, '_id': document['id'], 'version': document['version'],
                                           'version_type': 'external_gte'}}))
        lines.append(json.dumps(document, ensure_ascii=False))
    return '\n'.join(lines) + '\n'
```

### search_service/infrastructure/search/elasticsearch_documents.py — summarize_bulk

```python
def summarize_bulk(response: dict) -> dict:
    """409 version conflicts are stale events (a newer version is indexed): skipped, not failures."""
    indexed = stale = 0
    failures = []
    for item in response.get('items', []):
        result = item.get('index', {})
        status = result.get('status', 500)
        if status < 300:
            indexed += 1
        elif status == 409:
            stale += 1
        else:
            failures.append({'id': result.get('_id'), 'status': status, 'error': (result.get('error') or {}).get('type')})
    if failures:
        transient = any(f['status'] in (429, 503) or f['status'] >= 500 for f in failures)
        message = f'Bulk indexing failed for {len(failures)} documents: {failures[:3]}'
        raise SearchBackendUnavailable(message) if transient else ValueError(message)
    return {'indexed': indexed, 'stale': stale}
```

### content_service/reindex.py — backfill_filter

```python
def backfill_filter(scope: str) -> dict:
    if scope not in ('all', *SCOPES):
        raise ValueError('Unknown corpus scope')
    return {'publication_status': 'published', 'corpus_scope': {'$in': list(SCOPES)} if scope == 'all' else scope}
```

## Ingestion MongoDB queries

The Ingestion database owns `replay_jobs`, `replay_batches` and `replay_control`. Job progress and batch staging share a transaction. Each staged batch carries the outbox state and a reference to the immutable source snapshot. Dispatch claims a batch before publishing and persists the broker confirmation. See [MongoDB runtime](mongo-runtime.md) for the failure and retry rules.

### ingestion_service/infrastructure/database/replay_store.py — initialize

```python
async def initialize(self, *, load_catalog=True):
        await self.jobs.create_indexes([
            IndexModel('idempotency_key', unique=True),
            IndexModel([('created_at', DESCENDING), ('_id', ASCENDING)], name='job_history'),
            IndexModel([('next_at', ASCENDING), ('_id', ASCENDING)], name='due_jobs',
                       partialFilterExpression={'status': 'running'}),
        ])
        await self.batches.create_indexes([
            IndexModel([('job_id', ASCENDING), ('start_offset', ASCENDING)], name='incomplete_checkpoint',
                       partialFilterExpression=INCOMPLETE_BATCHES),
            IndexModel(OUTBOX_ORDER, name='dispatch_due', partialFilterExpression=CLAIMABLE_OUTBOX),
            IndexModel('job_id', name='cancel_ready', partialFilterExpression={'outbox_state': 'ready'}),
            IndexModel('expires_at', expireAfterSeconds=0, name='completed_batch_retention',
                       partialFilterExpression={'status': 'completed', 'outbox_state': 'published'}),
        ])
        await self.control.update_one({'_id': 'jobs'}, {'$setOnInsert': {'revision': 0}}, upsert=True)
        await init_beanie(database=self.database, document_models=[self.job_model], skip_indexes=True)
        if not load_catalog:
            return
        for name in SNAPSHOTS:
            manifest_path = self.data_dir / f'{name}.manifest.json'
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                if manifest.get('snapshot_id', name) != name:
                    raise ValueError('Prepared manifest does not match its snapshot')
                self.catalog[name] = (manifest, PreparedSnapshot.load(self.data_dir / f'{name}.jsonl', manifest))
        self.catalog.update(load_snapshots(self.data_dir, self.limits.load_documents))
```

### ingestion_service/infrastructure/database/replay_store.py — _transaction

```python
async def _transaction(self, operation):
        async with asyncio.timeout(COMMIT_TIMEOUT_SECONDS):
            async with self.database.client.start_session() as session:
                return await session.with_transaction(operation, read_concern=ReadConcern('snapshot'),
                                                      write_concern=WriteConcern('majority'))
```

### ingestion_service/infrastructure/database/replay_store.py — _lock_job_creation

```python
async def _lock_job_creation(self, session):
        # Updating the same singleton fences history deletion against new jobs, including concurrent starts.
        await self.control.update_one({'_id': 'jobs'}, {'$inc': {'revision': 1}}, session=session)
```

### ingestion_service/infrastructure/database/replay_store.py — create_job

```python
async def create_job(self, snapshot_id, rate, key):
        if snapshot_id not in self.catalog:
            raise ValueError('Unknown prepared snapshot')
        manifest, records = self.catalog[snapshot_id]
        snapshot_hash = manifest['jsonl_sha256']
        request_hash = hashlib.sha256(f'{snapshot_id}:{snapshot_hash}:{rate}'.encode()).hexdigest()
        job_id = str(uuid4())

        async def create(session):
            await self._lock_job_creation(session)
            existing = await self.jobs.find_one({'idempotency_key': key}, session=session)
            if existing:
                if existing['request_hash'] != request_hash:
                    raise Conflict('Idempotency key already used with different parameters')
                return existing
            now = datetime.now(timezone.utc)
            job = {
                '_id': job_id, 'idempotency_key': key, 'request_hash': request_hash, 'snapshot_id': snapshot_id,
                'snapshot_hash': snapshot_hash, 'total': len(records), 'status': 'running' if records else 'completed',
                'target_rate': rate, 'validation_rejected': manifest['rejected'], 'produced': 0, 'inserted': 0,
                'duplicates': 0, 'rejected': 0, 'checkpoint': 0, 'next_at': now, 'created_at': now,
                'updated_at': now, 'error': None,
            }
            await self.jobs.insert_one(job, session=session)
            return await self.jobs.find_one({'_id': job_id}, session=session)

        return self.view(await self._transaction(create))
```

### ingestion_service/infrastructure/database/replay_store.py — get_job

```python
async def get_job(self, job_id):
        job = await self.job_model.find_one({'_id': str(UUID(str(job_id)))})
        return self.view(job.as_row() if job is not None else None)
```

### ingestion_service/infrastructure/database/replay_store.py — list_jobs

```python
async def list_jobs(self, page, page_size):
        # Served by the `job_history` index (created_at desc, _id asc).
        rows = await self.job_model.find_all(sort=[('created_at', DESCENDING), ('_id', ASCENDING)],
                                             skip=(page - 1) * page_size, limit=page_size).to_list()
        return {'items': [self.view(row.as_row()) for row in rows], 'total': await self.job_model.count()}
```

### ingestion_service/infrastructure/database/replay_store.py — change_job

```python
async def change_job(self, job_id, action, rate=None):
        job_id = str(UUID(str(job_id)))

        async def change(session):
            row = await self.jobs.find_one({'_id': job_id}, session=session)
            if not row:
                raise LookupError('Job not found')
            if row['status'] not in ACTIVE_JOBS:
                raise Conflict('Completed or failed job cannot be changed; start a new replay to retry')
            if (action == 'pause' and row['status'] != 'running') or (action == 'resume' and row['status'] != 'paused'):
                raise Conflict('Invalid state transition')
            state = row['status'] if action == 'rate' else {'pause': 'paused', 'resume': 'running'}[action]
            now = datetime.now(timezone.utc)
            return await self.jobs.find_one_and_update(
                {'_id': job_id},
                {'$set': {'status': state, 'target_rate': rate if action == 'rate' else row['target_rate'],
                          'next_at': now, 'updated_at': now}},
                return_document=ReturnDocument.AFTER, session=session)

        return self.view(await self._transaction(change))
```

### ingestion_service/infrastructure/database/replay_store.py — cancel_job

```python
async def cancel_job(self, job_id):
        """Cancel items still ready to send while already claimed batches may finish."""
        job_id = str(UUID(str(job_id)))

        async def cancel(session):
            row = await self.jobs.find_one({'_id': job_id}, session=session)
            if not row:
                raise LookupError('Job not found')
            if row['status'] not in ACTIVE_JOBS:
                raise Conflict('Only a running or paused job can be cancelled')
            updated = await self.jobs.find_one_and_update(
                {'_id': job_id}, {'$set': {'status': 'cancelled', 'updated_at': datetime.now(timezone.utc)}},
                return_document=ReturnDocument.AFTER, session=session)
            await self.batches.update_many(
                {'job_id': job_id, 'outbox_state': 'ready', 'status': 'pending'},
                {'$set': {'outbox_state': 'cancelled', 'status': 'cancelled'}, '$unset': {'lease_until': ''}},
                session=session)
            return updated

        return self.view(await self._transaction(cancel))
```

### ingestion_service/infrastructure/database/replay_store.py — purge_jobs

```python
async def purge_jobs(self):
        """Delete replay history when no active job can stage a batch."""
        async def purge(session):
            await self._lock_job_creation(session)
            active = await self.job_model.find({'status': {'$in': list(ACTIVE_JOBS)}}, session=session).count()
            if active:
                raise Conflict(f'{active} active job(s): cancel them first')
            await self.batches.delete_many({}, session=session)
            return (await self.job_model.find_all(session=session).delete(session=session)).deleted_count

        return await self._transaction(purge)
```

### ingestion_service/infrastructure/database/replay_store.py — has_due_job

```python
async def has_due_job(self):
        """Light read outside a transaction (served by the partial `due_jobs` index)."""
        return await self.jobs.find_one(self._due_job_filter(datetime.now(timezone.utc)), projection={'_id': 1},
                                        sort=[('next_at', ASCENDING), ('_id', ASCENDING)]) is not None
```

### ingestion_service/infrastructure/database/replay_store.py — produce

```python
async def produce(self):
        # An idle worker used to open a majority transaction every 10 ms only to find no job. The
        # transaction (and its snapshot read) now starts only when a due job is visible; it re-checks inside.
        if not await self.has_due_job():
            return False

        async def stage(session):
            now = datetime.now(timezone.utc)
            job = await self.jobs.find_one(self._due_job_filter(now),
                                           sort=[('next_at', ASCENDING), ('_id', ASCENDING)], session=session)
            if job is None:
                return None
            job_id = job['_id']
            if self._records(job['snapshot_id'], job['snapshot_hash']) is None:
                await self.jobs.update_one({'_id': job_id},
                                           {'$set': {'status': 'failed', 'error': 'Snapshot changed', 'updated_at': now}},
                                           session=session)
                return None
            start = job['produced']
            end = min(job['total'], start + self.limits.size_for(job['target_rate']))
            batch_id = str(uuid5(UUID(job_id), str(start)))
            # Immutable snapshot references keep the outbox small even when the volume reaches many GB.
            reference = {
                'schema_version': 2, 'batch_id': batch_id, 'job_id': job_id, 'prepared_at': job['created_at'].isoformat(),
                'snapshot_id': job['snapshot_id'], 'snapshot_hash': job['snapshot_hash'], 'start': start, 'end': end,
            }
            await self.jobs.update_one(
                {'_id': job_id}, {'$set': {'produced': end, 'updated_at': now,
                                          'next_at': next_production(job['next_at'], now, end - start, job['target_rate'])}},
                session=session)
            await self.batches.insert_one(
                {'_id': batch_id, 'job_id': job_id, 'start_offset': start, 'end_offset': end, 'created_at': now,
                 'status': 'pending', 'outbox_state': 'ready', 'lease_until': now, 'payload': reference},
                session=session)
            return job_id, batch_id, end

        staged = await self._transaction(stage)
        if staged is None:
            return False
        log.debug('Staged job=%s batch=%s end=%s', *staged)
        return True
```

### ingestion_service/infrastructure/database/replay_store.py — _fail_dispatch

```python
async def _fail_dispatch(self, row, own_claim):
        async def fail(session):
            changed = await self.batches.update_one(
                {**own_claim, 'status': 'pending'},
                {'$set': {'outbox_state': 'cancelled', 'status': 'failed'}, '$unset': {'lease_token': '', 'lease_until': ''}},
                session=session)
            if changed.modified_count:
                await self.jobs.update_one(
                    {'_id': row['job_id'], 'status': {'$in': list(ACTIVE_JOBS)}},
                    {'$set': {'status': 'failed', 'error': 'Snapshot changed', 'updated_at': datetime.now(timezone.utc)}},
                    session=session)

        await self._transaction(fail)
```

### ingestion_service/infrastructure/database/replay_store.py — dispatch

```python
async def dispatch(self, publish, limit=20):
        """Claim durably before publishing, then mark confirmed delivery; crash recovery may redeliver."""
        processed = 0
        for _ in range(limit):
            now = datetime.now(timezone.utc)
            token = uuid4().hex
            row = await self.batches.find_one_and_update(
                {**CLAIMABLE_OUTBOX, 'lease_until': {'$lte': now}},
                {'$set': {'outbox_state': 'claimed', 'lease_token': token, 'lease_until': now + CLAIM_DURATION}},
                sort=OUTBOX_ORDER, return_document=ReturnDocument.AFTER)
            if row is None:
                break
            own_claim = {'_id': row['_id'], 'outbox_state': 'claimed', 'lease_token': token}
            try:
                message = self.materialize(row['payload'])
            except SnapshotChanged:
                await self._fail_dispatch(row, own_claim)
            else:
                try:
                    await publish('corpus.store', message)
                except Exception:
                    # It is unknown whether the broker accepted the message, so cancellation still cannot drop it.
                    await self.batches.update_one(own_claim, {'$set': {'lease_until': datetime.now(timezone.utc)}})
                    raise
                await self.batches.update_one(
                    own_claim, {'$set': {'outbox_state': 'published'}, '$unset': {'lease_token': '', 'lease_until': ''}})
            processed += 1
        return processed
```

### ingestion_service/infrastructure/database/replay_store.py — complete

```python
async def complete(self, result):
        job_id, batch_id = str(UUID(result['job_id'])), str(UUID(result['batch_id']))

        async def complete_batch(session):
            job = await self.jobs.find_one({'_id': job_id}, session=session)
            batch = await self.batches.find_one({'_id': batch_id, 'job_id': job_id}, session=session)
            if job is None or batch is None:
                raise ValueError('Unknown completion batch')
            if batch['status'] != 'pending':
                return None

            now = datetime.now(timezone.utc)
            # Completion itself proves broker delivery, even if the dispatcher crashed before recording its confirm.
            sent_update = {'outbox_state': 'published'}
            clear_lease = {'$unset': {'lease_token': '', 'lease_until': ''}}
            if result.get('error'):
                await self.batches.update_one({'_id': batch_id},
                                              {'$set': {**sent_update, 'status': 'failed'}, **clear_lease}, session=session)
                if job['status'] in ACTIVE_JOBS:
                    await self.jobs.update_one(
                        {'_id': job_id}, {'$set': {'status': 'failed', 'error': result['error'][:1000], 'updated_at': now}},
                        session=session)
                return None

            counts = {key: result[key] for key in ('inserted', 'duplicates', 'rejected')}
            if (any(type(value) is not int or value < 0 for value in counts.values())
                    or sum(counts.values()) != batch['end_offset'] - batch['start_offset']
                    or result['checkpoint'] != batch['end_offset']):
                raise ValueError('Invalid completion counts')
            await self.batches.update_one(
                {'_id': batch_id}, {'$set': {**sent_update, 'status': 'completed',
                                            'expires_at': now + timedelta(days=self.limits.retention_days)}, **clear_lease},
                session=session)
            outstanding = await self.batches.find_one(
                {'job_id': job_id, **INCOMPLETE_BATCHES}, projection={'start_offset': 1},
                sort=[('start_offset', ASCENDING)], session=session)
            checkpoint = job['produced'] if outstanding is None else outstanding['start_offset']
            status = 'completed' if checkpoint == job['total'] and job['status'] in ACTIVE_JOBS else job['status']
            await self.jobs.update_one(
                {'_id': job_id}, {'$inc': counts, '$set': {'checkpoint': checkpoint, 'status': status, 'updated_at': now}},
                session=session)
            return checkpoint, status

        try:
            state = await self._transaction(complete_batch)
        except TimeoutError as exc:
            raise ReplayStoreUnavailable(f'No replay commit within {COMMIT_TIMEOUT_SECONDS} s') from exc
        except PyMongoError as exc:
            if mongo_temporarily_unavailable(exc):
                raise ReplayStoreUnavailable(f'{type(exc).__name__}: {str(exc)[:200]}') from exc
            raise
        if state is not None:
            log.info('Completed batch=%s job=%s checkpoint=%s status=%s', batch_id, job_id, *state)
```

## Outcomes and indexes

Batch completion returns `{job_id, batch_id, checkpoint, inserted, duplicates, rejected}`. The sum of the counts must match the batch size. Failure messages carry `error`. Ingestion uniquely indexes the job idempotency key. The deterministic batch key `_id = uuid5(job_id, start_offset)` is staged in the same transaction as the next offset. Partial MongoDB indexes support due jobs, pending checkpoint calculation, dispatch leases and cancellation. Outbox payloads retain source references `{snapshot_id, snapshot_hash, start, end}`. Completed replay batches have a TTL deadline after `REPLAY_RETENTION_DAYS` (default seven days). Content indexes committed times and its outbox status and expires sent outbox entries after one day. The stored total for a scope sums 64 counter slots (`<scope>#NN`) plus the scope document.

## Manual reconciliation

```javascript
db.source_documents.countDocuments({corpus_scope:"kaggle-cs"})
db.corpus_counters.aggregate([{$group:{_id:{$first:{$split:["$_id","#"]}},stored:{$sum:"$stored_documents"}}}])
db.source_documents.countDocuments({corpus_scope:"synthetic-cs"})
db.source_documents.countDocuments({corpus_scope:"synthetic-cs", is_synthetic:{$ne:true}})  // must be 0
db.committed_batches.find({}, {result:1}).limit(5)
db.getSiblingDB("ingestion").replay_jobs.find({}, {status:1, produced:1, checkpoint:1}).limit(5)
```

Each document count must agree with its scope counter once its replay has drained. Content updates the counter in the same transaction as the batch. The acceptance check can run a full scan after the test, while the live dashboard reads counters.
