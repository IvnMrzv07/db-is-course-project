// Run on the first machine after all three database services start.
const hosts = [1, 2, 3].map(i => process.env[`MONGO_HOST_${i}`]);
const mode = process.env.DEMO_MODE;
if (new Set(hosts).size !== 3 || hosts.some(host => !/^[a-z\d][a-z\d.-]*\.[a-z][a-z\d.-]*$/i.test(host))) {
    throw new Error('Set three distinct private DNS names, resolvable inside Docker');
}

function retry(action, label) {
    const deadline = Date.now() + 120000;
    let last;
    while (Date.now() < deadline) {
        try { return action(); } catch (error) { last = error; sleep(1000); }
    }
    throw new Error(`${label}: ${last}`);
}

function connect(address, direct = false) {
    const options = direct ? 'directConnection=true&' : '';
    return new Mongo(`mongodb://${address}/admin?${options}serverSelectionTimeoutMS=2500`).getDB('admin');
}

function initiate(name, addresses, configsvr = false) {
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
        const config = {_id: name, members: addresses.map((host, _id) => ({_id, host}))};
        if (configsvr) config.configsvr = true;
        const result = server.runCommand({replSetInitiate: config});
        if (!Number(result.ok)) throw new Error(tojson(result));
    } else if (existing._id !== name || addresses.length !== existing.members.length ||
               !existing.members.every(member => addresses.includes(member.host))) {
        throw new Error('Replica set already configured for different hosts');
    }
    retry(() => {
        const statuses = server.runCommand({replSetGetStatus: 1}).members;
        if (!statuses.some(member => member.stateStr === 'PRIMARY') ||
            !statuses.every(member => Number(member.health) === 1)) throw new Error('Waiting for healthy members');
    }, `${name} election`);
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
} else {
    throw new Error('DEMO_MODE must be replica or shard');
}
