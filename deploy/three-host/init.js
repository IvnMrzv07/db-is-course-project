// Run on the first machine after all three database services start.
const hosts = [1, 2, 3].map(i => process.env[`MONGO_HOST_${i}`]);
const mode = process.env.DEMO_MODE;
if (new Set(hosts).size !== 3 || hosts.some(host => !/^[a-z\d][a-z\d.-]*\.[a-z][a-z\d.-]*$/i.test(host))) {
    throw new Error('Set three distinct private DNS names, resolvable inside Docker');
}

function retry(action, label, timeoutMs = 120000) {
    const deadline = Date.now() + timeoutMs;
    let last;
    // `action` returns false while it should keep waiting: mongosh does not reliably catch an error thrown
    // inside the callback, so waiting is signalled by the return value and only real failures throw.
    while (Date.now() < deadline) {
        try {
            const value = action();
            if (value !== false) return value;
            last = 'still waiting';
        } catch (error) { last = error; }
        sleep(1000);
    }
    throw new Error(`${label}: ${last}`);
}

function connect(address, direct = false) {
    const options = direct ? 'directConnection=true&' : '';
    return new Mongo(`mongodb://${address}/admin?${options}serverSelectionTimeoutMS=2500`).getDB('admin');
}

// `preferred`: index of the member that should normally be PRIMARY (priority 2, the others 1).
function initiate(name, addresses, configsvr = false, preferred = undefined) {
    const server = retry(() => {
        const db = connect(addresses[0], true);
        db.runCommand({ping: 1});
        return db;
    }, `${name} ping`);
    let existing;
    try {
        existing = server.runCommand({replSetGetConfig: 1}).config;
    } catch (error) {
        if (Number(error.code) !== 94) throw error;
    }
    if (!existing) {
        const config = {_id: name, members: addresses.map((host, _id) =>
            preferred === undefined ? {_id, host} : {_id, host, priority: _id === preferred ? 2 : 1})};
        if (configsvr) config.configsvr = true;
        const result = server.runCommand({replSetInitiate: config});
        if (!Number(result.ok)) throw new Error(tojson(result));
    } else if (existing._id !== name || addresses.length !== existing.members.length ||
               !existing.members.every(member => addresses.includes(member.host))) {
        throw new Error('Replica set already configured for different hosts');
    }
    retry(() => {
        const statuses = server.runCommand({replSetGetStatus: 1}).members;
        return statuses.some(member => member.stateStr === 'PRIMARY') &&
            statuses.every(member => Number(member.health) === 1);
    }, `${name} election`, 240000); // fresh members on busy hosts may need over a minute
    printjson({replicaSet: name, addresses});
}

if (mode === 'replica') {
    initiate('demoRS', hosts.map(host => `${host}:27017`));
} else if (mode === 'shard') {
    initiate('cfgRS', [`${hosts[0]}:27019`], true);
    hosts.forEach((host, index) => initiate(`shard${index + 1}RS`, [`${host}:27018`]));
    const router = retry(() => {
        const db = connect(`${hosts[0]}:27017`);
        db.runCommand({listShards: 1});
        return db;
    }, 'mongos');
    let registered = router.runCommand({listShards: 1}).shards;
    hosts.forEach((host, index) => {
        const name = `shard${index + 1}RS`;
        const address = `${name}/${host}:27018`;
        const current = registered.find(shard => shard._id === name);
        if (current && current.host !== address) throw new Error(`${name} points to another host`);
        if (!current) router.runCommand({addShard: address, name});
    });
    const collection = 'content.source_documents';
    const current = router.getSiblingDB('config').collections.findOne({_id: collection});
    if (current && current.key._id !== 'hashed') throw new Error('Collection uses another shard key');
    if (!current) {
        router.getSiblingDB('content').source_documents.createIndex({_id: 'hashed'});
        router.runCommand({shardCollection: collection, key: {_id: 'hashed'}, numInitialChunks: 12});
    }
    printjson(router.runCommand({listShards: 1}));
} else if (mode === 'sharded-replicated') {
    // One member of every replica set on every host: any single host may fail and each set keeps 2 of 3 votes.
    const SHARD_PORTS = [27018, 27020, 27021];
    initiate('cfg-rs', hosts.map(host => `${host}:27019`), true, 0);
    SHARD_PORTS.forEach((port, index) =>
        initiate(`shard${index + 1}-rs`, hosts.map(host => `${host}:${port}`), false, index));
    const router = retry(() => {
        const db = connect(`${hosts[0]}:27017`);
        db.runCommand({listShards: 1});
        return db;
    }, 'mongos');
    const registered = router.runCommand({listShards: 1}).shards;
    SHARD_PORTS.forEach((port, index) => {
        const name = `shard${index + 1}-rs`;
        const members = hosts.map(host => `${host}:${port}`);
        const current = registered.find(shard => shard._id === name);
        if (current) {
            const known = current.host.split('/')[1].split(',');
            if (!members.every(member => known.includes(member))) throw new Error(`${name} points to other hosts`);
        } else {
            const result = router.runCommand({addShard: `${name}/${members.join(',')}`, name});
            if (!Number(result.ok)) throw new Error(tojson(result));
        }
    });
    router.runCommand({enableSharding: 'content'});
    const collection = 'content.source_documents';
    const current = router.getSiblingDB('config').collections.findOne({_id: collection});
    if (current && current.key._id !== 'hashed') throw new Error('Collection uses another shard key');
    if (!current) {
        router.getSiblingDB('content').source_documents.createIndex({_id: 'hashed'});
        // Empty collection with a hashed key: 12 chunks are pre-split and spread over the three shards.
        const result = router.runCommand({shardCollection: collection, key: {_id: 'hashed'}, numInitialChunks: 12});
        if (!Number(result.ok)) throw new Error(tojson(result));
    }
    const uuid = router.getSiblingDB('config').collections.findOne({_id: collection}).uuid;
    const owners = router.getSiblingDB('config').chunks.aggregate([
        {$match: {uuid}}, {$group: {_id: '$shard', chunks: {$sum: 1}}}, {$sort: {_id: 1}}]).toArray();
    if (owners.length !== SHARD_PORTS.length) throw new Error(`Chunks are not on every shard: ${tojson(owners)}`);
    printjson({shards: router.runCommand({listShards: 1}).shards.map(shard => shard.host), chunks: owners});
} else {
    throw new Error('DEMO_MODE must be replica, shard or sharded-replicated');
}
