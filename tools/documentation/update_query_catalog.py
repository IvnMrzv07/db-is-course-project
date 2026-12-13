from pathlib import Path
import ast
root=Path(__file__).resolve().parents[2]
path=root/'docs/stages9-12-queries.md'
old=path.read_text(encoding='utf-8')
intro=old.split('### content_service/')[0].rstrip()+'\n'
footer=old[old.index('## Outcomes and indexes'):]
chunks=[intro]
for filename in ['content_service/infrastructure/database/corpus_repository.py','content_service/infrastructure/database/cluster_status.py','content_service/infrastructure/database/corpus_maintenance.py','content_service/worker.py']:
    source=(root/'backend'/filename).read_text(encoding='utf-8')
    for item in ast.walk(ast.parse(source)):
        if isinstance(item,(ast.FunctionDef,ast.AsyncFunctionDef)) and item.name in ('mongo_filter','initialize','browse','_total','_counters','read','statistics','persist_batch','unsent','mark_sent','status','verify','stats','_delete','_pages','reset','dispatch_once'):
            chunks.append(f'### {filename} — {item.name}\n\n```python\n{ast.get_source_segment(source,item)}\n```\n')
distributed='content_service/infrastructure/database/distributed_aggregation.py'
source=(root/'backend'/distributed).read_text(encoding='utf-8')
for top in ast.parse(source).body:
    for node in [top]+(list(top.body) if isinstance(top,ast.ClassDef) else []):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ('build_match','build_pipeline','build_map_reduce','count','execute','topology'):
            chunks.append(f'### {distributed} — {node.name}\n\n```python\n{ast.get_source_segment(source,node)}\n```\n')
chunks.append('## Elasticsearch queries (cs-sharded only)\n\n'
    'Search owns alias `cs-documents` -> index `cs-documents-v1` (`INDEX_DEFINITION`: 1 shard, 0 replicas, `dynamic: strict`, analyzer `cs_text` = standard + lowercase + asciifolding; `metadata` kept in `_source` with `enabled: false`). '
    'Writes: one `POST /_bulk` per `search.index` event, `index` actions with `_id = document_id`, `version = document version`, `version_type = external_gte` (409 = stale, skipped). '
    'Reads: `POST /cs-documents/_search` built by `build_search_body` (scoring `multi_match` + non-scoring `filter`, map filter as `post_filter`, highlight with U+E000/U+E001 markers, facets, `timeout: 3s`, `track_total_hits`); '
    '`GET /_cluster/health`, `GET /cs-documents/_count` and a `size: 0` terms aggregation for `/search/status`. '
    'Modes: `all` = `cross_fields` AND, `any` = `best_fields` OR, `phrase` = `phrase`, `fuzzy` = `best_fields` AND with `fuzziness: AUTO:5,9` on name fields only. '
    'Backfill source (Content, MongoDB): `find(backfill_filter(scope)).sort(_id)` in `content_service/reindex.py`.\n')
search='search_service/infrastructure/search/elasticsearch_documents.py'
source=(root/'backend'/search).read_text(encoding='utf-8')
for node in ast.parse(source).body:
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ('text_query','scope_filters','build_search_body','bulk_payload','summarize_bulk'):
        chunks.append(f'### {search} — {node.name}\n\n```python\n{ast.get_source_segment(source,node)}\n```\n')
reindex='content_service/reindex.py'
source=(root/'backend'/reindex).read_text(encoding='utf-8')
for node in ast.parse(source).body:
    if isinstance(node,ast.FunctionDef) and node.name=='backfill_filter':
        chunks.append(f'### {reindex} — {node.name}\n\n```python\n{ast.get_source_segment(source,node)}\n```\n')
chunks.append('## Ingestion MongoDB queries\n\n'
    'The Ingestion database owns `replay_jobs`, `replay_batches` and `replay_control`. '
    'Job progress and batch staging share a transaction. Each staged batch carries the outbox state and a reference '
    'to the immutable source snapshot. Dispatch claims a batch before publishing and persists the broker confirmation. '
    'See [MongoDB runtime](mongo-runtime.md) for the failure and retry rules.\n')
filename = 'ingestion_service/infrastructure/database/replay_store.py'
source = (root / 'backend' / filename).read_text(encoding='utf-8')
store = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == 'MongoReplayStore')
queries = {'initialize', '_transaction', '_lock_job_creation', 'create_job', 'get_job', 'list_jobs', 'change_job',
           'cancel_job', 'purge_jobs', 'produce', '_fail_dispatch', 'dispatch', 'complete'}
for method in store.body:
    if isinstance(method, ast.AsyncFunctionDef) and method.name in queries:
        code = ast.get_source_segment(source, method)
        chunks.append(f'### {filename} — {method.name}\n\n```python\n{code}\n```\n')
path.write_text('\n'.join(chunks) + '\n' + footer, encoding='utf-8')
