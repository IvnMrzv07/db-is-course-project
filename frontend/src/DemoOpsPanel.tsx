// Знімна панель демонстрації відмов (модуль ops_control, оверлей deploy/docker-compose.demo-ops.yml).
// Якщо GET /api/v1/ops/status не відповідає 200, панель нічого не рендерить. Видалення файла безпечне: main.tsx
// підключає його через import.meta.glob.
import {useEffect, useRef, useState} from 'react';

type Member = {service:string; state:string; health:string};
type Task = {action:string; status:'running'|'ok'|'error'; message:string; started?:number; finished?:number|null};
type Component = {key:string; kind:'shard'|'primary'|'service'; label:string; state:'running'|'stopped'|'partial';
  members:Member[]; busy:boolean; task?:Task|null; primary?:string|null;
  election?:{old:string; new:string; seconds:number; at:number}|null};
type Counts = {ready?:number; claimed?:number; published?:number; parked?:number; deferred?:number};
type Ledger = {available:boolean; slow?:boolean; stored_documents?:number; durable_documents_per_second:number};
type Pressure = {lanes:string[]; levels:Record<string,Counts>; alerts:string[]};
type Lane = {stored:number|null; rate:number|null; waiting:number; deferred:number; parked:number; available:boolean; slow:boolean};
type Snapshot = {at:number; corpus:number|null; lanes:Record<string,Lane>};

const BASELINE_KEY = 'demoOpsBaseline';
const fmt = (value:number|null|undefined) => value==null ? '—' : new Intl.NumberFormat('uk-UA',{maximumFractionDigits:1}).format(value);

const HINTS:Record<string,{what:string; stop:string; start:string}> = {
  'shard1-rs':{what:'Шард 1: три члени набору реплік', stop:'Два інші шарди пишуть далі, частини цього шарда стають «Відкладено».', start:'Після старту автоматично validate на трьох членах.'},
  'shard2-rs':{what:'Шард 2: три члени набору реплік', stop:'Два інші шарди пишуть далі, частини цього шарда стають «Відкладено».', start:'Після старту автоматично validate на трьох членах.'},
  'shard3-rs':{what:'Шард 3: три члени набору реплік', stop:'Два інші шарди пишуть далі, частини цього шарда стають «Відкладено».', start:'Після старту автоматично validate на трьох членах.'},
  primary:{what:'Вибори нового PRIMARY у shard2-rs', stop:'Зупиняється лише поточний PRIMARY; дивіться час виборів тут і «Стан кластера» в «Журналі».', start:'Член повертається SECONDARY, далі validate.'},
  redis:{what:'Кеш пошуку й історія запитів', stop:'Пошук працює без кешу: біля результату «Elasticsearch · N мс».', start:'Кеш знову наповнюється з нових запитів.'},
  elasticsearch:{what:'Повнотекстовий індекс', stop:'Запити з кешу відповідають як раніше, нові дають резервний пошук MongoDB.', start:'Відкладені події search.index індексуються самі.'},
  rabbitmq:{what:'Черга між Ingestion і Content', stop:'Імпорт стоїть, документи чекають в outbox; читання і пошук працюють.', start:'Outbox допублікує все, що чекало.'},
  content_worker:{what:'Воркер запису батчів', stop:'Graceful shutdown до 35 с: поточні батчі завершуються, решта лишається в черзі.', start:'Черги corpus.store.* спорожніють.'},
};

function laneOf(pressure:Pressure, ledgers:Record<string,Ledger>, lane:string):Lane {
  const level = pressure.levels[lane] || {}, ledger = ledgers[lane];
  return {stored:ledger?.stored_documents ?? null, rate:ledger?.available ? ledger.durable_documents_per_second : null,
    waiting:(level.ready||0)+(level.claimed||0), deferred:level.deferred||0, parked:level.parked||0, available:!!ledger?.available, slow:!!ledger?.slow};
}

