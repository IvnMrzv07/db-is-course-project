import {useEffect, useState, type FormEvent} from 'react';
import {playerLink} from './PlayerProfiles';

type SeriesView = {id: string; played_at: string | null; team1: string; team2: string; score1: number | null;
  score2: number | null; winner_team: string | null; best_of: number | null; match_id: string | null};
type TournamentItem = {name: string; series: number; maps: number; teams: number; first_played: string | null; last_played: string | null};
type Participant = {name: string; series: number; wins: number; losses: number; maps_won: number; maps_lost: number; win_share: number | null};
type Tournament = {name: string; first_played: string | null; last_played: string | null; series: number; maps: number;
  teams: number; champion: string | null; final: SeriesView | null; winners: string[]; participants: Participant[];
  map_pool: {map_name: string; maps: number; share: number | null; avg_rounds: number | null}[]; recent_series: SeriesView[]};
type Record_ = {played: number; wins: number; losses: number; win_share: number | null};
type Team = {name: string; first_played: string | null; last_played: string | null; series: Record_; maps: Record_;
  roster: {player_id: string; name: string}[]; core_players: {player_id: string; name: string; series: number}[];
  map_stats: {map_name: string; played: number; wins: number; losses: number; win_share: number | null}[];
  recent_series: {id: string; played_at: string | null; tournament: string | null; opponent: string; result: string; score: string | null}[];
  tournaments: {name: string; last_played: string | null}[];
  recommendations_available?: boolean;
  similar_teams: {name: string; maps: number; win_share: number | null; common_maps: string[]; distance: number; win_share_gap: number}[];
  minimum_maps: number};
type State<T> = {data: T} | {error: string} | null;

const number = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 2});
const percent = (value: number | null) => value === null ? '—' : new Intl.NumberFormat('uk-UA', {style: 'percent', maximumFractionDigits: 1}).format(value);
const signed = new Intl.NumberFormat('uk-UA', {style: 'percent', maximumFractionDigits: 1, signDisplay: 'exceptZero'});
const date = (value: string | null) => value ? value.slice(0, 10).split('-').reverse().join('.') : '—';
const RESULT: Record<string, string> = {win: 'Перемога', loss: 'Поразка', draw: 'Нічия', unknown: 'Невідомо'};
const playerName = (name: string) => name.split(' (')[0];

export const teamLink = (team: string) => `#teams?${new URLSearchParams({team})}`;
export const tournamentLink = (name: string) => `#tournaments?${new URLSearchParams({name})}`;

function useCorpus<T>(path: string, notFound: string) {
  const [state, setState] = useState<State<T>>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setState(null);
    fetch(`/api/v1/corpus/${path}`, {signal: controller.signal})
      .then(async response => {
        if (response.status === 404) throw new Error(notFound);
        if (!response.ok) throw new Error('Статистика тимчасово недоступна. Спробуйте повторити запит.');
        const data: T = await response.json();
        if (!controller.signal.aborted) setState({data});
      })
      .catch(error => {
        if (!controller.signal.aborted) setState({error: error instanceof TypeError ? 'Немає зв’язку із сервером.' : error.message});
      });
    return () => controller.abort();
  }, [path, attempt, notFound]);
  return {state, retry: () => setAttempt(value => value + 1)};
}

function useHashQuery() {
  const read = () => new URLSearchParams(location.hash.split('?')[1] ?? '');
  const [query, setQuery] = useState(read);
  useEffect(() => {
    const update = () => setQuery(read());
    addEventListener('hashchange', update);
    return () => removeEventListener('hashchange', update);
  }, []);
  return query;
}

function Loading({state, retry, label}: {state: State<unknown>; retry: () => void; label: string}) {
  if (!state) return <p role="status" className="dist-loading"><span className="spinner" aria-hidden="true"/>{label}</p>;
  if ('error' in state) return <div className="error" role="alert">{state.error} <button type="button" onClick={retry}>Повторити</button></div>;
  return null;
}

/** Share bar: the number is the label; the bar only shows magnitude (0–100 %). */
function ShareBar({value, label}: {value: number | null; label: string}) {
  return <span className="share-bar" title={label}><span style={{width: `${Math.round((value ?? 0) * 100)}%`}}/></span>;
}

