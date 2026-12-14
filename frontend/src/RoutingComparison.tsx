import {useEffect, useRef, useState} from 'react';

type Plan = {stage: string | null; shards: number; shard_names: string[]; returned: number | null;
  keys_examined: number | null; docs_examined: number | null; time_ms: number | null;
  per_shard: {shard: string; stage: string | null; returned: number | null; keys_examined: number | null; docs_examined: number | null}[]};
type Side = {filter: string; p50_ms: number; p95_ms: number; min_ms: number; max_ms: number; mean_ms: number; plan: Plan};
type Result = {status: 'ok' | 'empty'; samples: number; shards: number; consistent?: boolean; mismatches?: number;
  point: Side | null; scatter: Side | null; ratio_p50?: number | null; ratio_p95?: number | null};

const fmt = (value: number | null | undefined, digits = 2) => value === null || value === undefined ? '—'
  : new Intl.NumberFormat('uk-UA', {maximumFractionDigits: digits}).format(value);
const SAMPLES = [20, 50, 100, 200];
const REPEAT_MS = 10_000;

function Bars({result}: {result: Result}) {
  const rows = [
    {key: 'point', label: '1 шард (за ключем шардування)', side: result.point!},
    {key: 'scatter', label: `${result.shards} шарди (scatter-gather)`, side: result.scatter!},
  ];
  const max = Math.max(...rows.map(row => row.side.p95_ms), 0.01);
  return <div className="routing-bars" role="table" aria-label="Затримка p50 і p95, мс">
    {(['p50_ms', 'p95_ms'] as const).map(metric => <div key={metric} className="routing-group" role="rowgroup">
      <div className="routing-metric">{metric === 'p50_ms' ? 'p50' : 'p95'}</div>
      {rows.map(row => <div key={row.key} className={'routing-row ' + row.key} role="row">
        <span role="rowheader">{row.label}</span>
        <span className="routing-track" role="cell" title={`${row.label}: ${fmt(row.side[metric])} мс`}>
          <span className="routing-fill" style={{width: `${Math.max(1, row.side[metric] / max * 100)}%`}}/></span>
        <strong role="cell">{fmt(row.side[metric])} мс</strong>
      </div>)}
    </div>)}
  </div>;
}

function PlanCard({title, side}: {title: string; side: Side}) {
  return <div className="routing-plan">
    <h4>{title}</h4>
    <code>{side.filter}</code>
    <dl>
      <dt>Етап mongos</dt><dd><strong>{side.plan.stage ?? '—'}</strong></dd>
      <dt>Шардів у запиті</dt><dd>{side.plan.shards} ({side.plan.shard_names.join(', ')})</dd>
      <dt>Ключів / документів переглянуто</dt><dd>{fmt(side.plan.keys_examined, 0)} / {fmt(side.plan.docs_examined, 0)}</dd>
      <dt>Повернуто</dt><dd>{fmt(side.plan.returned, 0)}</dd>
      <dt>Мін / сер. / макс.</dt><dd>{fmt(side.min_ms)} / {fmt(side.mean_ms)} / {fmt(side.max_ms)} мс</dd>
    </dl>
    {side.plan.per_shard.length > 1 && <ul className="routing-shards">{side.plan.per_shard.map(shard =>
      <li key={shard.shard}>{shard.shard}: {shard.stage ?? '—'}, ключів {fmt(shard.keys_examined, 0)}, повернув {fmt(shard.returned, 0)}</li>)}</ul>}
  </div>;
}

/** Live comparison: the same documents read by `_id` (one shard) and without the shard key (every shard). */
export function RoutingComparison() {
  const [samples, setSamples] = useState(50);
  const [repeat, setRepeat] = useState(false);
  const [run, setRun] = useState(0);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    if (!run) return;
    const abort = new AbortController();
    setLoading(true);
    fetch(`/api/v1/distributed/routing-comparison?samples=${samples}`, {signal: abort.signal})
      .then(async response => {
        if (!response.ok) throw new Error(response.status === 503 ? 'База даних недоступна або запит перевищив ліміт часу.' : 'Сервіс тимчасово недоступний.');
        setResult(await response.json()); setError('');
      })
      .catch(e => {if (!abort.signal.aborted) setError(e instanceof TypeError ? 'Немає зв’язку із сервером.' : (e as Error).message);})
      .finally(() => {
        if (abort.signal.aborted) return;
        setLoading(false);
        if (repeat) timer.current = setTimeout(() => setRun(value => value + 1), REPEAT_MS);
      });
    return () => {abort.abort(); clearTimeout(timer.current);};
  }, [run]); // eslint-disable-line react-hooks/exhaustive-deps

  return <section className="panel routing" aria-label="1 шард проти N шардів">
    <div className="panel-title"><h2>1 шард проти N шардів</h2><span className="pill">ЖИВЕ ПОРІВНЯННЯ · EXPLAIN</span></div>
    <p className="hint">Ті самі випадкові документи читаються двічі: за <code>_id</code> (хешований ключ шардування — <code>mongos</code> надсилає запит лише на шард-власник) і за індексованим полем без ключа (<code>mongos</code> опитує всі шарди та зливає відповіді). Порядок двох читань чергується, щоб кеш не давав переваги одній стороні.</p>
    <div className="routing-controls">
      <label>Вибірка<select value={samples} onChange={event => setSamples(Number(event.target.value))}>
        {SAMPLES.map(value => <option key={value} value={value}>{value} документів</option>)}</select></label>
      <label className="check"><span>Повторювати</span><span className="check-row">
        <input type="checkbox" checked={repeat} onChange={event => {setRepeat(event.target.checked); if (!event.target.checked) clearTimeout(timer.current);}}/> Кожні 10 с</span></label>
      <button className="primary" type="button" disabled={loading} onClick={() => {clearTimeout(timer.current); setRun(value => value + 1);}}>
        {loading ? 'Вимірювання…' : 'Порівняти ↗'}</button>
    </div>
    {error && <div className="error" role="alert">{error}</div>}
    {!result && !loading && !error && <p className="hint">Натисніть «Порівняти», щоб виміряти затримки на живому кластері.</p>}
    {result?.status === 'empty' && <div className="empty"><h3>Пусто</h3><p>У корпусі ще немає документів для вибірки.</p></div>}
    {result?.status === 'ok' && result.point && result.scatter && <div className={loading ? 'routing-result stale' : 'routing-result'}>
      <div className="results-heading" aria-live="polite">
        <span>{result.samples} документів · {result.shards} шард(и) · scatter-gather повільніший у {fmt(result.ratio_p50 ?? null)}× за p50 і {fmt(result.ratio_p95 ?? null)}× за p95</span>
        <small>{result.consistent ? 'Обидва читання повернули ті самі документи' : `Розбіжностей: ${result.mismatches}`}</small>
      </div>
      <Bars result={result}/>
      <div className="routing-plans">
        <PlanCard title="Точковий запит" side={result.point}/>
        <PlanCard title="Scatter-gather" side={result.scatter}/>
      </div>
    </div>}
  </section>;
}
