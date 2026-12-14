"""Opt-in real MongoDB transaction tests; needs a replica set, never production data."""
import asyncio
import copy
import os
from uuid import uuid4, UUID
import pytest
from pymongo import AsyncMongoClient
from content_service.infrastructure.database.corpus_repository import MongoCorpusRepository
from content_service.application.services.commands.corpus_command_service import CorpusCommandService
from content_service.application.dtos.document_query import DocumentQuery
from ingestion_service.infrastructure.datasets.prepare_corpus import convert

pytestmark=pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'),reason='Requires isolated MongoDB replica set')

def test_real_mongo_transactions_queries_idempotency_and_rollback():
    async def scenario():
        client=AsyncMongoClient(os.environ['TEST_MONGO_URL'],serverSelectionTimeoutMS=5000,tz_aware=True)
        database=client['test_'+uuid4().hex]
        try:
            repo=MongoCorpusRepository(database);await repo.initialize();commands=CorpusCommandService(repo)
            source={'match_id':'1','game_id':'2','is_total':'False','team1':'Alpha.*','team2':'Beta',
                'tournament':'Cup','datetime':'2024-02-29 12:00:00','map_name':'Dust2','score1_game':'13','score2_game':'7'}
            document=convert(source,'test-digest')
            batch={'job_id':str(uuid4()),'batch_id':str(uuid4()),'checkpoint':1,'prepared_at':'2026-01-01T00:00:00+00:00','documents':[document]}
            first=await commands.store(batch);assert first['inserted']==1
            assert await commands.store(batch)==first
            again=await commands.store({**batch,'batch_id':str(uuid4())});assert again['duplicates']==1
            assert (await repo.statistics())['stored_documents']==1
            assert await database.source_documents.count_documents({})==1
            assert (await repo.browse(DocumentQuery(q='ALPHA.*',team='Beta',date_to='2024-02-29')))['total']==1
            assert (await repo.browse(DocumentQuery(q='Alpha....')))['total']==0
            assert (await repo.browse(DocumentQuery(page=2)))['items']==[]
            assert (await repo.read(UUID(document['id'])))['text']==document['text']
            assert await repo.read(uuid4()) is None
            # Insert a new document, then force a snapshot mismatch later in the same transaction.
            new=convert({**source,'match_id':'9'},'test-digest')
            changed={**document,'metadata':{**document['metadata'],'snapshot_sha256':'different'}}
            with pytest.raises(ValueError):await commands.store({**batch,'batch_id':str(uuid4()),'checkpoint':3,'documents':[new,changed]})
            assert await database.source_documents.count_documents({})==1
            assert await database.committed_batches.count_documents({})==2
            assert await database.outbox.count_documents({'sent':False})==2
        finally:
            await client.drop_database(database.name)
            await client.close()
    asyncio.run(scenario())


def test_concurrent_batches_lose_and_duplicate_nothing():
    """Overlapping batches on parallel writers: documents, counter slots and receipts stay consistent."""
    async def scenario():
        client=AsyncMongoClient(os.environ['TEST_MONGO_URL'],serverSelectionTimeoutMS=5000,tz_aware=True)
        database=client['test_'+uuid4().hex]
        try:
            repo=MongoCorpusRepository(database);await repo.initialize();commands=CorpusCommandService(repo)
            base={'game_id':'2','is_total':'False','team1':'Alpha','team2':'Beta','tournament':'Cup',
                'datetime':'2024-02-29 12:00:00','map_name':'Dust2','score1_game':'13','score2_game':'7'}
            documents=[convert({**base,'match_id':str(index)},'digest') for index in range(3000)]
            def batch(start,stop):return {'job_id':str(uuid4()),'batch_id':str(uuid4()),'checkpoint':stop,
                'prepared_at':'2026-01-01T00:00:00+00:00','documents':documents[start:stop]}
            # Every document is sent twice (two jobs) and every third batch is delivered twice.
            batches=[batch(start,start+250) for start in range(0,3000,250) for _ in range(2)]
            deliveries=batches+batches[::3]
            results=await asyncio.gather(*(commands.store(copy.deepcopy(b)) for b in deliveries))
            assert await database.source_documents.count_documents({})==3000
            assert sum(r['inserted'] for r in results[:len(batches)])==3000
            assert sum(r['duplicates'] for r in results[:len(batches)])==3000
            assert (await repo.statistics())['stored_documents']==3000
            assert await database.committed_batches.count_documents({})==len(batches)
            rows=await repo.unsent(1000);assert len(rows)==len(batches)
            await repo.mark_sent(rows);assert await repo.unsent(10)==[]
            assert 'sent_at' in await database.outbox.find_one({'sent':True})
        finally:
            await client.drop_database(database.name)
            await client.close()
    asyncio.run(scenario())