function SearchForm({value, hash, placeholder, label}: {value: string; hash: string; placeholder: string; label: string}) {
  const [draft, setDraft] = useState(value);
  function submit(event: FormEvent) {
    event.preventDefault();
    location.hash = draft.trim() ? `${hash}?${new URLSearchParams({q: draft.trim()})}` : hash;
  }
  return <form className="player-filters" onSubmit={submit}>
    <label>{label}<input value={draft} onChange={event => setDraft(event.target.value)} maxLength={100} placeholder={placeholder}/></label>
    <button type="submit" className="primary">Знайти</button>
    {value && <a href={'#' + hash}>Скинути</a>}
  </form>;
}

function TournamentDirectory({q}: {q: string}) {
  const {state, retry} = useCorpus<{items: TournamentItem[]; total: number}>(`tournaments${q ? '?' + new URLSearchParams({q}) : ''}`, 'Турнірів не знайдено.');
  return <section className="panel match-statistics" aria-label="Турніри">
    <SearchForm value={q} hash="tournaments" label="Назва турніру" placeholder="Major, ESL Pro League…"/>
    <Loading state={state} retry={retry} label="Завантаження турнірів…"/>
    {state && 'data' in state && (state.data.items.length ? <>
      <div className="results-heading" aria-live="polite">Показано {number.format(state.data.items.length)} із {number.format(state.data.total)} турнірів · Спершу найновіші</div>
      <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Турнір</th><th scope="col">Дати</th><th scope="col" className="num">Команди</th><th scope="col" className="num">Серії</th><th scope="col" className="num">Карти</th></tr></thead>
        <tbody>{state.data.items.map(item => <tr key={item.name}>
          <th scope="row"><a href={tournamentLink(item.name)}>{item.name}</a></th>
          <td>{date(item.first_played)} – {date(item.last_played)}</td>
          <td className="num">{number.format(item.teams)}</td><td className="num">{number.format(item.series)}</td><td className="num">{number.format(item.maps)}</td>
        </tr>)}</tbody>
      </table></div>
    </> : <div className="empty"><p>У реальному корпусі немає турнірів, які відповідають запиту.</p></div>)}
  </section>;
}

function TournamentDetails({name}: {name: string}) {
  const {state, retry} = useCorpus<Tournament>(`tournaments/${encodeURIComponent(name)}`, 'Турнір не знайдено в завантаженому корпусі.');
  const t = state && 'data' in state ? state.data : null;
  return <section className="panel match-statistics entity-card" aria-label="Статистика турніру">
    <a href="#tournaments">← До списку турнірів</a>
    <Loading state={state} retry={retry} label="Завантаження турніру…"/>
    {t && <>
      <div className="player-profile-header"><h2>{t.name}</h2><small>{date(t.first_played)} – {date(t.last_played)}</small></div>
      <dl className="player-metrics">
        <div><dt>Переможець</dt><dd>{t.champion ? <a href={teamLink(t.champion)}>{t.champion}</a> : '—'}</dd></div>
        <div><dt>Команд</dt><dd>{number.format(t.teams)}</dd></div>
        <div><dt>Серій</dt><dd>{number.format(t.series)}</dd></div>
        <div><dt>Карт</dt><dd>{number.format(t.maps)}</dd></div>
      </dl>
      {t.final && <p className="hint">Переможець визначено за останньою зіграною серією ({date(t.final.played_at)}): {t.final.team1} {t.final.score1 ?? '?'}:{t.final.score2 ?? '?'} {t.final.team2}. Для групового етапу без фіналу це лише остання серія.</p>}
      <h3>Учасники</h3>
      <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Команда</th><th scope="col" className="num">Серії</th><th scope="col" className="num">Перемоги</th><th scope="col" className="num">Поразки</th><th scope="col" className="num">Карти (виграно:програно)</th><th scope="col" className="num">Частка перемог</th></tr></thead>
        <tbody>{t.participants.map(p => <tr key={p.name}>
          <th scope="row"><a href={teamLink(p.name)}>{p.name}</a></th>
          <td className="num">{p.series}</td><td className="num">{p.wins}</td><td className="num">{p.losses}</td>
          <td className="num">{p.maps_won}:{p.maps_lost}</td><td className="num">{percent(p.win_share)}</td>
        </tr>)}</tbody>
      </table></div>
      <h3>Пул карт</h3>
      {t.map_pool.length ? <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Карта</th><th scope="col" className="num">Зіграно</th><th scope="col">Частка</th><th scope="col" className="num">Сер. раундів</th></tr></thead>
        <tbody>{t.map_pool.map(m => <tr key={m.map_name}>
          <th scope="row">{m.map_name}</th><td className="num">{m.maps}</td>
          <td><span className="share-cell">{percent(m.share)}<ShareBar value={m.share} label={`${m.map_name}: ${percent(m.share)}`}/></span></td>
          <td className="num">{m.avg_rounds === null ? '—' : number.format(m.avg_rounds)}</td>
        </tr>)}</tbody>
      </table></div> : <p className="hint">Для цього турніру немає документів окремих карт.</p>}
      <h3>Останні серії</h3>
      <SeriesTable rows={t.recent_series}/>
    </>}
  </section>;
}

