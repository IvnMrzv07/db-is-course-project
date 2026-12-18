import asyncio
import os
from contextlib import asynccontextmanager
import logging
import time
from typing import Literal
from uuid import UUID
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError
from content_service.runtime import (build_runtime, build_cluster_controller, build_cluster_status,
                                     build_distributed_controller, build_player_profiles, build_read_workload,
                                     build_routing_comparison, build_tournaments)
from content_service.application.dtos.document_query import DocumentQuery
from content_service.application.dtos.distributed_query import DistributedAggregationQuery
from content_service.application.ports.corpus_store import DocumentNotEditable, EditConflict, StoreUnavailable
from contracts.operator_access import operator, token_router
from contracts.live_logs import (LEVELS, SERVICES, LogFollower, capture_live_logs, log_directory, read_logs, service_level,
                                 set_service_level, sse_event)

STREAM_POLL_SECONDS = 0.25
STREAM_HEARTBEAT_SECONDS = 15.0
STREAM_BACKLOG = 50

@asynccontextmanager
async def lifespan(app):
    with capture_live_logs():
        client, _, controller, commands = await build_runtime()
        app.state.controller = controller
        app.state.commands = commands
        app.state.distributed = build_distributed_controller(client)
        cluster = build_cluster_status(client)
        app.state.cluster = build_cluster_controller(cluster)
        app.state.players = build_player_profiles(client)
        app.state.tournaments = build_tournaments(client)
        set_recommendations(os.getenv('RECOMMENDATIONS_ENABLED', '1') != '0')
        app.state.routing = build_routing_comparison(client)
        app.state.read_load_commands, app.state.read_load = await build_read_workload(client)
        app.state.client = client
        try:
            yield
        finally:
            await cluster.close()
            await client.close()

app = FastAPI(title='Content API', lifespan=lifespan)
app.include_router(token_router)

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
                    corpus_scope: str = Query('kaggle-cs', max_length=32),
                    sort: str = Query('id', max_length=8)):
    try:
        query = DocumentQuery(q=q, document_type=document_type, tournament=tournament, team=team,
                              date_from=date_from, date_to=date_to, page=page, page_size=page_size,
                              corpus_scope=corpus_scope, sort=sort)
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
         limit: int = Query(75, ge=1, le=150), exact: bool = False):
    """`level` selects that level and above; `exact=true` restores the exact-match filter."""
    directory = _log_filters(service, level)
    return {'items': read_logs(directory, service, level, q, limit, exact),
            'levels': {name: service_level(directory, name) for name in SERVICES}}


def _log_filters(service: str | None, level: str | None):
    directory = log_directory()
    if directory is None:
        raise HTTPException(503, 'Live logs are unavailable')
    if (service and service not in SERVICES) or (level and level not in LEVELS):
        raise HTTPException(422, 'Unknown log service or level')
    return directory


@app.get('/api/v1/logs/stream', dependencies=[Depends(operator)])
async def stream_logs(request: Request, service: str | None = None, level: str | None = None,
                      q: str = Query('', max_length=120), exact: bool = False,
                      backlog: int = Query(STREAM_BACKLOG, ge=0, le=150)):
    """Server-Sent Events: the last `backlog` matching records, then every new record as soon as a process writes it.
    Each event is `data: <json record>`; a `: ping` comment every 15 s keeps proxies from closing an idle stream."""
    directory = _log_filters(service, level)
    follower = LogFollower(directory, service, level, q, exact)
    initial = read_logs(directory, service, level, q, backlog, exact) if backlog else []

    async def events():
        yield 'retry: 2000\n\n'
        yield sse_event({'levels': {name: service_level(directory, name) for name in SERVICES}}, 'levels')
        for record in reversed(initial):
            yield sse_event(record)
        quiet_since = time.monotonic()
        while not await request.is_disconnected():
            records = await asyncio.to_thread(follower.poll)
            for record in records:
                yield sse_event(record)
            if records:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= STREAM_HEARTBEAT_SECONDS:
                quiet_since = time.monotonic()
                yield ': ping\n\n'
            await asyncio.sleep(STREAM_POLL_SECONDS)

    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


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


