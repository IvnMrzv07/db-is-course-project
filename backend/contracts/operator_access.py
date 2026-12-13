"""HTTP dependency for local operator actions shared by the coursework APIs."""
import os
import secrets

from fastapi import Header, HTTPException


async def operator(authorization: str = Header('')):
    token = os.environ.get('OPERATOR_TOKEN', '')
    if len(token) < 24 or not secrets.compare_digest(authorization.encode(), ('Bearer ' + token).encode()):
        raise HTTPException(401, 'Operator token required', headers={'WWW-Authenticate': 'Bearer'})