def test_beanie_edit_versions_and_template_migration(tmp_path):
    """Edit through Beanie keeps the 409 on a stale version; a template migration rebases stored documents."""
    import hashlib, json
    from content_service.application.ports.corpus_store import DocumentNotEditable, EditConflict
    from content_service.infrastructure.database.schema_migrations import SchemaMigrator, load_target
    async def scenario():
        client=AsyncMongoClient(os.environ['TEST_MONGO_URL'],serverSelectionTimeoutMS=5000,tz_aware=True)
        database=client['test_'+uuid4().hex]
        try:
            repo=MongoCorpusRepository(database);await repo.initialize();commands=CorpusCommandService(repo)
            source={'match_id':'1','game_id':'2','is_total':'False','team1':'Alpha','team2':'Beta',
                'tournament':'Cup','datetime':'2024-02-29 12:00:00','map_name':'Dust2','score1_game':'13','score2_game':'7'}
            factual=convert(source,'digest')
            synthetic={**convert({**source,'match_id':'2'},'digest'),'corpus_scope':'synthetic-cs','is_synthetic':True,'version':1}
            await commands.store({'job_id':str(uuid4()),'batch_id':str(uuid4()),'checkpoint':2,
                'prepared_at':'2026-01-01T00:00:00+00:00','documents':[factual,synthetic]})
            edited=await repo.edit(UUID(synthetic['id']),1,'New title','New text')
            assert edited['document']['version']==2 and edited['document']['title']=='New title'
            with pytest.raises(EditConflict):await repo.edit(UUID(synthetic['id']),1,'Stale','Stale')
            with pytest.raises(DocumentNotEditable):await repo.edit(UUID(factual['id']),1,'x','x')
            with pytest.raises(LookupError):await repo.edit(uuid4(),1,'x','x')

            new=convert(source,'digest-2')
            new['metadata']['template_version']='3'; new['text']='Rendered by template 3'
            jsonl=(json.dumps(new,ensure_ascii=False)+'\n').encode()
            (tmp_path/'kaggle-cs.jsonl').write_bytes(jsonl)
            (tmp_path/'kaggle-cs.manifest.json').write_text(json.dumps({'snapshot_sha256':'digest-2','template_version':'3',
                'accepted':1,'jsonl_sha256':hashlib.sha256(jsonl).hexdigest()}))
            batch={'job_id':str(uuid4()),'batch_id':str(uuid4()),'checkpoint':1,'prepared_at':'2026-01-01T00:00:00+00:00','documents':[new]}
            with pytest.raises(ValueError,match='schema_migrate.py'):await commands.store(batch)
            migrator=SchemaMigrator(database);target=load_target(tmp_path,'kaggle-cs')
            assert (await migrator.apply(target,dry_run=True))['pending']==1
            assert (await migrator.apply(target))['modified']==1
            assert (await migrator.apply(target))['status']=='already-applied'
            stored=await database.source_documents.find_one({'_id':new['id']})
            assert stored['metadata']['template_version']=='3' and stored['text']=='Rendered by template 3'
            assert (await commands.store(batch))['duplicates']==1
            assert {'scope':'kaggle-cs','template_version':'3','documents':1} in (await migrator.status())['templates']
        finally:
            await client.drop_database(database.name)
            await client.close()
    asyncio.run(scenario())


def shard_host_map():
    """`TEST_SHARD_HOSTS=shard1a:27018=127.0.0.1:27185,...`: how the test host reaches shard members (default: as named)."""
    pairs = [item.split('=', 1) for item in os.getenv('TEST_SHARD_HOSTS', '').split(',') if '=' in item]
    return {name.strip(): address.strip() for name, address in pairs}


async def shard_primary(shard_host: str, mapping: dict, **options):
    """Direct connection (`directConnection=True`) to the PRIMARY of one shard replica set."""
    _, members = shard_host.split('/', 1) if '/' in shard_host else ('', shard_host)
    for member in members.split(','):
        address = mapping.get(member, member)
        direct = AsyncMongoClient(f'mongodb://{address}/', directConnection=True, serverSelectionTimeoutMS=3000,
                                  tz_aware=True, **options)
        try:
            if (await direct.admin.command('hello')).get('isWritablePrimary'):
                return direct
        except Exception:
            pass
        await direct.close()
    pytest.skip(f'No shard primary reachable directly from the test host: {shard_host} (set TEST_SHARD_HOSTS)')


