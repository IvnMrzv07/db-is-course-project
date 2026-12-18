import os
import asyncio
from contextlib import asynccontextmanager
from uuid import UUID
from fastapi import FastAPI, Header, HTTPException, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import PyMongoError
from ingestion_service.runtime import build_runtime
from ingestion_service.application.services.commands.replay_operations import ReplayOperations
from ingestion_service.infrastructure.database.replay_store import Conflict
from ingestion_service.infrastructure.messaging.monitor import QueueMonitor, status
from ingestion_service.infrastructure.database.overflow import sweep, transfer
from contracts.live_logs import capture_live_logs
from contracts.operator_access import operator, token_router

@asynccontextmanager
async def lifespan(app):
    if len(os.environ.get('OPERATOR_TOKEN','')) < 24:
        raise RuntimeError('OPERATOR_TOKEN must contain at least 24 characters')
    with capture_live_logs():
        client, store, controller = await build_runtime()
        app.state.store = store
        app.state.monitor = QueueMonitor()
        app.state.client, app.state.controller = client, controller
        try:
            yield
        finally:
            await store.close()
            await client.close()

app = FastAPI(title='Ingestion API', lifespan=lifespan)
app.include_router(token_router)

@app.exception_handler(Conflict)
async def conflict(request, exc):
    return JSONResponse(status_code=409,content={'detail':str(exc)})

@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse(status_code=422,content={'detail':str(exc)})

@app.exception_handler(LookupError)
async def missing(request, exc):
    return JSONResponse(status_code=404,content={'detail':str(exc)})

@app.exception_handler(PyMongoError)
@app.exception_handler(TimeoutError)
@app.exception_handler(OSError)
async def unavailable(request, exc):
    return JSONResponse(status_code=503,content={'detail':'Import database unavailable'})

class RateBody(BaseModel):
    target_rate: int = Field(description='Documents per second, 10-100000; 0 = unlimited (MAX)')

    @field_validator('target_rate')
    @classmethod
    def supported(cls, value):
        ReplayOperations.validate_rate(value)
        return value

class StartBody(RateBody):
    snapshot_id: str = 'kaggle-cs'
    target_rate: int = 100

@app.get('/health')
async def health():
    await app.state.client.admin.command('ping')
    return {'status':'ok'}

@app.get('/api/v1/snapshots',dependencies=[Depends(operator)])
async def snapshots():
    return await app.state.controller.snapshots()

@app.post('/api/v1/replays',status_code=202,dependencies=[Depends(operator)])
async def start(body: StartBody,idempotency_key: str = Header(...,min_length=1,max_length=128)):
    return await app.state.controller.start(body.snapshot_id,body.target_rate,idempotency_key)

@app.get('/api/v1/replays',dependencies=[Depends(operator)])
async def jobs(page: int = Query(1,ge=1),page_size: int = Query(20,ge=1,le=100)):
    return await app.state.controller.list(page,page_size)

@app.get('/api/v1/replays/pressure', dependencies=[Depends(operator)])
async def pressure():
    return await status(app.state.store, app.state.monitor)


class Recovery(BaseModel):
    action: str
    lane: str = ''
    confirmation: str = ''


@app.post('/api/v1/replays/pressure', dependencies=[Depends(operator)])
async def recovery(body: Recovery):
    try:
        async with asyncio.timeout(12):
            if body.action == 'sweep':
                return await sweep(app.state.store)
            return await transfer(app.state.store, body.lane, body.action, body.confirmation)
    except (TimeoutError, OSError, PyMongoError) as exc:
        raise HTTPException(503, 'Storage unavailable. Refresh counts before retrying.') from exc


@app.get('/api/v1/replays/{job_id}',dependencies=[Depends(operator)])
async def job(job_id: UUID):
    result = await app.state.controller.get(str(job_id))
    if result is None:
        raise HTTPException(404,'Job not found')
    return result

@app.patch('/api/v1/replays/{job_id}/rate',dependencies=[Depends(operator)])
async def rate(job_id: UUID,body: RateBody):
    return await app.state.controller.change(str(job_id),'rate',body.target_rate)

@app.post('/api/v1/replays/{job_id}/pause',dependencies=[Depends(operator)])
async def pause(job_id: UUID):
    return await app.state.controller.change(str(job_id),'pause')

@app.post('/api/v1/replays/{job_id}/resume',dependencies=[Depends(operator)])
async def resume(job_id: UUID):
    return await app.state.controller.change(str(job_id),'resume')

@app.post('/api/v1/replays/{job_id}/cancel',dependencies=[Depends(operator)])
async def cancel(job_id: UUID):
    return await app.state.controller.change(str(job_id),'cancel')
