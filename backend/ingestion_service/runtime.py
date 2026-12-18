import os

from pymongo import AsyncMongoClient

from ingestion_service.infrastructure.database.replay_store import MongoReplayStore, ProductionLimits
from ingestion_service.application.services.commands.replay_operations import ReplayOperations
from ingestion_service.application.services.queries.replay_monitor import ReplayMonitor
from ingestion_service.presentation.api.controllers.replay_controller import ReplayController

async def build_store(*, load_catalog: bool = True):
    client = AsyncMongoClient(os.getenv('REPLAY_MONGO_URL') or os.environ['MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True)
    database = client.get_database(os.environ.get('INGESTION_MONGO_DATABASE', 'ingestion'))
    store = MongoReplayStore(database, os.environ.get('CORPUS_DIR', 'data/prepared'), ProductionLimits.from_env())
    try:
        await store.initialize(load_catalog=load_catalog)
        if os.getenv('WRITE_SHARDS') and load_catalog:
            from contracts.shard_routes import ChunkMap
            store.routing = ChunkMap(AsyncMongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=3000))
    except BaseException:
        await client.close()
        raise
    return client, store


async def build_runtime():
    client, store = await build_store()
    return client, store, ReplayController(ReplayOperations(store), ReplayMonitor(store))
