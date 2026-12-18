import {useEffect, useState, type FormEvent} from 'react';

type Player = {player_id: string; name: string; country: string | null; maps: number};
type Metrics = {maps: number; kd: number | null; adr: number; kast: number};
type Recommendation = Metrics & {player_id: string; name: string; differences: Record<'kd' | 'adr' | 'kast', number>};
type Profile = Pick<Player, 'player_id' | 'name' | 'country'> & {
  teams: {name: string; first_seen: string; last_seen: string; matches: number; maps: number}[];
  metrics: Metrics | null;
  recommendations_available?: boolean;
  recommendations: Recommendation[];
  minimum_maps: number;
};
type State<T> = {data: T} | {error: string} | null;

const number = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 2});
const signed = new Intl.NumberFormat('uk-UA', {maximumFractionDigits: 2, signDisplay: 'exceptZero'});
const date = (value: string) => value.slice(0, 10).split('-').reverse().join('.');
const printable = (value: number | null) => value === null ? '—' : number.format(value);

export const playerLink = (player: string) => `#players?${new URLSearchParams({player})}`;

function usePlayers<T>(path: string) {
  const [state, setState] = useState<State<T>>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`/api/v1/corpus/players${path}`, {signal: controller.signal})
      .then(async response => {
        if (response.status === 404) throw new Error('Гравця не знайдено в завантаженому корпусі.');
        if (!response.ok) throw new Error('Дані гравців тимчасово недоступні.');
        const data: T = await response.json();
        if (!controller.signal.aborted) setState({data});
      })
      .catch(error => {
        if (!controller.signal.aborted) setState({error: error.message});
      });
    return () => controller.abort();
  }, [path, attempt]);
  return {state, retry: () => {setState(null); setAttempt(value => value + 1);}};
}

function PlayerDirectory({query}: {query: string}) {
  const params = new URLSearchParams(query);
  const [name, setName] = useState(params.get('q') ?? '');
  const [country, setCountry] = useState(params.get('country') ?? '');
  const {state, retry} = usePlayers<{items: Player[]; total: number}>(query ? `?${query}` : '');

  function submit(event: FormEvent) {
    event.preventDefault();
    const next = new URLSearchParams();
    if (name.trim()) next.set('q', name.trim());
    if (country.trim()) next.set('country', country.trim().toUpperCase());
    location.hash = next.size ? `players?${next}` : 'players';
  }

  return <section className="panel match-statistics" aria-label="Каталог гравців">
    <form className="player-filters" onSubmit={submit}>
      <label>Ім’я, нікнейм або ID
        <input value={name} onChange={event => setName(event.target.value)} maxLength={100} />
      </label>
      <label>Код країни в джерелі
        <input value={country} onChange={event => setCountry(event.target.value)} pattern="[A-Za-z]{2}" maxLength={2} placeholder="UA" />
      </label>
      <button type="submit" className="primary">Знайти гравців</button>
      {Boolean(query) && <a href="#players">Скинути</a>}
    </form>
    {!state && <p role="status">Завантаження гравців…</p>}
    {state && 'error' in state && <div className="error" role="alert">{state.error} <button onClick={retry}>Повторити</button></div>}
    {state && 'data' in state && (state.data.items.length ? <>
      <div className="results-heading" aria-live="polite">Показано {number.format(state.data.items.length)} із {number.format(state.data.total)} гравців</div>
      <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Гравець</th><th scope="col">Країна</th><th scope="col" className="num">Карт у корпусі</th></tr></thead>
        <tbody>{state.data.items.map(player => <tr key={player.player_id}>
          <th scope="row"><a href={playerLink(player.player_id)}>{player.name}</a></th>
          <td>{player.country ?? '—'}</td><td className="num">{number.format(player.maps)}</td>
        </tr>)}</tbody>
      </table></div>
    </> : <div className="empty"><p>У реальному корпусі немає гравців, які відповідають запиту.</p></div>)}
  </section>;
}

function PlayerDetails({player}: {player: string}) {
  const {state, retry} = usePlayers<Profile>(`/${encodeURIComponent(player)}`);
  const profile = state && 'data' in state ? state.data : null;

  return <section className="panel match-statistics player-profile" aria-label="Профіль гравця">
    <a href="#players">← До каталогу гравців</a>
    {!state && <p role="status">Завантаження профілю…</p>}
    {state && 'error' in state && <div className="error" role="alert">{state.error} <button onClick={retry}>Повторити</button></div>}
    {profile && <>
      <div className="player-profile-header"><h2>{profile.name}</h2><small>ID {profile.player_id}</small></div>
      {profile.metrics && <dl className="player-metrics">
        <div><dt>Карт із повними даними</dt><dd>{number.format(profile.metrics.maps)}</dd></div>
        <div><dt>K/D</dt><dd>{printable(profile.metrics.kd)}</dd></div>
        <div><dt>Середній ADR</dt><dd>{printable(profile.metrics.adr)}</dd></div>
        <div><dt>Середній KAST, %</dt><dd>{printable(profile.metrics.kast)}</dd></div>
      </dl>}
      <h3>Команди в матчах</h3>
      <p className="hint">Дати першої й останньої появи за команду в корпусі.</p>
      <div className="table-wrap"><table className="data-table">
        <thead><tr><th scope="col">Команда</th><th scope="col">Перший матч</th><th scope="col">Останній матч</th><th scope="col" className="num">Матчі</th><th scope="col" className="num">Карти</th></tr></thead>
        <tbody>{profile.teams.map(team => <tr key={team.name}>
          <th scope="row">{team.name}</th><td><time dateTime={team.first_seen}>{date(team.first_seen)}</time></td>
          <td><time dateTime={team.last_seen}>{date(team.last_seen)}</time></td>
          <td className="num">{number.format(team.matches)}</td><td className="num">{number.format(team.maps)}</td>
        </tr>)}</tbody>
      </table></div>
      <h3>Схожі гравці</h3>
      {profile.recommendations_available===false ? <p className="notice warn">Порівняння гравців вимкнено або тимчасово недоступне.</p> : profile.recommendations.length ? <>
        <p className="hint">За близькими K/D, ADR та KAST. У дужках — різниця з {profile.name}.</p>
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th scope="col">Гравець</th><th scope="col" className="num">Карти</th><th scope="col" className="num">K/D</th><th scope="col" className="num">ADR</th><th scope="col" className="num">KAST, %</th></tr></thead>
          <tbody>{profile.recommendations.map(candidate => <tr key={candidate.player_id}>
            <th scope="row"><a href={playerLink(candidate.player_id)}>{candidate.name}</a></th>
            <td className="num">{number.format(candidate.maps)}</td>
            {(['kd', 'adr', 'kast'] as const).map(metric => <td key={metric} className="num">
              {printable(candidate[metric])} <span className="muted">({signed.format(candidate.differences[metric])})</span>
            </td>)}
          </tr>)}</tbody>
        </table></div>
      </> : <p className="hint">Для рекомендацій потрібно щонайменше {profile.minimum_maps} карт із повною статистикою та зіставні дані інших гравців.</p>}
    </>}
  </section>;
}

export function PlayerProfiles() {
  const readQuery = () => location.hash.split('?')[1] ?? '';
  const [query, setQuery] = useState(readQuery);
  useEffect(() => {
    const update = () => setQuery(readQuery());
    addEventListener('hashchange', update);
    return () => removeEventListener('hashchange', update);
  }, []);
  const player = new URLSearchParams(query).get('player');
  return player ? <PlayerDetails key={player} player={player} /> : <PlayerDirectory key={query} query={query} />;
}
