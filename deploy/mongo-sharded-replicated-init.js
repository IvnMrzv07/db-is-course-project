// Idempotent initialisation of deploy/docker-compose.sharded-replicated.yml.
// Run with `mongosh --nodb --quiet --file`: every node is reached through its own direct connection.
//   cfg-rs     config server replica set (cfg1, cfg2, cfg3)
//   shard1-rs  shard replica set (shard1a, shard1b, shard1c)
//   shard2-rs  shard replica set (shard2a, shard2b, shard2c)
//   shard3-rs  shard replica set (shard3a, shard3b, shard3c)
// Re-running on initialised volumes only checks the configuration and waits for PRIMARY + 2 SECONDARY; a shard
// that is not yet in the cluster (shard3-rs on a stand created with two shards) is added and the balancer
// then moves its share of the chunks.
const TIMEOUT_MS = 240_000;
const CHUNK_SIZE_MB = Number(process.env.CHUNK_SIZE_MB || 128);
const REPLICA_SETS = [
    {id: 'cfg-rs', configsvr: true, hosts: ['cfg1:27019', 'cfg2:27019', 'cfg3:27019']},
    {id: 'shard1-rs', configsvr: false, hosts: ['shard1a:27018', 'shard1b:27018', 'shard1c:27018']},
    {id: 'shard2-rs', configsvr: false, hosts: ['shard2a:27018', 'shard2b:27018', 'shard2c:27018']},
    {id: 'shard3-rs', configsvr: false, hosts: ['shard3a:27018', 'shard3b:27018', 'shard3c:27018']},
];
const INITIAL_CHUNKS = Number(process.env.INITIAL_CHUNKS || 4 * (REPLICA_SETS.length - 1));

function admin(host) {
    return new Mongo(`mongodb://${host}/?directConnection=true&serverSelectionTimeoutMS=2000`).getDB('admin');
}

function waitFor(description, check) {
    const deadline = Date.now() + TIMEOUT_MS;
    let last;
    while (Date.now() < deadline) {
        try {
            const result = check();
            if (result) return result;
        } catch (error) {
            last = error;
        }
        sleep(1000);
    }
    throw new Error(`Timed out waiting for ${description}${last ? ': ' + last.message : ''}`);
}

function initiate(set) {
    for (const host of set.hosts) waitFor(`${host} to answer ping`, () => admin(host).runCommand({ping: 1}).ok === 1);
    const seed = admin(set.hosts[0]);
    let config = null;
    try {
        config = seed.adminCommand({replSetGetConfig: 1}).config;
    } catch (error) {
        if (Number(error.code) !== 94) throw error; // NotYetInitialized
    }
    if (!config) {
        const result = seed.runCommand({replSetInitiate: {
            _id: set.id, configsvr: set.configsvr,
            members: set.hosts.map((host, _id) => ({_id, host, priority: _id === 0 ? 2 : 1})),
        }});
        if (Number(result.ok) !== 1) throw new Error(`Unable to initiate ${set.id}: ${tojson(result)}`);
        print(`${set.id} initiated`);
    } else if (config._id !== set.id || config.members.length !== set.hosts.length ||
        !config.members.every(member => set.hosts.includes(member.host))) {
        throw new Error(`${set.id}: the existing configuration differs; use the stand's own volumes.`);
    } else {
        print(`${set.id} already initiated`);
    }
    const status = waitFor(`${set.id}: one PRIMARY and two SECONDARY`, () => {
        const state = seed.adminCommand({replSetGetStatus: 1});
        const count = name => state.members.filter(m => m.stateStr === name && Number(m.health) === 1).length;
        return count('PRIMARY') === 1 && count('SECONDARY') === set.hosts.length - 1 ? state : null;
    });
    printjson({replicaSet: set.id, members: status.members.map(m => `${m.name} ${m.stateStr}`)});
}

REPLICA_SETS.forEach(initiate);

const router = waitFor('mongos', () => {
    const db = new Mongo('mongodb://mongos:27017/?serverSelectionTimeoutMS=2000').getDB('admin');
    return db.runCommand({ping: 1}).ok === 1 ? db : null;
});
const existing = router.adminCommand({listShards: 1}).shards.map(shard => shard._id);
for (const set of REPLICA_SETS.filter(set => !set.configsvr)) {
    if (!existing.includes(set.id)) printjson(router.adminCommand({addShard: `${set.id}/${set.hosts.join(',')}`, name: set.id}));
}
// The pre-split spreads data; the chunk size only decides when the balancer starts migrations.
router.getSiblingDB('config').settings.updateOne({_id: 'chunksize'}, {$set: {value: CHUNK_SIZE_MB}}, {upsert: true});
router.adminCommand({enableSharding: 'content'});
if (!router.getSiblingDB('config').collections.findOne({_id: 'content.source_documents'})) {
    router.getSiblingDB('content').source_documents.createIndex({_id: 'hashed'});
    // Hashed key on an empty collection: chunks are pre-split and spread over every shard before any insert.
    printjson(router.adminCommand({shardCollection: 'content.source_documents', key: {_id: 'hashed'},
        numInitialChunks: INITIAL_CHUNKS}));
} else {
    print('content.source_documents already sharded');
}
router.adminCommand({balancerStart: 1});

