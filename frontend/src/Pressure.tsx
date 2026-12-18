import {useEffect, useState} from 'react';

const num=(value?:number|null, digits=0)=>value==null?'—':value.toLocaleString('uk-UA',{maximumFractionDigits:digits});

type Counts = {ready?:number; claimed?:number; published?:number; parked?:number; deferred?:number};
type Queue = {messages_ready:number; messages_unacknowledged:number; consumers:number};
type Breaker = {name:string; state:string; failures:number; total_failures?:number; trips:number; retry_at:number};
type Report = {lanes:string[]; levels:Record<string, Counts>; queues:Record<string, Queue>;
  alerts:string[]; breakers:Breaker[]; global_limit:number; lane_limit:number; window:number;
  job_limit:number; queue_limit:number; policy:boolean};
type Ledger = {available:boolean; slow?:boolean; outbox_pending?:number; stored_documents?:number; durable_documents_per_second:number; sampled_at?:string};

export function Pressure({token}:{token:string}) {
  const [report,setReport] = useState<Report>();
  const [stats,setStats] = useState<Record<string,Ledger>>({});
  const [enabled,setEnabled] = useState<boolean>();
  const [error,setError] = useState('');
  const [notice,setNotice] = useState('');
  const [busy,setBusy] = useState(false);
  const [revision,setRevision] = useState(0);
  const headers = {Authorization:'Bearer '+token,'Content-Type':'application/json'};
  useEffect(()=>{
    const abort = new AbortController();
    let timer:number;
    const read = async (path:string) => {
      const response = await fetch('/api/v1/'+path, {headers,signal:abort.signal});
      if (!response.ok) throw Error(path);
      return response.json();
    };
    async function poll(){
      const [pressure,corpus,settings] = await Promise.allSettled([
        read('replays/pressure'),read('corpus/statistics'),read('corpus/recommendations')]);
      if (abort.signal.aborted) return;
      if (pressure.status==='fulfilled') setReport(pressure.value);
      setError(pressure.status==='rejected'?'Моніторинг недоступний. Дані можуть бути застарілими.':'');
      setStats(corpus.status==='fulfilled' ? corpus.value.ledgers || {} : {});
      setEnabled(settings.status==='fulfilled'?settings.value.enabled:undefined);
      timer=window.setTimeout(poll,3000);
    }
    void poll();
    return ()=>{abort.abort();window.clearTimeout(timer);};
  },[revision,token]);

  async function action(lane:string,operation:string) {
    let confirmation='';
    if (operation==='clear') {
      confirmation=prompt('Невідправлені пакети буде скасовано, а їхні завдання зупинено. Для підтвердження введіть CLEAR '+lane) || '';
      if (confirmation!=='CLEAR '+lane) return;
    }
    setBusy(true);
    try {
      if (operation==='toggle') {
        const response=await fetch('/api/v1/corpus/recommendations?enabled='+!enabled,{method:'PATCH',headers});
        if (!response.ok) throw Error();
        setNotice('Режим рекомендацій змінено.');
        return;
      }
      if (operation==='sweep') {
        const response=await fetch('/api/v1/replays/pressure',{method:'POST',headers,body:JSON.stringify({action:'sweep'})});
        if (!response.ok) throw Error();
        const data=await response.json();
        const removed=Object.values(data.removed as Record<string,number>).reduce((a,b)=>a+b,0);
        setNotice('Видалено архівних копій '+removed+' · ще потрібні '+data.kept);
        return;
      }
      // Один запит обробляє до 100 пакетів; повторюємо, доки шард не спорожніє або прогрес не зупиниться.
      let documents=0, remaining=0;
      for (let round=0; round<1000; round++) {
        const response=await fetch('/api/v1/replays/pressure',{method:'POST',headers,body:JSON.stringify({lane,action:operation,confirmation})});
        if (!response.ok) throw Error();
        const data=await response.json();
        documents+=data.documents; remaining=data.remaining_batches;
        setNotice(lane+' · оброблено документів '+documents+' · залишилося пакетів '+remaining);
        if (!remaining || !data.documents) break;
      }
      setNotice(lane+' · оброблено документів '+documents+(remaining?' · залишилося пакетів '+remaining+' (немає місця або сховище недоступне)':' · усі пакети шарда'));
    } catch {setNotice('Не вдалося завершити дію. Перевірте сховища й оновлені лічильники.');}
    finally {setBusy(false);setRevision(r=>r+1);}
  }

  return <section className="pressure" aria-label="Контроль черг">
    <div className="panel-title"><h3>Черги та доступність</h3>
      {enabled!==undefined && <button disabled={busy} onClick={()=>void action('','toggle')}>
        {enabled?'Вимкнути':'Увімкнути'} рекомендації</button>}
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    {report && report.lanes.length>0 && <>
      {report.alerts.map(alert=><div className="notice warn" key={alert} role="alert">{alert}</div>)}
      <p className="hint">Ліміти в документах · усі завдання {num(report.global_limit)} · завдання {num(report.job_limit)} · шард {num(report.lane_limit)} · у брокері на шард {num(report.window)}</p>
      <div className="table-wrap"><table className="data-table compact">
        <thead><tr><th>Шард</th><th>Записано¹</th><th>Док/с</th><th>Очікують</th><th>Надсилаються</th><th>Без підтвердження</th><th>Події Content</th><th title="Частини для заповненого або недоступного шарда, що чекають місця (лише номери записів)">Відкладено</th><th>Вивантажено</th></tr></thead>
        <tbody>{report.lanes.map(lane=>{
          const level=report.levels[lane] || {}, ledger=stats[lane];
          return <tr key={lane}><th>{lane}<small className="block muted">{ledger?.available?(ledger.slow?'Відповідає повільно':'Доступний'):'Немає зв’язку'}</small></th>
            <td>{num(ledger?.stored_documents)}<small className="block muted">{ledger?.sampled_at && new Date(ledger.sampled_at).toLocaleTimeString('uk-UA')}</small></td>
            <td>{ledger?.available?num(ledger.durable_documents_per_second,1):'—'}</td>
            <td>{num(level.ready||0)}</td><td>{num(level.claimed||0)}</td><td>{num(level.published||0)}</td><td>{num(ledger?.outbox_pending)}</td><td>{num(level.deferred||0)}</td><td>{num(level.parked||0)}</td></tr>;
        })}</tbody>
      </table></div>
      <p className="hint">¹ Підтверджені вставки за напрямом. Фактичний розподіл після видалень і переміщення даних дивіться в журналі.</p>
      <details open={report.alerts.length>0 || undefined}><summary>Керування невідправленими пакетами</summary>
        <p className="hint">Дія застосовується до всіх невідправлених пакетів шарда (готових і відкладених). Вивантаження звільняє місце в активній черзі. Після відновлення шарда поверніть дані з диска або тимчасових копій на інших шардах: пакети, для яких ще немає місця, стануть відкладеними й підуть самі.</p>
        {report.lanes.map(lane=><div key={lane} className="job-controls"><strong>{lane}</strong>
          {Object.entries({export:'На диск', redistribute:'Розподілити на інші шарди',restore:'Повернути в чергу',clear:'Очистити'}).map(([key,label])=>
            <button key={key} className={key==='clear'?'danger':''}
              disabled={busy || !!error || !(key==='restore' ? report.levels[lane]?.parked : (report.levels[lane]?.ready||0)+(report.levels[lane]?.deferred||0))}
              onClick={()=>void action(lane,key)}>{label}</button>)}</div>)}
        <div className="job-controls"><strong>Архів</strong>
          <button disabled={busy || !!error} onClick={()=>void action('','sweep')}>Прибрати непотрібні копії</button></div>
      </details>
      <details><summary>RabbitMQ та автоматичні вимикачі</summary>
        <p className="hint">{report.policy?'Ліміт черги в повідомленнях · '+num(report.queue_limit):'Політику RabbitMQ не підтверджено'}</p>
        <div className="table-wrap"><table className="data-table compact">
          <thead><tr><th>Черга</th><th>Готові</th><th>У роботі</th><th>Споживачі</th></tr></thead>
          <tbody>{Object.entries(report.queues).map(([name,q])=><tr key={name}><td>{name}</td><td>{num(q.messages_ready)}</td><td>{num(q.messages_unacknowledged)}</td><td>{q.consumers}</td></tr>)}</tbody>
        </table></div>
        <div className="table-wrap"><table className="data-table compact">
          <thead><tr><th>Залежність</th><th>Стан</th><th>Збої поспіль</th><th>Усього збоїв</th><th>Відкриття</th><th>Наступна спроба</th></tr></thead>
          <tbody>{report.breakers.map(b=><tr key={b.name}><td>{b.name}</td><td>{b.state}</td><td>{b.failures}</td><td>{b.total_failures??'—'}</td><td>{b.trips}</td><td>{b.state==='open'?new Date(b.retry_at*1000).toLocaleTimeString('uk-UA'):'—'}</td></tr>)}</tbody>
        </table></div>
      </details>
    </>}
  </section>;
}
