import {useEffect, useState} from 'react';
import {useOperator} from './OperatorAccess';

type Sample = {at: string; reads_per_sec: number; repeat_ratio: number; errors: number; retries?: number; p50_ms: number | null;
  p95_ms: number | null; target_rate: number; read_preference?: {mode: string; max_staleness_seconds: number}};
type Status = {target_rate: number; max_rate: number; max_repeat_ratio: number; reader_running: boolean;
  current: Sample | null; history: Sample[]};

const MAX = 2000;
const POLL_MS = 1000;
const fmt = (value: number, digits = 1) => new Intl.NumberFormat('uk-UA', {maximumFractionDigits: digits}).format(value);
const ms = (value: number | null | undefined) => value === null || value === undefined ? '—' : `${fmt(value, 1)} мс`;
const valid = (value: number) => Number.isInteger(value) && value >= 0 && value <= MAX;

export function ShadowRead() {
  const {token} = useOperator();
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<number | null>(null);
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch('/api/v1/read-load', {signal: abort.signal});
        if (!response.ok) throw new Error(response.status === 503 ? 'База даних недоступна.' : 'Сервіс тимчасово недоступний.');
        setStatus(await response.json()); setError('');
      } catch (e) {
        if (abort.signal.aborted) return;
        setError((e as Error).message || 'Немає зв’язку із сервером.');
      }
      if (!abort.signal.aborted) timer = setTimeout(poll, POLL_MS);
    }
    void poll();
    return () => {abort.abort(); clearTimeout(timer);};
  }, []);

  const value = draft ?? status?.target_rate ?? 0;
  async function apply(rate: number) {
    setBusy(true); setNotice('');
    try {
      const response = await fetch('/api/v1/read-load', {method: 'PATCH',
        headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: JSON.stringify({target_rate: rate})});
      if (!response.ok) throw new Error(response.status === 401 ? 'Перевірте токен оператора.' :
        response.status === 422 ? `Темп читання — ціле число від 0 до ${fmt(MAX, 0)} читань/с.` : 'Не вдалося змінити темп.');
      setStatus(previous => previous && {...previous, target_rate: rate}); setDraft(null);
      setNotice(rate === 0 ? 'Фонове читання зупинено.' : `Новий темп ${fmt(rate, 0)} читань/с застосовується протягом секунди.`);
    } catch (e) {setNotice((e as Error).message);} finally {setBusy(false);}
  }

  const current = status?.current;
  const limit = status?.max_repeat_ratio ?? .2;
  return <section className="panel" aria-label="Фонове читання">
    <div className="panel-title"><h2>Фонове читання (Shadow Read)</h2>
      <span className={'status-pill ' + (error ? 'down' : status?.reader_running ? 'ok' : 'degraded')}>
        {error ? 'НЕМАЄ ДАНИХ' : !status ? 'ЗАВАНТАЖЕННЯ…' : status.reader_running ? 'ЧИТАЧ ПРАЦЮЄ' : 'ЧИТАЧ НЕ ЗВІТУЄ'}</span></div>
    <p className="hint">Фоновий процес <code>content_reader</code> читає корпус із заданим темпом: точкові читання за <code>_id</code>,
      списки з фільтрами та статистику гравців і команд. Повтори ключів обмежено {fmt(limit * 100, 0)}%. Читання йдуть на SECONDARY
      (<code>secondaryPreferred</code>), запис імпорту — на PRIMARY; розподіл видно в лічильниках «Стану кластера» на сторінці «Журнал».</p>
    {error && <div className="error" role="alert">{error}</div>}
    <form className="read-load-controls" onSubmit={e => {e.preventDefault(); if (valid(value)) void apply(value);}}>
      <label className="rate-slider">Цільовий темп читання, читань/с
        <input type="range" min={0} max={MAX} step={10} value={value} disabled={!token}
               aria-valuetext={`${value} читань/с`} onChange={e => setDraft(Number(e.target.value))}/></label>
      <label>Точне значення<input type="number" min={0} max={MAX} step={1} value={Number.isNaN(value) ? '' : value} disabled={!token}
               onChange={e => setDraft(e.target.value === '' ? NaN : Number(e.target.value))}/></label>
      <button className="primary" type="submit" disabled={!token || busy || !valid(value)}>Застосувати</button>
      <button type="button" disabled={!token || busy} onClick={() => void apply(0)}>■ Зупинити</button>
    </form>
    {!token && <p className="hint">Змінювати темп може лише оператор: увійдіть токеном у блоці керування імпортом вище.</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    <div className="read-load-stats" aria-live="polite">
      <div><span>ЧИТАНЬ/С</span><strong>{current ? fmt(current.reads_per_sec) : '—'}</strong><small>Ціль {fmt(status?.target_rate ?? 0, 0)}</small></div>
      <div><span>ЧАСТКА ПОВТОРІВ</span><strong className={current && current.repeat_ratio > limit ? 'over' : ''}>
        {current ? `${fmt(current.repeat_ratio * 100)}%` : '—'}</strong><small>Межа ≤ {fmt(limit * 100, 0)}%</small></div>
      <div><span>ЗАТРИМКА P50</span><strong>{ms(current?.p50_ms)}</strong><small>Медіана за секунду</small></div>
      <div><span>ЗАТРИМКА P95</span><strong>{ms(current?.p95_ms)}</strong><small>{current ? `Помилок ${fmt(current.errors, 0)} · повторних спроб ${fmt(current.retries ?? 0, 0)}` : 'Немає вимірювань'}</small></div>
    </div>
    {current?.read_preference && <p className="hint">Маршрутизація читань: <code>{current.read_preference.mode}</code>
      {current.read_preference.max_staleness_seconds > 0 ? `, maxStalenessSeconds=${current.read_preference.max_staleness_seconds}` : ''}.</p>}
    {status && !status.reader_running && !error && <p className="hint">Немає свіжих вимірювань: сервіс <code>content_reader</code> не запущено
      або він ще не встиг звітувати.</p>}
  </section>;
}
