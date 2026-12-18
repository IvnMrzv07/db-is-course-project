import {useEffect, useState} from 'react';
import {playerLink} from './PlayerProfiles';

type Metric = 'top_players' | 'top_teams' | 'map_pool';
type Row = Record<string, string | number | null>;
type Result = {matched_documents: number; rows: Row[]};
type LoadedStatistics = {query: string} & ({data: Result; error?: never} | {data?: never; error: string});
type Column = {field: string; label: string; percent?: boolean};
type TopMetric = 'top_players' | 'top_teams';

/** Показники, за якими сервер сортує списки, і показник, до якого застосовується мінімум. */
const ranking: Record<TopMetric, {fields: Record<string, string>; minimum: string; minimumHint: string}> = {
  top_players: {fields: {kills: 'Вбивства', deaths: 'Смерті', assists: 'Асисти', documents: 'Записи'},
    minimum: 'Мінімум карт', minimumHint: 'Лише гравці, що мають щонайменше стільки записів (карт або серій).'},
  top_teams: {fields: {series: 'Серії', wins: 'Перемоги', losses: 'Поразки'},
    minimum: 'Мінімум серій', minimumHint: 'Лише команди, що зіграли щонайменше стільки серій.'},
};
const isTop = (metric: Metric): metric is TopMetric => metric in ranking;

const views: Record<Metric, {
  label: string;
  name: string;
  id: string;
  idField?: string;
  description: string;
  columns: Column[];
}> = {
  top_players: {
    label: 'Гравці', name: 'Гравець', id: 'player_id', idField: 'player_id',
    description: '20 гравців за сумою вбивств. Для рейтингу використовуються записи з відомим ID гравця.',
    columns: [
      {field: 'documents', label: 'Записи'}, {field: 'kills', label: 'Вбивства'},
      {field: 'deaths', label: 'Смерті'}, {field: 'assists', label: 'Асисти'},
      {field: 'kd', label: 'K/D'}, {field: 'avg_adr', label: 'Сер. ADR'}, {field: 'avg_kast', label: 'Сер. KAST, %'},
    ],
  },
  top_teams: {
    label: 'Команди', name: 'Команда', id: 'team_key',
    description: '20 команд за кількістю серій. Записи об’єднано за назвою команди. Частка перемог враховує серії з відомим результатом.',
    columns: [
      {field: 'series', label: 'Серії'}, {field: 'wins', label: 'Перемоги'},
      {field: 'losses', label: 'Поразки'}, {field: 'draws', label: 'Нічиї'},
      {field: 'unknown_results', label: 'Без результату'}, {field: 'win_share', label: 'Частка перемог', percent: true},
    ],
  },
  map_pool: {
    label: 'Карти', name: 'Карта', id: 'map_name',
    description: 'Карти за кількістю ігор. Середня кількість раундів і різниця в рахунку враховують карти з відомим рахунком.',
    columns: [
      {field: 'maps', label: 'Зіграно'}, {field: 'share', label: 'Частка карт', percent: true},
      {field: 'avg_rounds', label: 'Сер. раундів'}, {field: 'avg_margin', label: 'Сер. різниця в рахунку'},
    ],
  },
};

const number = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 2});
const percent = new Intl.NumberFormat('uk-UA', {style: 'percent', maximumFractionDigits: 1});

function displayValue(value: Row[string], isPercent?: boolean) {
  if (value == null) return '—';
  return typeof value === 'number' ? (isPercent ? percent : number).format(value) : value;
}

async function loadStatistics(query: string, signal: AbortSignal): Promise<Result> {
  const response = await fetch(`/api/v1/distributed/map-reduce?${query}`, {signal});
  if (!response.ok) throw new Error('Сервіс статистики тимчасово недоступний. Спробуйте повторити запит.');
  const data: Result | null = await response.json().catch(() => null);
  if (!Array.isArray(data?.rows) || typeof data.matched_documents !== 'number') {
    throw new Error('Сервер повернув некоректну відповідь.');
  }
  return data;
}

