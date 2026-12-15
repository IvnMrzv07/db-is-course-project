import {useEffect, useRef, useState} from 'react';

type Counters = {query: number; insert: number; update: number; delete: number; getmore: number; command: number};
type Member = {address: string; role: string; healthy: boolean; lag_seconds: number | null; ping_ms?: number | null;
  opcounters?: Counters | null};
type Rates = Record<string, {query: number; insert: number}>;
type Group = {id: string; hosts?: string[]; members: Member[]; available: boolean; status: 'ok' | 'degraded';
  replica_set?: boolean; database_primary?: boolean; documents_estimate?: number | null};
type Cluster = {topology: 'sharded' | 'replica_set' | 'single'; status: 'ok' | 'degraded'; available: boolean;
  replica_set?: string; members?: Member[]; shards: Group[]; config_servers?: Group[]; sampled_at: string};

const POLL_MS = 2500;
const topologyName = {sharded: 'Шардований кластер (mongos)', replica_set: 'Набір реплік', single: 'Окремий вузол'};
const fmt = (value: number) => new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 1}).format(value);
const lag = (member: Member) => member.role === 'PRIMARY' ? '—' : member.lag_seconds === null ? 'н/д' : `${fmt(member.lag_seconds)} с`;

const perSecond = (value: number | undefined) => value === undefined ? '…' : fmt(value);

function Metric({name, value, rate, title}: {name: string; value: string; rate?: string; title?: string}) {
  return <span className="node-metric" title={title}><span>{name}</span><strong>{value}</strong>{rate !== undefined && <small>{rate}/с</small>}</span>;
}

function Members({members, rates}: {members: Member[]; rates: Rates}) {
  if (!members.length) return <p className="hint">Роутер ще не бачить членів цього набору.</p>;
  const counterHint = 'serverStatus.opcounters: усього з запуску вузла та за секунду між двома опитуваннями';
  return <ul className="cluster-members">{members.map(member => {
    const role = member.role.toLowerCase();
    const ping = member.ping_ms !== null && member.ping_ms !== undefined ? `${fmt(member.ping_ms)} мс` : '—';
    return <li key={member.address} className={'cluster-node role-' + role}>
      <div className="node-head">
        <span className="role-dot" aria-hidden="true"/><code>{member.address}</code>
        <strong className={'role-badge ' + role}>{member.role}</strong>
      </div>
      <div className="node-metrics">
        <Metric name="lag" value={lag(member)}/>
        <Metric name="ping" value={ping}/>
        {member.opcounters && <>
          <Metric name="query" value={fmt(member.opcounters.query)} rate={perSecond(rates[member.address]?.query)} title={counterHint}/>
          <Metric name="insert" value={fmt(member.opcounters.insert)} rate={perSecond(rates[member.address]?.insert)} title={counterHint}/>
        </>}
      </div>
    </li>;
  })}</ul>;
}

function GroupCard({group, kind, rates}: {group: Group; kind: string; rates: Rates}) {
  return <article className={'cluster-card ' + group.status}>
    <div className="cluster-card-title"><span>{kind}</span><h3>{group.id}</h3>
      <span className={'status-pill ' + (group.available ? group.status : 'down')}>{!group.available ? 'НЕДОСТУПНИЙ' : group.status === 'ok' ? 'OK' : 'DEGRADED'}</span></div>
    {/* Fixed-height description row, so every card's node list starts on the same line. */}
    <div className="cluster-card-meta">
      {group.documents_estimate !== undefined && group.documents_estimate !== null
        ? <small className="hint">≈ {fmt(group.documents_estimate)} документів</small>
        : <small className="hint">{kind === 'CONFIG SERVERS' ? 'Метадані кластера: шарди, чанки, балансування' : `${group.members.length} вузл(и) у наборі реплік`}</small>}
      <small className="hint">{group.database_primary ? 'Первинний шард бази content (outbox, лічильники)' : kind === 'CONFIG SERVERS' ? 'Документів корпусу не зберігає' : 'Частина колекції source_documents'}</small>
    </div>
    <Members members={group.members} rates={rates}/>
  </article>;
}

