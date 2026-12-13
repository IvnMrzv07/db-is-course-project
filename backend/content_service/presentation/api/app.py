from contextlib import asynccontextmanager
import logging
from typing import Literal
from uuid import UUID
from fastapi import Depends, FastAPI, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError
from content_service.runtime import build_runtime, build_cluster_controller, build_distributed_controller, build_player_profiles
from content_service.application.dtos.document_query import DocumentQuery
from content_service.application.dtos.distributed_query import DistributedAggregationQuery
from content_service.application.ports.corpus_store import DocumentNotEditable, EditConflict, StoreUnavailable
from contracts.operator_access import operator
from contracts.live_logs import LEVELS, SERVICES, capture_live_logs, log_directory, read_logs, service_level, set_service_level

@asynccontextmanager
async def lifespan(app):
    with capture_live_logs():
        client, _, controller, commands = await build_runtime()
        app.state.controller = controller
        app.state.commands = commands
        app.state.distributed = build_distributed_controller(client)
        app.state.cluster = build_cluster_controller(client)
        app.state.players = build_player_profiles(client)
        app.state.client = client
        try:
            yield
        finally:
            await client.close()

app = FastAPI(title='Content API', lifespan=lifespan)

@app.exception_handler(StoreUnavailable)
@app.exception_handler(PyMongoError)
async def database_error(request, exc):
    return JSONResponse(status_code=503, content={'detail': 'Document database unavailable or query timed out'})

@app.get('/health')
async def health():
    await app.state.client.admin.command('ping')
    return {'status': 'ok'}

@app.get('/api/v1/documents')
async def documents(q: str = Query('', max_length=200), document_type: str | None = None,
                    tournament: str | None = None, team: str | None = None,
                    date_from: str | None = None, date_to: str | None = None,
                    page: int = Query(1, ge=1, le=10000), page_size: int = Query(20, ge=1, le=100),
                    corpus_scope: str = Query('kaggle-cs', max_length=32)):
    try:
        query = DocumentQuery(q=q, document_type=document_type, tournament=tournament, team=team,
                              date_from=date_from, date_to=date_to, page=page, page_size=page_size,
                              corpus_scope=corpus_scope)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await app.state.controller.list(query)

@app.get('/api/v1/documents/{document_id}')
async def document(document_id: UUID):
    result = await app.state.controller.get(document_id)
    logging.getLogger(__name__).debug('Document lookup id=%s found=%s', document_id, result is not None)
    if result is None:
        raise HTTPException(404, 'Document not found')
    return result


class EditDocumentBody(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    version: int = Field(ge=1, le=2**53 - 2, strict=True)
    title: str = Field(min_length=1, max_length=240)
    text: str = Field(min_length=1, max_length=16_000)


@app.patch('/api/v1/documents/{document_id}', dependencies=[Depends(operator)])
async def edit_document(document_id: UUID, body: EditDocumentBody):
    try:
        return await app.state.commands.edit(document_id, body.version, body.title, body.text)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except DocumentNotEditable as exc:
        raise HTTPException(403, str(exc)) from exc
    except EditConflict as exc:
        raise HTTPException(409, str(exc)) from exc


class LogLevelBody(BaseModel):
    level: Literal['DEBUG', 'INFO', 'WARNING', 'ERROR']


@app.get('/api/v1/logs', dependencies=[Depends(operator)])
def logs(service: str | None = None, level: str | None = None, q: str = Query('', max_length=120),
         limit: int = Query(75, ge=1, le=150)):
    directory = log_directory()
    if directory is None:
        raise HTTPException(503, 'Live logs are unavailable')
    if (service and service not in SERVICES) or (level and level not in LEVELS):
        raise HTTPException(422, 'Unknown log service or level')
    return {'items': read_logs(directory, service, level, q, limit),
            'levels': {name: service_level(directory, name) for name in SERVICES}}


@app.patch('/api/v1/logs/{service}/level', dependencies=[Depends(operator)])
def change_log_level(service: str, body: LogLevelBody):
    directory = log_directory()
    if directory is None:
        raise HTTPException(503, 'Live logs are unavailable')
    try:
        set_service_level(directory, service, body.level)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(503, 'Could not save log level') from exc
    return {'service': service, 'level': body.level}

@app.get('/api/v1/corpus/statistics')
async def statistics():
    return await app.state.controller.statistics()


@app.get('/api/v1/corpus/players')
async def players(q: str = Query('', max_length=100), country: str | None = Query(None, pattern=r'^[A-Z]{2}$')):
    return await app.state.players.list_players(q, country)


@app.get('/api/v1/corpus/players/{player_id}')
async def player(player_id: str = Path(min_length=1, max_length=64)):
    profile = await app.state.players.get(player_id)
    if profile is None:
        raise HTTPException(404, 'Player not found in the factual corpus')
    return profile

@app.get('/api/v1/cluster/status')
async def cluster_status():
    """Shard availability seen by mongos (and documents per shard while all shards are up)."""
    return await app.state.cluster.status()

@app.get('/api/v1/distributed/map-reduce')
async def distributed_map_reduce(metric: str = Query('map_pool', max_length=32),
                                 corpus_scope: str = Query('all', max_length=32),
                                 document_type: str | None = Query(None, max_length=16),
                                 engine: str = Query('aggregate', max_length=16),
                                 limit: int = Query(20, ge=1, le=100), explain: bool = True):
    """Map-reduce aggregation over template_version 2 documents, executed on every shard via mongos."""
    try:
        query = DistributedAggregationQuery(metric=metric, corpus_scope=corpus_scope, document_type=document_type,
                                            engine=engine, limit=limit, explain=explain)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await app.state.distributed.run(query)