def owning_shard(chunks, hashed):
    from bson.max_key import MaxKey
    from bson.min_key import MinKey
    for chunk in chunks:
        low, high = chunk['min']['_id'], chunk['max']['_id']
        if (isinstance(low, MinKey) or low <= hashed) and (isinstance(high, MaxKey) or hashed < high):
            return chunk['shard']
    raise AssertionError(f'No chunk owns hashed key {hashed}')


def test_hashed_shard_key_routes_one_document_to_one_shard_and_spreads_a_batch():
    """Through mongos: shardCollection {_id: 'hashed'}; a repository write lands on the shard that owns its chunk
    (explain SINGLE_SHARD == config.chunks), byte-identical on that shard's primary; a batch covers every shard."""
    from bson import encode
    from bson.codec_options import CodecOptions
    from bson.raw_bson import RawBSONDocument
    from collections import Counter

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True)
        if (await client.admin.command('hello')).get('msg') != 'isdbgrid':
            await client.close()
            pytest.skip('Requires mongos (sharded cluster)')
        database = client['test_' + uuid4().hex]
        namespace = f'{database.name}.source_documents'
        directs = []
        try:
            await client.admin.command('enableSharding', database.name)
            await client.admin.command('shardCollection', namespace, key={'_id': 'hashed'})
            repo = MongoCorpusRepository(database); await repo.initialize(); commands = CorpusCommandService(repo)
            shards = {row['_id']: row['host'] async for row in client.config.shards.find()}
            collection_uuid = (await client.config.collections.find_one({'_id': namespace}))['uuid']
            chunks = await client.config.chunks.find({'uuid': collection_uuid}).to_list(None)
            assert {chunk['shard'] for chunk in chunks} == set(shards), 'every shard owns chunks of the new collection'

            base = {'game_id': '2', 'is_total': 'False', 'team1': 'Alpha', 'team2': 'Beta', 'tournament': 'Cup',
                    'datetime': '2024-02-29 12:00:00', 'map_name': 'Dust2', 'score1_game': '13', 'score2_game': '7'}
            def batch(documents):
                return {'job_id': str(uuid4()), 'batch_id': str(uuid4()), 'checkpoint': len(documents),
                        'prepared_at': '2026-01-01T00:00:00+00:00', 'documents': documents}

            # 1) One document through the repository (batch transaction via mongos).
            document = convert({**base, 'match_id': 'shard-probe'}, 'digest')
            assert (await commands.store(batch([document])))['inserted'] == 1

            # 2) Targeted route: explain names one shard, and config.chunks agrees for the hashed _id.
            plan = (await database.command('explain', {'find': 'source_documents', 'filter': {'_id': document['id']}},
                                           verbosity='queryPlanner'))['queryPlanner']['winningPlan']
            assert plan['stage'] == 'SINGLE_SHARD' and len(plan['shards']) == 1
            target = plan['shards'][0]['shardName']
            hashed = (await (await database.source_documents.aggregate([
                {'$match': {'_id': document['id']}}, {'$project': {'h': {'$toHashedIndexKey': '$_id'}}}])).to_list(1))[0]['h']
            assert owning_shard(chunks, hashed) == target

            raw = CodecOptions(document_class=RawBSONDocument)
            routed = await client.get_database(database.name, codec_options=raw).source_documents.find_one({'_id': document['id']})
            direct = await shard_primary(shards[target], shard_host_map(), document_class=RawBSONDocument)
            directs.append(direct)
            stored = await direct[database.name].source_documents.find_one({'_id': document['id']})
            assert stored is not None and stored.raw == routed.raw and encode(stored) == encode(routed)
            for other, host in shards.items():
                if other != target:
                    peer = await shard_primary(host, shard_host_map()); directs.append(peer)
                    assert await peer[database.name].source_documents.count_documents({'_id': document['id']}) == 0

            # 3) A batch of N documents spreads over every shard; per-shard counts match the chunk map and sum to N + 1.
            count = 600
            documents = [convert({**base, 'match_id': f'spread-{index}'}, 'digest') for index in range(count)]
            assert (await commands.store(batch(documents)))['inserted'] == count
            hashes = await (await database.source_documents.aggregate([
                {'$project': {'h': {'$toHashedIndexKey': '$_id'}}}])).to_list(None)
            expected = Counter(owning_shard(chunks, row['h']) for row in hashes)
            per_shard = {}
            for name, host in shards.items():
                peer = await shard_primary(host, shard_host_map()); directs.append(peer)
                per_shard[name] = await peer[database.name].source_documents.count_documents({})
            assert per_shard == dict(expected) and all(per_shard[name] > 0 for name in shards)
            assert sum(per_shard.values()) == count + 1 == await database.source_documents.count_documents({})
            assert (await repo.statistics())['stored_documents'] == count + 1
        finally:
            for direct in directs:
                await direct.close()
            await client.drop_database(database.name)
            await client.close()
    asyncio.run(scenario())