export function ClusterStatus() {
  const [cluster, setCluster] = useState<Cluster | null>(null);
  const [error, setError] = useState('');
  const [rates, setRates] = useState<Rates>({});
  const previous = useRef<{at: number; counters: Record<string, Counters>} | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch('/api/v1/cluster/status', {signal: abort.signal});
        if (!response.ok) throw new Error(response.status === 503 ? 'База даних недоступна: роутер або первинний вузол не відповідає.' : 'Сервіс тимчасово недоступний.');
        const next: Cluster = await response.json();
        const members = [...(next.members ?? []), ...next.shards.flatMap(group => group.members),
          ...(next.config_servers ?? []).flatMap(group => group.members)];
        const counters: Record<string, Counters> = {};
        for (const member of members) if (member.opcounters) counters[member.address] = member.opcounters;
        const at = Date.parse(next.sampled_at);
        const before = previous.current;
        if (before && at > before.at) {
          const seconds = (at - before.at) / 1000;
          const computed: Rates = {};
          for (const [address, value] of Object.entries(counters)) {
            const old = before.counters[address];
            // A restarted member starts its counters from zero again.
            if (old && value.query >= old.query && value.insert >= old.insert)
              computed[address] = {query: (value.query - old.query) / seconds, insert: (value.insert - old.insert) / seconds};
          }
          setRates(computed);
        }
        previous.current = {at, counters};
        setCluster(next); setError('');
      } catch (e) {
        if (abort.signal.aborted) return;
        setError((e as Error).message || 'Немає зв’язку із сервером.');
      }
      if (!abort.signal.aborted) timer = setTimeout(poll, POLL_MS);
    }
    void poll();
    return () => {abort.abort(); clearTimeout(timer);};
  }, []);

  const degraded = !!cluster && (cluster.status === 'degraded' || !cluster.available);
  return <section className="panel cluster" aria-label="Стан кластера">
    <div className="panel-title"><h2>Стан кластера</h2>
      <span className={'status-pill ' + (error ? 'down' : degraded ? 'degraded' : 'ok')}>
        {error ? 'НЕМАЄ ДАНИХ' : cluster ? topologyName[cluster.topology] : 'ЗАВАНТАЖЕННЯ…'}</span></div>
    {error && <div className="error" role="alert">{error}{cluster && ' Показано останній відомий стан.'}</div>}
    {cluster && degraded && <div className="notice warn" role="status"><strong>Кластер працює в режимі degraded.</strong>{' '}
      {cluster.available ? 'Запис можливий, але частина вузлів недоступна або ще синхронізується.' : 'Принаймні один шард або набір реплік не має PRIMARY: запис тимчасово неможливий, імпорт повторить пакети після відновлення.'}</div>}
    {cluster && <>
      {cluster.topology === 'replica_set' && <div className="cluster-grid">
        <GroupCard kind="REPLICA SET" rates={rates} group={{id: cluster.replica_set ?? 'rs', members: cluster.members ?? [], available: cluster.available, status: cluster.status}}/></div>}
      {cluster.topology === 'single' && <p className="hint">Окремий вузол без реплікації: {cluster.available ? 'приймає запис.' : 'не приймає запис.'}</p>}
      {cluster.topology === 'sharded' && <div className="cluster-grid">
        {cluster.shards.map(shard => <GroupCard key={shard.id} kind={shard.replica_set ? 'ШАРД · REPLICA SET' : 'ШАРД'} group={shard} rates={rates}/>)}
        {(cluster.config_servers ?? []).map(group => <GroupCard key={group.id} kind="CONFIG SERVERS" group={group} rates={rates}/>)}
      </div>}
      <p className="hint">Оновлено {new Date(cluster.sampled_at).toLocaleTimeString('uk-UA')} · Опитування кожні {POLL_MS / 1000} с.
        {cluster.topology === 'sharded' && ' Відставання реплік шардів роутер не повідомляє (н/д); для набору реплік його рахує replSetGetStatus.'}
        {' '}Лічильники query/insert — <code>serverStatus.opcounters</code> кожного вузла: читання з <code>secondaryPreferred</code> ростуть на SECONDARY, вставки імпорту — на PRIMARY.</p>
    </>}
  </section>;
}
