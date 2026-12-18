"""Archive the application databases and per-shard ledgers and restore into an empty Compose test project."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


DATABASES = ('content', 'ingestion')
WRITERS = {'content_api', 'content_worker', 'content_dispatcher', 'content_reader', 'ingestion_api', 'ingestion_worker'}
INVENTORY = """
const result = {};
for (const name of ['content', 'ingestion']) {
    const store = db.getSiblingDB(name), counts = {};
    for (const name of store.getCollectionNames()) counts[name] = store.getCollection(name).countDocuments({});
    result[name] = counts;
}
print(JSON.stringify(result));
"""
DRAINED = """
const content = db.getSiblingDB('content'), ingestion = db.getSiblingDB('ingestion');
const busy = content.outbox.countDocuments({sent:false}) + ingestion.replay_jobs.countDocuments({status:'running'})
    + ingestion.replay_batches.countDocuments({status:'pending'});
const jobs = ingestion.replay_jobs.find({status:'paused'}, {produced:1,checkpoint:1}).toArray();
quit(busy || jobs.some(job => job.produced !== job.checkpoint) ? 41 : 0);
"""


def checksum(path: Path) -> str:
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


class Project:
    def __init__(self, args):
        self.base = ['docker', 'compose', '--project-name', args.project, '--env-file', args.env_file]
        for file in args.file:
            self.base += ['-f', file]
        self.mongo = [*self.base, 'exec', '-T', args.mongo_service]
        services = subprocess.check_output([*self.base, 'config', '--services'], text=True).splitlines()
        self.nodes = dict.fromkeys(DATABASES, self.mongo)
        if 'replay' in services:
            self.nodes['ingestion'] = [*self.base, 'exec', '-T', 'replay']
            for n in (1, 2, 3):
                if f'shard{n}a' in services:
                    self.nodes[f'content_shard{n}_rs'] = self.mongo
                elif f'shard{n}' in services:
                    self.nodes[f'content_shard{n}RS'] = self.mongo

    def check_writers(self, *, verify_queues: bool = False):
        running = subprocess.check_output([*self.base, 'ps', '--services', '--filter', 'status=running'], text=True).splitlines()
        if WRITERS.intersection(running):
            raise RuntimeError('Stop the API and workers after draining the isolated project')
        if verify_queues and 'rabbitmq' in running:
            listing = subprocess.check_output([*self.base, 'exec', '-T', 'rabbitmq', 'su-exec', 'rabbitmq',
                                                'rabbitmqctl', '-q', 'list_queues', 'name', 'messages'], text=True)
            for line in listing.splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[0].startswith(('corpus.store', 'corpus.completed', 'search.index')) and int(fields[1]):
                    raise RuntimeError(f'Queue {fields[0]} still has messages')

    def inventory(self) -> dict:
        result = {}
        for name, node in self.nodes.items():
            command = INVENTORY.replace("['content', 'ingestion']", json.dumps([name]))
            output = subprocess.check_output([*node, 'mongosh', '--quiet', '--eval', command], text=True)
            result.update(json.loads(output.splitlines()[-1]))
        return result

    def ensure_drained(self):
        for name, node in self.nodes.items():
            if name == 'ingestion':
                check = DRAINED.replace('content.outbox.countDocuments({sent:false}) + ', '')
            else:
                check = "quit(db.getSiblingDB('" + name + "').outbox.countDocuments({sent:false}) ? 41 : 0)"
            subprocess.run([*node, 'mongosh', '--quiet', '--eval', check], check=True)


def backup(project: Project, target: Path) -> dict:
    project.check_writers(verify_queues=True)
    project.ensure_drained()
    target.mkdir(parents=True, exist_ok=False)
    manifest = {'collections': project.inventory(), 'archives': {}}
    for database in project.nodes:
        archive = target / f'{database}.archive.gz'
        with archive.open('wb') as output:
            subprocess.run([*project.nodes[database], 'mongodump', '--quiet', '--db', database, '--archive', '--gzip'],
                           stdout=output, check=True)
        manifest['archives'][archive.name] = {'bytes': archive.stat().st_size, 'sha256': checksum(archive)}
    (target / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return manifest


def restore(project: Project, source: Path) -> dict:
    project.check_writers()
    before = project.inventory()
    if any(count for database in before.values() for count in database.values()):
        raise RuntimeError('Restore requires an empty target project')
    manifest = json.loads((source / 'manifest.json').read_text(encoding='utf-8'))
    archives = {database: source / f'{database}.archive.gz' for database in manifest['collections']}
    if not archives.keys() <= project.nodes.keys():
        raise RuntimeError('Restore requires the same shard topology')
    for archive in archives.values():
        if checksum(archive) != manifest['archives'][archive.name]['sha256']:
            raise RuntimeError(f'Checksum mismatch for {archive.name}')
    for database, archive in archives.items():
        with archive.open('rb') as input_file:
            subprocess.run([*project.nodes[database], 'mongorestore', '--quiet', '--archive', '--gzip', '--stopOnError',
                            '--nsInclude', f'{database}.*'], stdin=input_file, check=True)
    after = project.inventory()
    expected = manifest['collections']
    if any(after[database].get(collection, 0) != count for database, collections in expected.items()
           for collection, count in collections.items()):
        raise RuntimeError('Restored collection counts differ from the archive inventory')
    return {'restored': after, 'archive_inventory': expected, 'verified': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--file', action='append', default=[])
    parser.add_argument('--env-file', default='.env')
    parser.add_argument('--mongo-service', choices=('mongo', 'mongos'), default='mongo')
    parser.add_argument('action', choices=('backup', 'restore'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    project = Project(args)
    action = backup if args.action == 'backup' else restore
    print(json.dumps(action(project, args.directory), indent=2))


if __name__ == '__main__':
    main()