// A shard added later (shard3-rs on a stand created with two shards) gets no data from the balancer: MongoDB 7
// merges the chunks of each shard and balances by data size, only above 3 x chunk size. When some shard owns no
// chunk, the hashed key space is cut into one equal range per shard and each range is moved to its shard; the
// assignment of ranges to shards is the permutation that moves the least of the key space. Idempotent: it does
// nothing once every shard owns a chunk.
const NAMESPACE = 'content.source_documents';
const SHARD_IDS = REPLICA_SETS.filter(set => !set.configsvr).map(set => set.id);
const LOW = -(2n ** 63n), HIGH = 2n ** 63n;
const bound = key => {
    const value = key._id;
    if (value instanceof MinKey || (value && value._bsontype === 'MinKey')) return LOW;
    if (value instanceof MaxKey || (value && value._bsontype === 'MaxKey')) return HIGH;
    return BigInt(value.toString());
};
const chunks = () => router.getSiblingDB('config').chunks.aggregate([
    {$lookup: {from: 'collections', localField: 'uuid', foreignField: 'uuid', as: 'c'}},
    {$match: {'c._id': NAMESPACE}}, {$sort: {min: 1}}]).toArray();
const owners = new Set(chunks().map(chunk => chunk.shard));
if (SHARD_IDS.some(id => !owners.has(id))) {
    const count = BigInt(SHARD_IDS.length);
    const edges = [...Array(SHARD_IDS.length + 1).keys()].map(i => LOW + (HIGH - LOW) * BigInt(i) / count);
    const current = chunks().map(chunk => ({lo: bound(chunk.min), hi: bound(chunk.max), shard: chunk.shard}));
    const overlap = (lo, hi, shard) => current.filter(c => c.shard === shard)
        .reduce((sum, c) => sum + ((c.hi < hi ? c.hi : hi) > (c.lo > lo ? c.lo : lo) ? (c.hi < hi ? c.hi : hi) - (c.lo > lo ? c.lo : lo) : 0n), 0n);
    const permutations = list => list.length <= 1 ? [list] :
        list.flatMap((item, i) => permutations([...list.slice(0, i), ...list.slice(i + 1)]).map(rest => [item, ...rest]));
    const kept = order => order.reduce((sum, shard, i) => sum + overlap(edges[i], edges[i + 1], shard), 0n);
    const order = permutations(SHARD_IDS).reduce((best, candidate) => kept(candidate) > kept(best) ? candidate : best);
    const key = value => ({_id: value === LOW ? MinKey() : value === HIGH ? MaxKey() : NumberLong(value.toString())});
    for (const edge of edges.slice(1, -1)) {
        const result = router.adminCommand({split: NAMESPACE, middle: key(edge)});
        if (Number(result.ok) !== 1 && !/already|is a boundary key/i.test(result.errmsg || '')) printjson(result);
    }
    for (const chunk of chunks()) {
        const lo = bound(chunk.min);
        const target = order[edges.findIndex((edge, i) => i < order.length && lo >= edge && lo < edges[i + 1])];
        if (target && target !== chunk.shard) {
            printjson({moveRange: [lo.toString(), bound(chunk.max).toString()], from: chunk.shard, to: target});
            const result = router.adminCommand({moveRange: NAMESPACE, min: chunk.min, max: chunk.max, toShard: target});
            if (Number(result.ok) !== 1) throw new Error(`moveRange to ${target} failed: ${tojson(result)}`);
        }
    }
}
printjson(router.getSiblingDB('config').chunks.aggregate([
    {$lookup: {from: 'collections', localField: 'uuid', foreignField: 'uuid', as: 'c'}},
    {$match: {'c._id': 'content.source_documents'}},
    {$group: {_id: '$shard', chunks: {$sum: 1}}}, {$sort: {_id: 1}}]).toArray());

// Keep transactional receipts and outbox on the same shard as each routed sub-batch.
for (const shard of router.adminCommand({listShards:1}).shards) {
    const name = 'content_' + shard._id.replaceAll('-', '_');
    if (!router.getSiblingDB('config').databases.findOne({_id:name})) {
        if (!router.adminCommand({enableSharding:name, primaryShard:shard._id}).ok) throw new Error(name);
    }
    if (router.getSiblingDB('config').databases.findOne({_id:name}).primary !== shard._id) throw new Error(name);
}
