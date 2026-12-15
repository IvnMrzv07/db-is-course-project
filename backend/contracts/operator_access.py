"""HTTP dependency for local operator actions shared by the coursework APIs.

`OPERATOR_PASSWORD` (default `12345`) lets a demo operator exchange a short password for the
long `OPERATOR_TOKEN` through `POST /api/v1/operator/token`. An empty value disables the exchange.
"""
import asyncio
import os
import secrets

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

DEFAULT_OPERATOR_PASSWORD = '12345'
FAILED_PASSWORD_DELAY_SECONDS = 0.5


async def operator(authorization: str = Header('')):
    token = os.environ.get('OPERATOR_TOKEN', '')
    if len(token) < 24 or not secrets.compare_digest(authorization.encode(), ('Bearer ' + token).encode()):
        raise HTTPException(401, 'Operator token required', headers={'WWW-Authenticate': 'Bearer'})


def operator_password() -> str:
    return os.environ.get('OPERATOR_PASSWORD', DEFAULT_OPERATOR_PASSWORD)


class OperatorPassword(BaseModel):
    password: str = Field(min_length=1, max_length=256)


token_router = APIRouter()


@token_router.post('/api/v1/operator/token')
async def operator_token(body: OperatorPassword):
    """Return the operator token when the password matches `OPERATOR_PASSWORD`, otherwise 401."""
    token = os.environ.get('OPERATOR_TOKEN', '')
    expected = operator_password()
    if not expected or len(token) < 24:
        raise HTTPException(503, 'Operator password sign-in is disabled')
    if not secrets.compare_digest(body.password.encode(), expected.encode()):
        # A short pause makes guessing the demo password over HTTP slower.
        await asyncio.sleep(FAILED_PASSWORD_DELAY_SECONDS)
        raise HTTPException(401, 'Invalid operator password')
    return {'token': token}
