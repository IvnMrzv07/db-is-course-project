import {useEffect, useState} from 'react';
import {OperatorSignIn, useOperator} from './OperatorAccess';

type Log = {at: string; service: string; level: string; logger: string; message: string};
type Recent = {at: string; q: string; status: string; total: number | null; cache_hit: boolean; elapsed_ms: number};
const levels = ['ERROR', 'WARNING', 'INFO', 'DEBUG'];
const services: Record<string, string> = {
  content_api: 'API корпусу', content_worker: 'Воркер корпусу', content_dispatcher: 'Диспетчер корпусу',
  ingestion_api: 'API імпорту', ingestion_worker: 'Воркер імпорту', search_api: 'API пошуку', search_worker: 'Індексатор',
};
const statusLabel: Record<string, string> = {found: 'Знайдено', empty: 'Порожньо', error: 'Помилка', degraded: 'Частково доступно'};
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
  const [errors, setErrors] = useState({logs: '', recent: ''});
  const [notice, setNotice] = useState('');

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      const params = new URLSearchParams();
      if (service) params.set('service', service);
      if (level) params.set('level', level);
      if (applied) params.set('q', applied);
      async function read(path: string) {
        const response = await fetch(path, {signal: controller.signal, headers: {Authorization: 'Bearer ' + token}});
        if (!response.ok) throw new Error(response.status === 401 ? 'Перевірте токен оператора.' : 'Сервіс тимчасово недоступний.');
        return response.json();
      }
      const [logResult, searchResult] = await Promise.allSettled([read(`/api/v1/logs?${params}`), read('/api/v1/search/recent')]);
      if (controller.signal.aborted) return;
      if (logResult.status === 'fulfilled') {setLogs(logResult.value.items); setConfigured(logResult.value.levels);}
      if (searchResult.status === 'fulfilled') setRecent(searchResult.value.items);
      setErrors({logs: logResult.status === 'rejected' ? logResult.reason.message : '',
        recent: searchResult.status === 'rejected' ? searchResult.reason.message : ''});
      timer = setTimeout(poll, 2000);
    }
    void poll();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [token, service, level, applied]);

  async function saveLevel() {
    setNotice('');
    try {
      const response = await fetch(`/api/v1/logs/${selected}/level`, {method: 'PATCH',
        headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: JSON.stringify({level: setting})});
      if (!response.ok) throw new Error('Не вдалося змінити рівень. Перевірте токен і підключення.');
      setConfigured(previous => ({...previous, [selected]: setting}));
      setNotice(`${services[selected]} · ${setting}. Рівень застосовується автоматично.`);
    } catch (error) {setNotice((error as Error).message);}
  }

  if (!token) return <section className="panel"><h2>Доступ оператора</h2><OperatorSignIn /></section>;
  return <>
    <section className="panel" aria-label="Живі логи">
      <div className="panel-title"><h2>Живі логи</h2><button onClick={() => setToken('')}>Вийти</button></div>
      <form className="operator-controls" onSubmit={event => {event.preventDefault(); setApplied(query.trim());}}>
        <label>Сервіс<select value={service} onChange={event => setService(event.target.value)}>
          <option value="">Усі сервіси</option>{Object.entries(services).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select></label>
        <label>Рівень запису<select value={level} onChange={event => setLevel(event.target.value)}>
          <option value="">Усі рівні</option>{levels.map(value => <option key={value}>{value}</option>)}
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
      {errors.logs ? <p role="alert" className="error">{errors.logs}</p> : logs.length ? <div className="table-wrap log-table"><table className="data-table">
        <thead><tr><th scope="col">Час</th><th scope="col">Сервіс</th><th scope="col">Рівень</th><th scope="col">Повідомлення</th></tr></thead>
        <tbody>{logs.map((row, index) => <tr key={`${row.at}-${row.service}-${index}`}>
          <td>{time(row.at)}</td><td>{services[row.service]}</td><td>{row.level}</td><td><pre>{row.message}</pre></td>
        </tr>)}</tbody>
      </table></div> : <p className="hint">Записів за цим фільтром поки немає.</p>}
    </section>
    <section className="panel" aria-label="Останні пошукові запити">
      <h2>Останні пошукові запити</h2>
      {errors.recent ? <p className="hint">{errors.recent}</p> : recent.length ? <div className="table-wrap recent-table"><table className="data-table">
        <thead><tr><th scope="col">Час</th><th scope="col">Запит</th><th scope="col">Стан</th><th scope="col">Результати</th><th scope="col">Кеш</th><th scope="col">Час, мс</th></tr></thead>
        <tbody>{recent.map((row, index) => <tr key={`${row.at}-${index}`}><td>{time(row.at)}</td><th scope="row">{row.q || 'Лише фільтри'}</th>
          <td>{statusLabel[row.status] ?? row.status}</td><td>{row.total ?? '—'}</td><td>{row.cache_hit ? 'З кешу' : 'З рушія'}</td><td>{row.elapsed_ms}</td></tr>)}</tbody>
      </table></div> : <p className="hint">Пошукових запитів поки немає.</p>}
    </section>
  </>;
}