async def shard_members(shard_host: str, mapping: dict):
    """Direct connection to every member of one shard replica set, with its current role from `hello`."""
    _, members = shard_host.split('/', 1) if '/' in shard_host else ('', shard_host)
    result = []
    for member in members.split(','):
        direct = AsyncMongoClient(f'mongodb://{mapping.get(member, member)}/', directConnection=True,
                                  serverSelectionTimeoutMS=3000, tz_aware=True)
        try:
            hello = await direct.admin.command('hello')
        except Exception:
            await direct.close()
            pytest.skip(f'Shard member {member} is not reachable directly from the test host (set TEST_SHARD_HOSTS)')
        result.append((member, 'PRIMARY' if hello.get('isWritablePrimary') else
                       'SECONDARY' if hello.get('secondary') else 'OTHER', direct))
    return result


def test_secondary_preferred_reads_reach_shard_secondaries_and_the_point_read_stays_on_primary():
    """Through mongos on a sharded replica-set stand: Content's `browse` with `READ_PREFERENCE=secondaryPreferred`
    is served by a SECONDARY of every shard (the profiler of each member records who ran the `find`), while the
    Beanie point read after an edit and the batch transaction stay on the PRIMARY."""
    from content_service.infrastructure.database.read_preference import read_preference

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True)
        if (await client.admin.command('hello')).get('msg') != 'isdbgrid':
            await client.close()
            pytest.skip('Requires mongos (sharded cluster of replica sets)')
        database = client['test_' + uuid4().hex]
        namespace = f'{database.name}.source_documents'
        members = []
        try:
            await client.admin.command('enableSharding', database.name)
            await client.admin.command('shardCollection', namespace, key={'_id': 'hashed'})
            repo = MongoCorpusRepository(database, read_preference=read_preference('secondaryPreferred', 90))
            await repo.initialize(); commands = CorpusCommandService(repo)
            base = {'game_id': '2', 'is_total': 'False', 'team1': 'Alpha', 'team2': 'Beta', 'tournament': 'Cup',
                    'datetime': '2024-02-29 12:00:00', 'map_name': 'Dust2', 'score1_game': '13', 'score2_game': '7'}
            documents = [convert({**base, 'match_id': f'route-{index}'}, 'digest') for index in range(90)]
            # The batch transaction commits with w:majority, so at least one SECONDARY of each shard has the rows.
            assert (await commands.store({'job_id': str(uuid4()), 'batch_id': str(uuid4()), 'checkpoint': 90,
                                          'prepared_at': '2026-01-01T00:00:00+00:00', 'documents': documents}))['inserted'] == 90

            shards = {row['_id']: row['host'] async for row in client.config.shards.find()}
            for shard, host in shards.items():
                for name, role, direct in await shard_members(host, shard_host_map()):
                    members.append((shard, name, role, direct))
                    await direct[database.name].command('profile', 2)
            for shard in shards:
                roles = [role for owner, _, role, _ in members if owner == shard]
                assert roles.count('PRIMARY') == 1 and roles.count('SECONDARY') >= 1, (shard, roles)

            async def finds(where: dict) -> dict:
                counts = {}
                for shard, name, role, direct in members:
                    count = await direct[database.name]['system.profile'].count_documents(
                        {'ns': namespace, 'op': 'query', **where})
                    counts[(shard, role)] = counts.get((shard, role), 0) + count
                return counts

            # 1) Five list reads: scatter-gather to every shard, each answered by a SECONDARY.
            for page in range(1, 6):
                result = await repo.browse(DocumentQuery(page=page, page_size=10))
                assert len(result['items']) == 10 and result['total'] == 90 and not result['degraded']
            browse = await finds({'command.filter._id': {'$exists': False}})
            for shard in shards:
                assert browse.get((shard, 'SECONDARY'), 0) >= 5, browse
                assert browse.get((shard, 'PRIMARY'), 0) == 0, browse

            # 2) The point read used after an edit is PRIMARY-only: exactly one shard primary runs it.
            target = documents[0]['id']
            assert (await repo.read(UUID(target)))['id'] == target
            point = await finds({'command.filter._id': target})
            assert sum(count for (shard, role), count in point.items() if role == 'PRIMARY') == 1, point
            assert sum(count for (shard, role), count in point.items() if role == 'SECONDARY') == 0, point
        finally:
            for _, _, _, direct in members:
                try:
                    await direct[database.name].command('profile', 0)
                    await direct[database.name]['system.profile'].drop()
                except Exception:
                    pass
                await direct.close()
            await client.drop_database(database.name)
            await client.close()
    asyncio.run(scenario())
