import {useEffect, useRef, useState, type MouseEvent} from 'react';
import {useOperator} from './OperatorAccess';

type Point = {at: number; value: number};
const WIDTH = 320, HEIGHT = 64, PAD = 4;
const WINDOW_MS = 5 * 60_000;
const POLL_MS = 2000;
const fmt = (value: number, digits = 1) => new Intl.NumberFormat('uk-UA', {maximumFractionDigits: digits}).format(value);
const clock = (at: number) => new Date(at).toLocaleTimeString('uk-UA');

/** One series over the last minutes: 2px line, light area, crosshair + value on hover. */
export function Sparkline({label, unit, points}: {label: string; unit: string; points: Point[]}) {
  const [hover, setHover] = useState<number | null>(null);
  const now = points.length ? points[points.length - 1].at : Date.now();
  const start = now - WINDOW_MS;
  const max = Math.max(1, ...points.map(p => p.value));
  const x = (at: number) => PAD + (Math.max(at, start) - start) / WINDOW_MS * (WIDTH - 2 * PAD);
  const y = (value: number) => HEIGHT - PAD - value / max * (HEIGHT - 2 * PAD);
  const line = points.map(p => `${x(p.at).toFixed(1)},${y(p.value).toFixed(1)}`).join(' ');
  const area = points.length > 1 ? `M${x(points[0].at)},${HEIGHT - PAD} L${line.replaceAll(' ', ' L')} L${x(now)},${HEIGHT - PAD} Z` : '';
  const last = points[points.length - 1];
  const shown = hover !== null ? points[hover] : last;
  function move(event: MouseEvent<SVGRectElement>) {
    if (!points.length) return;
    const box = event.currentTarget.getBoundingClientRect();
    const at = start + (event.clientX - box.left) / box.width * WINDOW_MS;
    let best = 0;
    points.forEach((p, i) => {if (Math.abs(p.at - at) < Math.abs(points[best].at - at)) best = i;});
    setHover(best);
  }
  return <figure className="sparkline">
    <figcaption><span>{label}</span>
      <strong>{shown ? fmt(shown.value) : '—'} <em>{unit}</em></strong>
      <small>{shown ? (hover !== null ? clock(shown.at) : 'Зараз') : 'Очікування даних'} · Макс. {fmt(max)}</small></figcaption>
    <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" preserveAspectRatio="none"
      aria-label={`${label}: ${points.length} вимірів за 5 хвилин, останнє ${last ? fmt(last.value) : 'немає'} ${unit}, максимум ${fmt(max)}`}>
      <line className="baseline" x1={PAD} x2={WIDTH - PAD} y1={HEIGHT - PAD} y2={HEIGHT - PAD}/>
      {area && <path className="area" d={area}/>}
      {points.length > 1 && <polyline className="line" points={line}/>}
      {last && hover === null && <circle className="marker" cx={x(last.at)} cy={y(last.value)} r={3}/>}
      {hover !== null && points[hover] && <>
        <line className="crosshair" x1={x(points[hover].at)} x2={x(points[hover].at)} y1={PAD} y2={HEIGHT - PAD}/>
        <circle className="marker" cx={x(points[hover].at)} cy={y(points[hover].value)} r={4}/></>}
      <rect className="hit" x={0} y={0} width={WIDTH} height={HEIGHT} onMouseMove={move} onMouseLeave={() => setHover(null)}/>
    </svg>
  </figure>;
}

type Series = {write: Point[]; reads: Point[]; backlog: Point[]};

/** Live trends on the import/monitoring page: durable writes/s, shadow reads/s and replay backlog (last 5 min). */
export function LiveTrends() {
  const {token} = useOperator();
  const [series, setSeries] = useState<Series>({write: [], reads: [], backlog: []});
  const [error, setError] = useState('');
  const tokenRef = useRef(token);
  tokenRef.current = token;
  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const json = async (path: string, headers?: HeadersInit) => {
      const response = await fetch('/api/v1' + path, {signal: abort.signal, headers});
      if (!response.ok) throw new Error(String(response.status));
      return response.json();
    };
    async function poll() {
      const at = Date.now();
      const auth = tokenRef.current;
      const [stats, reads, jobs] = await Promise.allSettled([
        json('/corpus/statistics'), json('/read-load'),
        auth ? json('/replays?page=1', {Authorization: 'Bearer ' + auth}) : Promise.reject(new Error('token'))]);
      if (abort.signal.aborted) return;
      const keep = (list: Point[], value: number | null) =>
        value === null ? list : [...list.filter(p => p.at >= at - WINDOW_MS), {at, value}];
      setSeries(previous => ({
        write: keep(previous.write, stats.status === 'fulfilled' ? Number(stats.value.durable_documents_per_second) || 0 : null),
        reads: keep(previous.reads, reads.status === 'fulfilled' ? Number(reads.value.current?.reads_per_sec ?? 0) : null),
        backlog: keep(previous.backlog, jobs.status === 'fulfilled'
          ? (jobs.value.items as {status: string; backlog: number}[]).filter(j => j.status === 'running' || j.status === 'paused')
              .reduce((sum, j) => sum + (j.backlog || 0), 0) : null),
      }));
      setError(stats.status === 'rejected' && reads.status === 'rejected' ? 'Немає зв’язку із сервером; графіки призупинено.' : '');
      timer = setTimeout(poll, POLL_MS);
    }
    void poll();
    return () => {abort.abort(); clearTimeout(timer);};
  }, []);
  return <section className="panel live-trends" aria-label="Динаміка в реальному часі">
    <div className="panel-title"><h2>Динаміка за останні 5 хвилин</h2><span className="pill">ОНОВЛЕННЯ КОЖНІ 2 С</span></div>
    {error && <div className="error" role="alert">{error}</div>}
    <div className="sparklines">
      <Sparkline label="Швидкість запису" unit="док/с" points={series.write}/>
      <Sparkline label="Фонові читання" unit="чит/с" points={series.reads}/>
      {token ? <Sparkline label="Backlog імпорту" unit="док." points={series.backlog}/>
        : <figure className="sparkline muted-figure"><figcaption><span>Backlog імпорту</span>
          <small>Потрібен токен оператора (форма «Керування імпортом» вище).</small></figcaption></figure>}
    </div>
  </section>;
}