function SeriesTable({rows}: {rows: SeriesView[]}) {
  return <div className="table-wrap"><table className="data-table">
    <thead><tr><th scope="col">Дата</th><th scope="col">Команда 1</th><th scope="col" className="num">Рахунок</th><th scope="col">Команда 2</th><th scope="col">BO</th></tr></thead>
    <tbody>{rows.map(s => <tr key={s.id}>
      <td>{date(s.played_at)}</td>
      <td><a href={teamLink(s.team1)} className={s.winner_team === s.team1 ? 'winner' : ''}>{s.team1}</a></td>
      <td className="num">{s.score1 ?? '?'}:{s.score2 ?? '?'}</td>
      <td><a href={teamLink(s.team2)} className={s.winner_team === s.team2 ? 'winner' : ''}>{s.team2}</a></td>
      <td>{s.best_of ?? '—'}</td>
    </tr>)}</tbody>
  </table></div>;
}

export function Tournaments() {
  const query = useHashQuery();
  const name = query.get('name');
  return name ? <TournamentDetails key={name} name={name}/> : <TournamentDirectory key={query.get('q') ?? ''} q={query.get('q') ?? ''}/>;
}

function TeamDirectory({q}: {q: string}) {
  const {state, retry} = useCorpus<{items: {name: string; series: number; last_played: string | null}[]; total: number}>(
    `teams${q ? '?' + new URLSearchParams({q}) : ''}`, 'Команд не знайдено.');
  return <section className="panel match-statistics" aria-label="Команди">
    <SearchForm value={q} hash="teams" label="Назва команди" placeholder="Vitality, Natus Vincere…"/>
    <Loading state={state} retry={retry} label="Завантаження команд…"/>
    {state && 'data' in state && (state.data.items.length ? <>
      <div className="results-heading" aria-live="polite">Показано {number.format(state.data.items.length)} із {number.format(state.data.total)} команд · За кількістю серій</div>
      <div className="team-grid">{state.data.items.map(team => <a key={team.name} className="team-tile" href={teamLink(team.name)}>
        <strong>{team.name}</strong><span>{number.format(team.series)} серій · Остання {date(team.last_played)}</span></a>)}</div>
    </> : <div className="empty"><p>У реальному корпусі немає команд, які відповідають запиту.</p></div>)}
  </section>;
}