export function Statistics() {
  const [metric, setMetric] = useState<Metric>('top_players');
  const [scope, setScope] = useState('kaggle-cs');
  const [playerType, setPlayerType] = useState('map');
  const [sortBy, setSortBy] = useState<Record<TopMetric, string>>({top_players: 'kills', top_teams: 'series'});
  const [order, setOrder] = useState('desc');
  const [limit, setLimit] = useState(20);
  const [minDraft, setMinDraft] = useState('');
  const [minimum, setMinimum] = useState(0);
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<LoadedStatistics | null>(null);
  const view = views[metric];
  const params = new URLSearchParams({metric, corpus_scope: scope, engine: 'aggregate', explain: 'false'});
  if (metric === 'top_players') params.set('document_type', playerType);
  if (isTop(metric)) {
    params.set('sort_by', sortBy[metric]);
    params.set('order', order);
    params.set('limit', String(limit));
    if (minimum > 0) params.set('min_maps', String(minimum));
  }
  const query = params.toString();
  // Поріг застосовується після паузи в наборі, щоб не надсилати запит на кожну цифру.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const value = Math.max(0, Math.min(100000, Math.floor(Number(minDraft) || 0)));
      setMinimum(value);
    }, 400);
    return () => window.clearTimeout(timer);
  }, [minDraft]);
  const current = result?.query === query ? result : null;

  function selectMetric(next: Metric) {
    if (next === metric) return;
    setResult(null);
    setMetric(next);
  }

  useEffect(() => {
    const abort = new AbortController();
    loadStatistics(query, abort.signal)
      .then(data => {
        if (!abort.signal.aborted) setResult({query, data});
      })
      .catch(error => {
        if (!abort.signal.aborted) {
          const message = error instanceof TypeError ? 'Немає зв’язку із сервером. Перевірте підключення.' : error.message;
          setResult({query, error: message});
        }
      });
    return () => abort.abort();
  }, [query, retry]);

  return <section className="panel match-statistics" aria-label={`${view.label} — статистика`}>
    <div className="stats-controls">
      <div className="stats-sections" role="group" aria-label="Розділ статистики">
        {(Object.entries(views) as [Metric, typeof view][]).map(([key, section]) => (
          <button key={key} type="button" aria-pressed={metric === key} onClick={() => selectMetric(key)}>
            {section.label}
          </button>
        ))}
      </div>
      <div className="stats-filter">
        <label htmlFor="statistics-corpus">Корпус</label>
        <select id="statistics-corpus" value={scope} onChange={event => {setResult(null); setScope(event.target.value);}}>
          <option value="kaggle-cs">Реальні матчі · Kaggle</option>
          <option value="synthetic-cs">Синтетичні матчі · SDV</option>
        </select>
      </div>
      {metric === 'top_players' && <div className="stats-filter">
        <label htmlFor="statistics-player-type">Записи гравців</label>
        <select id="statistics-player-type" value={playerType} onChange={event => {setResult(null); setPlayerType(event.target.value);}}>
          <option value="map">Окремі карти</option>
          <option value="series">Підсумки серій</option>
        </select>
      </div>}
      {isTop(metric) && <>
        <div className="stats-filter">
          <label htmlFor="statistics-sort">Сортувати за</label>
          <select id="statistics-sort" value={sortBy[metric]} onChange={event => setSortBy({...sortBy, [metric]: event.target.value})}>
            {Object.entries(ranking[metric].fields).map(([field, label]) => <option key={field} value={field}>{label}</option>)}
          </select>
        </div>
        <div className="stats-filter">
          <label htmlFor="statistics-order">Порядок</label>
          <select id="statistics-order" value={order} onChange={event => setOrder(event.target.value)}>
            <option value="desc">Від більшого до меншого</option>
            <option value="asc">Від меншого до більшого</option>
          </select>
        </div>
        <div className="stats-filter">
          <label htmlFor="statistics-minimum">{ranking[metric].minimum}</label>
          <input id="statistics-minimum" type="number" min={0} max={100000} step={1} inputMode="numeric" placeholder="0"
            title={ranking[metric].minimumHint} value={minDraft} onChange={event => setMinDraft(event.target.value)}/>
        </div>
        <div className="stats-filter">
          <label htmlFor="statistics-limit">Показати</label>
          <select id="statistics-limit" value={limit} onChange={event => setLimit(Number(event.target.value))}>
            {[20, 50, 100].map(value => <option key={value} value={value}>{value} рядків</option>)}
          </select>
        </div>
      </>}
      {metric === 'top_players' && <a className="player-directory-link" href="#players">Каталог гравців ↗</a>}
    </div>

    <p className="hint stats-description">{isTop(metric)
      ? `До ${limit} ${metric === 'top_players' ? 'гравців' : 'команд'}: ${ranking[metric].fields[sortBy[metric]].toLowerCase()}, ${order === 'desc' ? 'від більшого до меншого' : 'від меншого до більшого'}${minimum > 0 ? `, ${ranking[metric].minimum.toLowerCase()} ${minimum}` : ''}. ${metric === 'top_players' ? 'Для рейтингу використовуються записи з відомим ID гравця.' : 'Записи об’єднано за назвою команди.'}`
      : view.description}</p>
    <div className="results-heading" aria-live="polite">
      <strong>{view.label}</strong>
      {current?.data && <span>{number.format(current.data.matched_documents)} вхідних документів · рядків {number.format(current.data.rows.length)}</span>}
    </div>
    {!current && <div className="dist-loading" role="status">
      <span className="spinner" aria-hidden="true"/>Завантаження статистики…
    </div>}
    {current?.error && <div className="error" role="alert">
      {current.error} <button type="button" onClick={() => {setResult(null); setRetry(value => value + 1);}}>Повторити</button>
    </div>}
    {current?.data && (current.data.rows.length === 0
      ? <div className="empty"><h3>Немає даних для цього розділу</h3><p>{minimum > 0 ? 'Жоден запис не досягає порогу. Зменште мінімум.' : 'Оберіть інший корпус або завантажте записи на сторінці імпорту.'}</p></div>
      : <div className="table-wrap"><table className="data-table">
        <caption className="sr-only">{view.label} · {scope === 'kaggle-cs' ? 'Реальні матчі' : 'Синтетичні матчі'}</caption>
        <thead><tr><th scope="col">{view.name}</th>{view.columns.map(column => (
          <th key={column.field} className="num" scope="col">{column.label}</th>
        ))}</tr></thead>
        <tbody>{current.data.rows.map(row => (
          <tr key={String(row[view.id] ?? row.name ?? 'unknown')}>
            <th scope="row">{metric === 'top_players' && scope === 'kaggle-cs' && row.player_id != null
              ? <a href={playerLink(String(row.player_id))}>{row.name ?? 'Без імені'}</a>
              : metric === 'map_pool' ? row.map_name ?? 'Без назви' : row.name ?? 'Без імені'}
              {view.idField && row[view.idField] != null && <small className="muted block">ID {row[view.idField]}</small>}
            </th>
            {view.columns.map(column => (
              <td key={column.field} className="num">{displayValue(row[column.field], column.percent)}</td>
            ))}
          </tr>
        ))}</tbody>
      </table></div>)}
  </section>;
}