def set_recommendations(enabled: bool):
    app.state.players.recommendations_enabled = app.state.tournaments.recommendations_enabled = enabled
    return {'enabled': enabled}


@app.get('/api/v1/corpus/recommendations', dependencies=[Depends(operator)])
async def recommendation_status():
    return {'enabled': app.state.players.recommendations_enabled}


@app.patch('/api/v1/corpus/recommendations', dependencies=[Depends(operator)])
async def recommendations(enabled: bool):
    return set_recommendations(enabled)


@app.get('/api/v1/corpus/players')
async def players(q: str = Query('', max_length=100), country: str | None = Query(None, pattern=r'^[A-Z]{2}$')):
    return await app.state.players.list_players(q, country)


@app.get('/api/v1/corpus/players/{player_id}')
async def player(player_id: str = Path(min_length=1, max_length=64)):
    profile = await app.state.players.get(player_id)
    if profile is None:
        raise HTTPException(404, 'Player not found in the factual corpus')
    return profile

@app.get('/api/v1/corpus/tournaments')
async def tournaments(q: str = Query('', max_length=100)):
    """Tournaments of the factual corpus: series, maps, teams and dates (50 latest matching)."""
    return await app.state.tournaments.list_tournaments(q)


@app.get('/api/v1/corpus/tournaments/{name:path}')
async def tournament(name: str = Path(min_length=1, max_length=200)):
    """Participants with their records, champion (winner of the last series), map pool and dates."""
    summary = await app.state.tournaments.tournament(name)
    if summary is None:
        raise HTTPException(404, 'Tournament not found in the factual corpus')
    return summary


@app.get('/api/v1/corpus/teams')
async def teams(q: str = Query('', max_length=100)):
    return await app.state.tournaments.list_teams(q)


@app.get('/api/v1/corpus/teams/{name:path}')
async def team(name: str = Path(min_length=1, max_length=200)):
    """Line-up, win share by map, recent series and similar teams."""
    profile = await app.state.tournaments.team(name)
    if profile is None:
        raise HTTPException(404, 'Team not found in the factual corpus')
    return profile


class ReadLoadBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target_rate: int = Field(ge=0, le=2000, strict=True)


@app.get('/api/v1/read-load')
async def read_load():
    """Shadow read workload: target rate and the last per-second samples of `content_service.read_load`."""
    return await app.state.read_load.status()


@app.patch('/api/v1/read-load', dependencies=[Depends(operator)])
async def change_read_load(body: ReadLoadBody):
    try:
        return await app.state.read_load_commands.set_rate(body.target_rate)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

@app.get('/api/v1/cluster/status')
async def cluster_status():
    """Shard availability seen by mongos (and documents per shard while all shards are up)."""
    return await app.state.cluster.status()

@app.get('/api/v1/distributed/routing-comparison')
async def routing_comparison(samples: int = Query(50, ge=5, le=200)):
    """Live p50/p95: point reads by the shard key (one shard) vs scatter-gather reads of the same documents."""
    return await app.state.routing.compare(samples)


@app.get('/api/v1/distributed/map-reduce')
async def distributed_map_reduce(metric: str = Query('map_pool', max_length=32),
                                 corpus_scope: str = Query('all', max_length=32),
                                 document_type: str | None = Query(None, max_length=16),
                                 engine: str = Query('aggregate', max_length=16),
                                 limit: int = Query(20, ge=1, le=100), explain: bool = True,
                                 sort_by: str | None = Query(None, max_length=16),
                                 order: str = Query('desc', max_length=4),
                                 min_maps: int = Query(0, ge=0, le=100_000)):
    """Map-reduce aggregation over template_version 2 documents, executed on every shard via mongos."""
    try:
        query = DistributedAggregationQuery(metric=metric, corpus_scope=corpus_scope, document_type=document_type,
                                            engine=engine, limit=limit, explain=explain,
                                            sort_by=sort_by or None, order=order, min_maps=min_maps)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await app.state.distributed.run(query)
