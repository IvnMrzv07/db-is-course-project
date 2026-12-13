"""Measure MAX ingestion with optional concurrent edits of prepared synthetic documents."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.load.metrics import percentile
from tools.ops.cs_ops import read_env


async def document_count(client) -> int:
    for attempt in range(3):
        try:
            response = await client.get('/api/v1/corpus/statistics')
            response.raise_for_status()
            return response.json()['stored_by_scope'].get('load-cs', 0)
        except httpx.HTTPError:
            if attempt == 2:
                raise
            await asyncio.sleep(0.4)
    raise AssertionError('Unreachable')


async def cleanup(client, job):
    paused = await client.post(f'/api/v1/replays/{job}/pause')
    paused.raise_for_status()
    try:
        async with asyncio.timeout(100):
            while True:
                response = await client.get(f'/api/v1/replays/{job}')
                response.raise_for_status()
                final = response.json()
                if final['backlog'] == 0:
                    return final
                await asyncio.sleep(1)
    finally:
        response = await client.post(f'/api/v1/replays/{job}/cancel')
        response.raise_for_status()


async def measure(args, token: str) -> dict:
    edits = []
    samples = []
    start_count = 0
    headers = {'Authorization': 'Bearer ' + token}
    async with httpx.AsyncClient(base_url=args.url.rstrip('/'), headers=headers, timeout=10) as client:
        start_count = await document_count(client)
        if start_count:
            raise ValueError('Begin with an empty load-cs corpus on an isolated test stand')
        candidates = []
        if args.edits_rps:
            response = await client.get('/api/v1/documents', params={'corpus_scope': 'synthetic-cs', 'page_size': 30})
            response.raise_for_status()
            candidates = response.json()['items']
            if len(candidates) < 20:
                raise ValueError('Import synthetic-cs on the isolated test stand first')

        async def edit(record, deadline, pace):
            while time.perf_counter() < deadline:
                started = time.perf_counter()
                marker = uuid4().hex
                code = 0
                try:
                    response = await client.patch(f"/api/v1/documents/{record['id']}", json={
                        'version': record['version'], 'title': f'Load test {marker}',
                        'text': f'Synthetic maintenance benchmark marker {marker}.',
                    })
                    code = response.status_code
                    if code == 200:
                        record = response.json()['document']
                except (httpx.HTTPError, ValueError):
                    pass
                edits.append({'status': code, 'ms': round((time.perf_counter() - started) * 1000, 2)})
                await asyncio.sleep(max(0, started + pace - time.perf_counter()))

        response = await client.post('/api/v1/replays', headers={'Idempotency-Key': str(uuid4())},
                                     json={'snapshot_id': 'load-cs', 'target_rate': 0})
        response.raise_for_status()
        job = response.json()['id']
        begun = time.perf_counter()
        tasks = []
        try:
            if candidates:
                pace = len(candidates) / args.edits_rps
                async def delayed(record, index):
                    await asyncio.sleep(index / args.edits_rps)
                    await edit(record, begun + args.seconds, pace)
                tasks = [asyncio.create_task(delayed(record, index)) for index, record in enumerate(candidates)]
            for second in range(args.seconds + 1):
                await asyncio.sleep(max(0, begun + second - time.perf_counter()))
                if time.perf_counter() > begun + args.seconds + 1:
                    break
                try:
                    count = await document_count(client)
                    samples.append({'t': round(time.perf_counter() - begun, 3), 'stored': count})
                except httpx.HTTPError as error:
                    samples.append({'t': round(time.perf_counter() - begun, 3), 'stored': None,
                                    'error': type(error).__name__})
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            final = await cleanup(client, job)
    available = [row for row in samples if row['stored'] is not None]
    if len(available) < 2:
        raise RuntimeError('Too few durable-document samples')
    elapsed = available[-1]['t'] - available[0]['t']
    stored = available[-1]['stored'] - available[0]['stored']
    successful = [row['ms'] for row in edits if row['status'] == 200]
    return {'job_id': job, 'seconds': round(elapsed, 2), 'stored': stored, 'mean_docs_per_s': round(stored / elapsed, 2),
            'requested_edits_rps': args.edits_rps, 'successful_edits': len(successful),
            'edit_failures': len(edits) - len(successful), 'edit_p95_ms': percentile(successful, .95),
            'final_checkpoint': final['checkpoint'], 'final_backlog': final['backlog'],
            'missing_samples': len(samples) - len(available), 'samples': samples, 'edits': edits}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8082')
    parser.add_argument('--env-file', type=Path, default=Path('.env'))
    parser.add_argument('--seconds', type=int, default=75, choices=range(10, 601), metavar='10–600')
    parser.add_argument('--edits-rps', type=int, default=0, choices=range(0, 31), metavar='0–30')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get('OPERATOR_TOKEN') or read_env(args.env_file).get('OPERATOR_TOKEN', '')
    if len(token) < 24:
        parser.error('Set OPERATOR_TOKEN in the specified env file or current environment')
    result = asyncio.run(measure(args, token))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key not in ('samples', 'edits')}, ensure_ascii=False))
    return bool(args.edits_rps and not result['successful_edits'])


if __name__ == '__main__':
    sys.exit(main())
