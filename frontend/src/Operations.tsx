import {useEffect, useState} from 'react';
import {OperatorSignIn, useOperator} from './OperatorAccess';
import {ClusterStatus} from './ClusterStatus';

type Log = {at: string; service: string; level: string; logger: string; message: string};
type Recent = {at: string; q: string; status: string; total: number | null; cache_hit: boolean; elapsed_ms: number};
const levels = ['ERROR', 'WARNING', 'INFO', 'DEBUG'];
const services: Record<string, string> = {
  content_api: 'API корпусу', content_worker: 'Воркер корпусу', content_dispatcher: 'Диспетчер корпусу', content_reader: 'Фоновий читач',
  ingestion_api: 'API імпорту', ingestion_worker: 'Воркер імпорту', search_api: 'API пошуку', search_worker: 'Індексатор',
};
const statusLabel: Record<string, string> = {found: 'Знайдено', empty: 'Пусто', error: 'Помилка', degraded: 'Частково доступно'};
const maxLogRows = 200;
const liveLabel = {connecting: 'Підключення…', stream: 'Наживо (SSE)', polling: 'Опитування кожні 2 с'};
const time = (at: string) => new Date(at).toLocaleTimeString('uk-UA');

export function Operations() {
  const {token, setToken} = useOperator();
  const [service, setService] = useState('');
  const [level, setLevel] = useState('');
  const [query, setQuery] = useState('');
  const [applied, setApplied] = useState('');
  const [selected, setSelected] = useState('content_api');
  const [setting, setSetting] = useState('INFO');
  const [configured, setConfigured] = useState<Record<string, string>>({});
  const [logs, setLogs] = useState<Log[]>([]);
  const [recent, setRecent] = useState<Recent[]>([]);
  const [logError, setLogError] = useState('');
  const [recentError, setRecentError] = useState('');
  const [live, setLive] = useState<'connecting' | 'stream' | 'polling'>('connecting');
  const [notice, setNotice] = useState('');

  // Live logs: Server-Sent Events over fetch (EventSource cannot send the Authorization header).
  // A broken stream falls back to polling every 2 s and tries the stream again after 10 s.
  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    const params = new URLSearchParams();
    if (service) params.set('service', service);
    if (level) params.set('level', level);
    if (applied) params.set('q', applied);
    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let polling = false;
    setLogs([]); setLive('connecting');

    async function poll() {
      try {
        const response = await fetch(`/api/v1/logs?${params}`, {signal: controller.signal, headers: {Authorization: 'Bearer ' + token}});
        if (!response.ok) throw new Error(response.status === 401 ? 'Перевірте токен оператора.' : 'Сервіс тимчасово недоступний.');
        const result = await response.json();
        if (controller.signal.aborted || !polling) return;
        setLogs(result.items); setConfigured(result.levels); setLogError('');
      } catch (error) {
        if (controller.signal.aborted) return;
        setLogError((error as Error).message);
      }
      if (polling) pollTimer = setTimeout(poll, 2000);
    }

    function fallBack(message: string) {
      if (controller.signal.aborted) return;
      setLive('polling');
      if (message) setLogError(message);
      if (!polling) {polling = true; void poll();}
      clearTimeout(retryTimer);
      retryTimer = setTimeout(() => void stream(), 10000);
    }

    async function stream() {
      try {
        const response = await fetch(`/api/v1/logs/stream?${params}`, {signal: controller.signal,
          headers: {Authorization: 'Bearer ' + token, Accept: 'text/event-stream'}});
        if (response.status === 401) {fallBack('Перевірте токен оператора.'); return;}
        if (!response.ok || !response.body) throw new Error('stream unavailable');
        polling = false; clearTimeout(pollTimer);
        setLive('stream'); setLogError('');
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = '';
        let first = true;
        for (;;) {
          const {value, done} = await reader.read();
          if (done) break;
          buffer += value;
          let boundary;
          while ((boundary = buffer.indexOf('\n\n')) >= 0) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            let event = 'message';
            const data: string[] = [];
            for (const line of frame.split('\n')) {
              if (line.startsWith('event:')) event = line.slice(6).trim();
              else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
            }
            if (!data.length) continue;
            const payload = JSON.parse(data.join('\n'));
            if (event === 'levels') setConfigured(payload.levels);
            else {
              if (first) {first = false; setLogs([]);}
              setLogs(previous => [payload as Log, ...previous].slice(0, maxLogRows));
            }
          }
        }
        fallBack('');
      } catch {
        fallBack('');
      }
    }

    void stream();
    return () => {controller.abort(); clearTimeout(pollTimer); clearTimeout(retryTimer);};
  }, [token, service, level, applied]);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch('/api/v1/search/recent', {signal: controller.signal, headers: {Authorization: 'Bearer ' + token}});
        if (!response.ok) throw new Error(response.status === 401 ? 'Перевірте токен оператора.' : 'Сервіс тимчасово недоступний.');
        const result = await response.json();
        if (controller.signal.aborted) return;
        setRecent(result.items); setRecentError('');
      } catch (error) {
        if (controller.signal.aborted) return;
        setRecentError((error as Error).message);
      }
      timer = setTimeout(poll, 2000);
    }
    void poll();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [token]);

  async function saveLevel() {
    setNotice('');
    try {
      const response = await fetch(`/api/v1/logs/${selected}/level`, {method: 'PATCH',
        headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: JSON.stringify({level: setting})});
      if (response.status === 503) throw new Error('Не вдалося записати налаштування журналу. Перевірте доступ до файлів і повторіть спробу.');
      if (!response.ok) throw new Error('Не вдалося змінити рівень. Перевірте токен і підключення.');
      setConfigured(previous => ({...previous, [selected]: setting}));
      setNotice(`${services[selected]} · ${setting}. Рівень застосовується автоматично.`);
    } catch (error) {setNotice((error as Error).message);}
  }

  if (!token) return <><ClusterStatus /><section className="panel"><div className="panel-title"><h2>Доступ оператора</h2><span className="pill">ОПЕРАТОР</span></div><OperatorSignIn /></section></>;
  return <>
    <ClusterStatus />
    <section className="panel" aria-label="Живі логи">
      <div className="panel-title"><h2>Живі логи</h2>
        <span className={`live-badge ${live}`} role="status" aria-live="polite">{liveLabel[live]}</span>
        <button onClick={() => setToken('')}>Вийти</button></div>
      <form className="operator-controls" onSubmit={event => {event.preventDefault(); setApplied(query.trim());}}>
        <label>Сервіс<select value={service} onChange={event => setService(event.target.value)}>
          <option value="">Усі сервіси</option>{Object.entries(services).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select></label>
        <label>Рівень запису (і вище)<select value={level} onChange={event => setLevel(event.target.value)}>
          <option value="">Усі рівні</option>
          {levels.map(value => <option key={value} value={value}>{value === 'ERROR' ? value : `${value} і вище`}</option>)}
        </select></label>
        <label>Текст повідомлення<input value={query} maxLength={120} onChange={event => setQuery(event.target.value)} /></label>
        <button type="submit">Знайти</button>
      </form>
      <div className="operator-controls log-settings">
        <label>Налаштувати сервіс<select value={selected} onChange={event => {setSelected(event.target.value); setSetting(configured[event.target.value] ?? 'INFO');}}>
          {Object.entries(services).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select></label>
        <label>Новий рівень<select value={setting} onChange={event => setSetting(event.target.value)}>
          {levels.map(value => <option key={value}>{value}</option>)}
        </select></label>
        <button type="button" onClick={() => void saveLevel()}>Застосувати рівень</button>
        {configured[selected] && <small>Поточний рівень {configured[selected]}</small>}
      </div>
      {notice && <p className="hint" role="status">{notice}</p>}
      {logError ? <p role="alert" className="error">{logError}</p> : logs.length ? <div className="table-wrap log-table"><table className="data-table">
        <thead><tr><th scope="col">Час</th><th scope="col">Сервіс</th><th scope="col">Рівень</th><th scope="col">Повідомлення</th></tr></thead>
        <tbody>{logs.map((row, index) => <tr key={`${row.at}-${row.service}-${index}`}>
          <td>{time(row.at)}</td><td>{services[row.service]}</td><td>{row.level}</td><td><pre>{row.message}</pre></td>
        </tr>)}</tbody>
      </table></div> : <p className="hint">Записів за цим фільтром поки немає.</p>}
    </section>
    <section className="panel" aria-label="Останні пошукові запити">
      <h2>Останні пошукові запити</h2>
      {recentError ? <p className="hint">{recentError}</p> : recent.length ? <div className="table-wrap recent-table"><table className="data-table">
        <thead><tr><th scope="col">Час</th><th scope="col">Запит</th><th scope="col">Стан</th><th scope="col">Результати</th><th scope="col">Кеш</th><th scope="col">Час, мс</th></tr></thead>
        <tbody>{recent.map((row, index) => <tr key={`${row.at}-${index}`}><td>{time(row.at)}</td><th scope="row">{row.q || 'Лише фільтри'}</th>
          <td>{statusLabel[row.status] ?? row.status}</td><td>{row.total ?? '—'}</td><td>{row.cache_hit ? 'З кешу' : 'З рушія'}</td><td>{row.elapsed_ms}</td></tr>)}</tbody>
      </table></div> : <p className="hint">Пошукових запитів поки немає.</p>}
    </section>
  </>;
}