function TeamDetails({name}: {name: string}) {
  const {state, retry} = useCorpus<Team>(`teams/${encodeURIComponent(name)}`, 'Команду не знайдено в завантаженому корпусі.');
  const team = state && 'data' in state ? state.data : null;
  return <section className="panel match-statistics entity-card" aria-label="Картка команди">
    <a href="#teams">← До списку команд</a>
    <Loading state={state} retry={retry} label="Завантаження картки команди…"/>
    {team && <>
      <div className="player-profile-header"><h2>{team.name}</h2><small>{date(team.first_played)} – {date(team.last_played)}</small></div>
      <dl className="player-metrics">
        <div><dt>Серії (перемоги–поразки)</dt><dd>{team.series.wins}–{team.series.losses}</dd></div>
        <div><dt>Частка перемог у серіях</dt><dd>{percent(team.series.win_share)}</dd></div>
        <div><dt>Карти (перемоги–поразки)</dt><dd>{team.maps.wins}–{team.maps.losses}</dd></div>
        <div><dt>Частка перемог на картах</dt><dd>{percent(team.maps.win_share)}</dd></div>
      </dl>
      <h3>Склад</h3>
      {team.roster.length ? <>
        <p className="hint">Склад в останній серії. Нижче — гравці з найбільшою кількістю серій за команду.</p>
        <ul className="roster">{team.roster.map(p => <li key={p.player_id}><a href={playerLink(p.player_id)}>{playerName(p.name)}</a></li>)}</ul>
        <ul className="roster secondary">{team.core_players.map(p => <li key={p.player_id}><a href={playerLink(p.player_id)}>{playerName(p.name)}</a> <span className="muted">{p.series} сер.</span></li>)}</ul>
      </> : <p className="hint">У джерелі немає складу для серій цієї команди.</p>}
      <h3>Винрейт за картами</h3>
      {team.map_stats.length ? <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Карта</th><th scope="col" className="num">Зіграно</th><th scope="col" className="num">Перемоги–поразки</th><th scope="col">Частка перемог</th></tr></thead>
        <tbody>{team.map_stats.map(m => <tr key={m.map_name}>
          <th scope="row">{m.map_name}</th><td className="num">{m.played}</td><td className="num">{m.wins}–{m.losses}</td>
          <td><span className="share-cell">{percent(m.win_share)}<ShareBar value={m.win_share} label={`${m.map_name}: ${percent(m.win_share)}`}/></span></td>
        </tr>)}</tbody>
      </table></div> : <p className="hint">Немає документів окремих карт.</p>}
      <h3>Останні матчі</h3>
      <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Дата</th><th scope="col">Суперник</th><th scope="col" className="num">Рахунок</th><th scope="col">Результат</th><th scope="col">Турнір</th></tr></thead>
        <tbody>{team.recent_series.map(s => <tr key={s.id}>
          <td>{date(s.played_at)}</td><td><a href={teamLink(s.opponent)}>{s.opponent}</a></td>
          <td className="num">{s.score ?? '—'}</td><td><span className={'result ' + s.result}>{RESULT[s.result] ?? s.result}</span></td>
          <td>{s.tournament ? <a href={tournamentLink(s.tournament)}>{s.tournament}</a> : '—'}</td>
        </tr>)}</tbody>
      </table></div>
      <h3>Схожі команди</h3>
      {team.recommendations_available===false ? <p className="notice warn">Порівняння команд вимкнено або тимчасово недоступне.</p> : team.similar_teams.length ? <>
        <p className="hint">За часткою перемог на спільних картах (щонайменше 3 карти кожна) і за тим, як часто команда грає кожну карту. Менша відстань — схожіша команда; у дужках різниця частки перемог із {team.name}.</p>
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th scope="col">Команда</th><th scope="col" className="num">Карт</th><th scope="col" className="num">Частка перемог</th><th scope="col" className="num">Відстань</th><th scope="col">Спільні карти</th></tr></thead>
          <tbody>{team.similar_teams.map(s => <tr key={s.name}>
            <th scope="row"><a href={teamLink(s.name)}>{s.name}</a></th><td className="num">{s.maps}</td>
            <td className="num">{percent(s.win_share)} <span className="muted">({signed.format(s.win_share_gap)})</span></td>
            <td className="num">{number.format(s.distance)}</td><td>{s.common_maps.join(', ')}</td>
          </tr>)}</tbody>
        </table></div>
      </> : <p className="hint">Для порівняння потрібно щонайменше {team.minimum_maps} карт і зіставні дані інших команд.</p>}
      {team.tournaments.length > 0 && <><h3>Турніри</h3>
        <ul className="roster">{team.tournaments.map(t => <li key={t.name}><a href={tournamentLink(t.name)}>{t.name}</a></li>)}</ul></>}
    </>}
  </section>;
}

export function Teams() {
  const query = useHashQuery();
  const team = query.get('team');
  return team ? <TeamDetails key={team} name={team}/> : <TeamDirectory key={query.get('q') ?? ''} q={query.get('q') ?? ''}/>;
}

/** Sub-navigation of the «Статистика» section. */
export function StatisticsNav({view}: {view: string}) {
  const items: [string, string][] = [['statistics', 'Огляд'], ['tournaments', 'Турніри'], ['teams', 'Команди'], ['players', 'Гравці']];
  return <nav className="stats-nav" aria-label="Розділи статистики">{items.map(([key, label]) =>
    <a key={key} href={'#' + key} aria-current={view === key ? 'page' : undefined}>{label}</a>)}</nav>;
}
