// This runs on a direct connection to the seeded first member, including before election.
const replicaName = 'rs0';
const hosts = ['mongo:27017', 'mongo2:27017', 'mongo3:27017'];
let config;

try {
    config = db.adminCommand({replSetGetConfig: 1}).config;
} catch (error) {
    if (Number(error.code) !== 94) { // NotYetInitialized
        throw error;
    }
    const result = rs.initiate({
        _id: replicaName,
        members: hosts.map((host, _id) => ({_id, host, priority: 1, votes: 1})),
    });
    if (Number(result.ok) !== 1) {
        throw new Error(`Unable to initialize the replica set: ${tojson(result)}`);
    }
}

if (config && (config._id !== replicaName || config.members.length !== hosts.length ||
    !config.members.every(member => hosts.includes(member.host) && Number(member.votes) === 1 &&
        Number(member.priority) > 0 && !member.arbiterOnly && !member.hidden))) {
    throw new Error('The existing replica set configuration differs from cs-replicated. Use its dedicated volumes.');
}

const deadline = Date.now() + 180_000;
while (Date.now() < deadline) {
    const status = rs.status();
    const primary = status.members.filter(member => member.stateStr === 'PRIMARY' && Number(member.health) === 1);
    const secondaries = status.members.filter(member => member.stateStr === 'SECONDARY' && Number(member.health) === 1);
    if (primary.length === 1 && secondaries.length === 2) {
        printjson({replicaSet: status.set, primary: primary[0].name, secondaries: secondaries.map(member => member.name)});
        quit(0);
    }
    sleep(1000);
}

throw new Error('Timed out waiting for an elected primary and two healthy secondaries in rs0.');