function stateLabel(item:Component) {
  if (item.busy) return <span className="status-pill degraded">Виконується…</span>;
  if (item.state==='running') return <span className="status-pill ok">✓ Працює</span>;
  if (item.state==='partial') return <span className="status-pill degraded">Частково</span>;
  // Рядок PRIMARY має ті самі контейнери, що й shard2-rs: після вимкнення всього шарда він теж зупинений.
  if (item.kind==='primary') return <span className="status-pill down" title="Вимкнено весь shard2-rs">Зупинено разом із shard2-rs</span>;
  return <span className="status-pill down">Зупинено</span>;
}

function Delta({before, now}:{before:number|null|undefined; now:number|null|undefined}) {
  if (before==null || now==null) return <td>{fmt(before)} → {fmt(now)}</td>;
  const diff = now-before;
  const color = diff>0 ? '#3f6427' : diff<0 ? '#995233' : '#6b7563';
  return <td>{fmt(before)} → <strong>{fmt(now)}</strong> <small style={{color}}>{diff>0?'+':''}{fmt(diff)}</small></td>;
}

export function DemoOpsPanel({token}:{token:string}) {
  const [items,setItems] = useState<Component[]|null>(null);
  const [available,setAvailable] = useState(false);
  const [pressure,setPressure] = useState<Pressure>();
  const [ledgers,setLedgers] = useState<Record<string,Ledger>>({});
  const [corpus,setCorpus] = useState<number|null>(null);
  const [baseline,setBaseline] = useState<Snapshot|null>(()=>{
    try {return JSON.parse(localStorage.getItem(BASELINE_KEY) || 'null');} catch {return null;}
  });
  const [notice,setNotice] = useState('');
  const [busyLane,setBusyLane] = useState('');
  const kick = useRef<()=>void>(()=>{});
  const headers = {Authorization:'Bearer '+token, 'Content-Type':'application/json'};

  useEffect(()=>{
    const abort = new AbortController();
    let timer = 0;
    async function poll() {
      window.clearTimeout(timer);
      let ok = false;
      try {
        const response = await fetch('/api/v1/ops/status',{headers,signal:abort.signal});
        if (response.ok) {const data = await response.json(); ok = !!data.enabled; if (ok) setItems(data.components);}
      } catch {/* модуль не підключено */}
      if (abort.signal.aborted) return;
      setAvailable(ok);
      if (ok) {
        const [load,stats] = await Promise.allSettled([
          fetch('/api/v1/replays/pressure',{headers,signal:abort.signal}).then(r=>r.ok?r.json():Promise.reject()),
          fetch('/api/v1/corpus/statistics',{headers,signal:abort.signal}).then(r=>r.ok?r.json():Promise.reject())]);
        if (abort.signal.aborted) return;
        if (load.status==='fulfilled') setPressure(load.value);
        if (stats.status==='fulfilled') {setLedgers(stats.value.ledgers || {}); setCorpus(stats.value.stored_documents ?? null);}
      }
      timer = window.setTimeout(poll, ok ? 2000 : 15000);
    }
    kick.current = ()=>void poll();
    void poll();
    return ()=>{abort.abort(); window.clearTimeout(timer);};
  },[token]);

  if (!available || !items) return null;

  async function act(key:string, action:'stop'|'start') {
    setNotice('');
    const response = await fetch(`/api/v1/ops/components/${key}/${action}`,{method:'POST',headers});
    if (!response.ok) {
      const body = await response.json().catch(()=>({}));
      setNotice('Не вдалося: '+(body.detail || response.status));
    }
    kick.current();
  }

  function capture() {
    if (!pressure) return;
    const lanes:Record<string,Lane> = {};
    for (const lane of pressure.lanes) lanes[lane] = laneOf(pressure, ledgers, lane);
    const snapshot = {at:Date.now(), corpus, lanes};
    localStorage.setItem(BASELINE_KEY, JSON.stringify(snapshot));
    setBaseline(snapshot);
  }

  // Одразу після повернення шарда SECONDARY ще доганяють oplog, і majority-запис може не вкластися в 4 с (503).
  async function postPressure(body:Record<string,string>) {
    for (let attempt=1; ; attempt++) {
      const response = await fetch('/api/v1/replays/pressure',{method:'POST',headers,body:JSON.stringify(body)});
      if (response.ok) return response.json();
      if (response.status!==503 || attempt>=3) throw Error();
      setNotice(`Сховище ще відновлюється, повтор ${attempt} з 2…`);
      await new Promise(resolve=>setTimeout(resolve,3000));
    }
  }

  async function laneAction(lane:string, operation:string) {
    let confirmation = '';
    if (operation==='clear') {
      confirmation = prompt('Невідправлені пакети буде скасовано. Для підтвердження введіть CLEAR '+lane) || '';
      if (confirmation!=='CLEAR '+lane) return;
    }
    setBusyLane(lane+operation);
    let documents = 0, remaining = 0;
    try {
      for (let round=0; round<1000; round++) {
        const data = await postPressure({lane,action:operation,confirmation});
        documents += data.documents; remaining = data.remaining_batches;
        setNotice(`${lane} · оброблено документів ${fmt(documents)} · залишилося пакетів ${remaining}`);
        if (!remaining || !data.documents) break;
      }
      setNotice(`${lane} · оброблено документів ${fmt(documents)}`+(remaining?` · залишилося пакетів ${remaining} (немає місця або сховище недоступне)`:' · усі пакети шарда'));
    } catch {setNotice('Дію з пакетами не завершено. Перевірте сховища й лічильники.');}
    finally {setBusyLane(''); kick.current();}
  }

  async function sweep() {
    setBusyLane('sweep');
    try {
      const data = await postPressure({action:'sweep'});
      const removed = Object.values(data.removed as Record<string,number>).reduce((a,b)=>a+b,0);
      setNotice(`Прибрано непотрібних копій: ${fmt(removed)} · ще потрібні: ${fmt(data.kept)}`);
    } catch {setNotice('Не вдалося прибрати копії. Перевірте сховища.');}
    finally {setBusyLane(''); kick.current();}
  }

  const overloaded = pressure ? pressure.lanes.filter(lane=>{
    const level = pressure.levels[lane] || {};
    return (level.deferred||0)>0 || (level.parked||0)>0 || pressure.alerts.some(alert=>alert.startsWith(lane));
  }) : [];

  return <section className="pressure" aria-label="Демонстрація відмов">
    <div className="panel-title"><h3>Демонстрація відмов</h3><span className="pill">ЗНІМНИЙ МОДУЛЬ</span></div>
    <p className="hint">Кнопки зупиняють і запускають контейнери стенда з фіксованого списку. Ефект видно в «Черги та доступність» вище, у «Журналі» та в пошуку.</p>
    {notice && <p role="status" className="notice">{notice}</p>}

    <div className="table-wrap"><table className="data-table compact">
      <thead><tr><th>Компонент</th><th>Стан</th><th>Дія</th><th>Що станеться і де дивитися</th><th>Результат</th></tr></thead>
      <tbody>{items.map(item=>{
        const hint = HINTS[item.key];
        const down = item.state!=='running';
        const stopLabel = item.kind==='primary' ? 'Зупинити поточний PRIMARY' : 'Вимкнути';
        const startLabel = item.kind==='primary' ? 'Повернути' : 'Увімкнути';
        return <tr key={item.key}>
          <th>{item.label}<small className="block muted">{hint?.what}</small>
            <small className="block muted">{item.kind==='primary'
              ? `PRIMARY зараз: ${item.primary ?? '—'}`
              : item.members.length>1 ? item.members.map(m=>`${m.service} ${m.state==='running'?'✓':'✕'}`).join(' · ') : ''}</small></th>
          <td>{stateLabel(item)}</td>
          <td style={{whiteSpace:'nowrap'}}>
            <button className="danger" disabled={item.busy || (item.kind!=='primary' && item.state==='stopped')}
              onClick={()=>void act(item.key,'stop')}>{stopLabel}</button>{' '}
            <button disabled={item.busy || !down} onClick={()=>void act(item.key,'start')}>{startLabel}</button>
          </td>
          <td><small>{down ? hint?.start : hint?.stop}</small></td>
          <td><small>{item.task ? item.task.message : '—'}</small>
            {item.kind==='primary' && item.election && <small className="block muted">
              Останні вибори: {item.election.old} → {item.election.new} за {String(item.election.seconds).replace('.',',')} с</small>}</td>
        </tr>;
      })}</tbody>
    </table></div>

    <div className="panel-title" style={{marginTop:16}}><h3>До / Під час / Після</h3>
      <span>
        <button onClick={capture} disabled={!pressure}>Зафіксувати базу (До)</button>{' '}
        {baseline && <button onClick={()=>{localStorage.removeItem(BASELINE_KEY); setBaseline(null);}}>Скинути</button>}
      </span>
    </div>
    <p className="hint">{baseline
      ? `База зафіксована о ${new Date(baseline.at).toLocaleTimeString('uk-UA')}. «Було → Зараз» оновлюється кожні 2 с: справні шарди пишуть далі, у вимкненого ростуть «Очікують» і «Відкладено».`
      : 'Запустіть імпорт load-cs, натисніть «Зафіксувати базу (До)», потім вимкніть шард і порівнюйте.'}</p>
    {baseline && pressure && <div className="table-wrap"><table className="data-table compact">
      <thead><tr><th>Шард</th><th>Записано (було → зараз, різниця)</th><th>Док/с</th><th>Очікують</th><th>Відкладено</th><th>Вивантажено</th></tr></thead>
      <tbody>
        {pressure.lanes.map(lane=>{
          const before = baseline.lanes[lane], now = laneOf(pressure, ledgers, lane);
          return <tr key={lane}><th>{lane}<small className="block muted">{now.available?(now.slow?'Відповідає повільно':'Доступний'):'Немає зв’язку'}</small></th>
            <Delta before={before?.stored} now={now.stored}/>
            <td>{fmt(before?.rate)} → <strong>{fmt(now.rate)}</strong></td>
            <Delta before={before?.waiting} now={now.waiting}/>
            <Delta before={before?.deferred} now={now.deferred}/>
            <Delta before={before?.parked} now={now.parked}/></tr>;
        })}
        <tr><th>Документів у корпусі</th><Delta before={baseline.corpus} now={corpus}/><td colSpan={4}/></tr>
      </tbody>
    </table></div>}

    {pressure && pressure.alerts.length>0 && pressure.alerts.map(alert=><div className="notice warn" role="alert" key={alert}>{alert}</div>)}
    {overloaded.map(lane=><div className="job-controls" key={lane}><strong>{lane}</strong>
      <button disabled={!!busyLane} onClick={()=>void laneAction(lane,'export')}>На диск</button>
      <button disabled={!!busyLane} onClick={()=>void laneAction(lane,'redistribute')}>Розподілити на інші шарди</button>
      <button disabled={!!busyLane} onClick={()=>void laneAction(lane,'restore')}>Повернути в чергу</button>
      <button className="danger" disabled={!!busyLane} onClick={()=>void laneAction(lane,'clear')}>Очистити</button>
    </div>)}
    <div className="job-controls"><strong>Архів</strong>
      <button disabled={!!busyLane} onClick={()=>void sweep()}>Прибрати непотрібні копії</button>
      <small className="muted">Видаляє файли /spill і копії overflow, на які вже ніщо не посилається.</small></div>
    {overloaded.length>0 && <p className="hint">Дії обробляють усі пакети шарда. Перед «На диск» поставте імпорт на паузу, «Повернути в чергу» натискайте після увімкнення шарда.</p>}
  </section>;
}
