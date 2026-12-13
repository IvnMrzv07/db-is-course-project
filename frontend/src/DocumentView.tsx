import React, {useState, type FormEvent} from 'react';
import {OperatorSignIn, useOperator} from './OperatorAccess';

export type PlayerStat = {team:1|2; slot:number; player_id:string|null; name:string; kills:number|null; deaths:number|null; assists:number|null; adr:number|null; kast:number|null; kddiff:number|null};
// v1 fields are strings; template v2 adds JSON-typed fields (numbers, null, players list).
export type DocMetadata = {document_type:string; tournament:string; team1:string; team2:string; played_at:string; players?:PlayerStat[]; [key:string]:unknown};
export type Doc = {id:string; title:string; text?:string; source_url:string | null; source_id:string; metadata:DocMetadata;
  corpus_scope?:string; is_synthetic?:boolean; version?:number; edited_at?:string};
const labels:Record<string,string> = {match_id:'ID матчу',game_id:'ID карти',map_name:'Карта',best_of:'Формат (best of)',score1:'Рахунок команди 1',score2:'Рахунок команди 2',winner_team:'Переможець',snapshot_sha256:'Контрольна сума набору',template_version:'Версія шаблону',generated_from_dataset:'Сформовано з датасету',source_timezone:'Часовий пояс джерела'};
const shown=(value:unknown)=>value===null||value===undefined||value===''?'Не вказано':value==='unspecified'?'Не вказано':value==='true'?'Так':value==='false'?'Ні':String(value);

// Only split the known v1 template into paragraphs; never infer missing statistics.
export function textSections(text:string) {
  const prefix = text.match(/^.*? on \d{4}-\d{2}-\d{2}\.(?: Map: .*?\.)?(?: (?:Map|Series) score: \d+-\d+\.)?/);
  if (!prefix) return {summary:text,players:[] as string[]};
  const rest=text.slice(prefix[0].length).trim();
  return {summary:prefix[0],players:rest?rest.split(/(?<=\.)\s+(?=[^:]+:\s+-?\d+(?:\.\d+)?\s+(?:kills|deaths|assists|adr|kast))/):[]};
}

export function DocumentView({doc: original,close}:{doc:Doc;close:()=>void}) {
  const [doc, setDoc] = useState(original);
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(original.title);
  const [text, setText] = useState(original.text ?? '');
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<{message: string; error: boolean} | null>(null);
  const {token, setToken} = useOperator();
  const editable = doc.corpus_scope === 'synthetic-cs' && doc.is_synthetic && doc.version != null;

  async function save(event: FormEvent) {
    event.preventDefault(); setSaving(true); setStatus(null);
    try {
      const response = await fetch(`/api/v1/documents/${doc.id}`, {method: 'PATCH',
        headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
        body: JSON.stringify({version: doc.version, title, text})});
      if (response.status === 401) setToken('');
      if (response.status === 409) throw new Error('Документ уже змінився. Відкрийте його повторно, щоб отримати актуальну версію.');
      if (!response.ok) throw new Error(response.status === 401 ? 'Перевірте токен оператора.' : 'Не вдалося зберегти документ.');
      const result: {document: Doc; index_queued: boolean} = await response.json();
      setDoc(result.document); setEditing(false);
      setStatus({error: false, message: result.index_queued ? 'Зміни збережено. Elasticsearch оновить індекс через чергу.' : 'Зміни збережено в корпусі.'});
    } catch (error) {
      setStatus({error: true, message: (error as Error).message});
    } finally {setSaving(false);}
  }

  const m=doc.metadata;
  const {summary,players}=textSections(doc.text||'');
  const date=m.played_at?.slice(0,10).split('-').reverse().join('.');
  return <article className="document-view">
    <div className="dialog-toolbar"><span className="pill">{doc.is_synthetic ? 'СИНТЕТИЧНИЙ ЗАПИС' : m.document_type==='series'?'ПІДСУМОК МАТЧУ':'РЕЗУЛЬТАТ КАРТИ'}</span><button autoFocus aria-label="Закрити документ" onClick={close}>✕</button></div>
    <div className="dialog-body">
      <p className="document-tournament">{m.tournament}</p>
      <h2 id="document-title">{doc.edited_at ? doc.title : <>{m.team1} <span className="versus">vs</span> {m.team2}</>}</h2>
      {editable && !editing && <button type="button" className="document-edit" onClick={()=>{setStatus(null);setTitle(doc.title);setText(doc.text??'');setEditing(true);}}>Редагувати документ</button>}
      {editing && (token ? <form className="document-editor" onSubmit={save}>
        <label>Заголовок<input value={title} maxLength={240} required onChange={event => setTitle(event.target.value)} /></label>
        <label>Текст<textarea value={text} maxLength={16_000} required onChange={event => setText(event.target.value)} rows={8} /></label>
        <div><button type="submit" className="primary" disabled={saving || !title.trim() || !text.trim()}>Зберегти зміни</button>
          <button type="button" disabled={saving} onClick={()=>{setEditing(false);setStatus(null);}}>Скасувати</button></div>
      </form> : <OperatorSignIn />)}
      {status && <p className={status.error?'error':'notice'} role={status.error?'alert':'status'}>{status.message}</p>}
      <p className="document-date"><time dateTime={m.played_at}>{date}</time><span>Часовий пояс у джерелі не вказано</span></p>
      <section className="match-summary" aria-label="Підсумок"><h3>Про матч</h3><p lang="en">{summary}</p></section>
      {players.length>0&&<section aria-labelledby="player-title"><h3 id="player-title">Статистика зі джерела</h3><div className="player-records" lang="en">{players.map((player,index)=><p key={index}>{player}</p>)}</div></section>}
      <details className="document-details"><summary>Оригінальний текст документа</summary><p className="full-text" lang="en">{doc.text}</p></details>
      <section className="document-source"><h3>Походження</h3><p>{doc.is_synthetic ? 'Синтетичний запис для демонстрації та навантаження.' : 'Локальний набір Counter-Strike Pro Matches · фактологічний опис англійською.'}</p>{doc.source_url && <a href={doc.source_url} target="_blank" rel="noreferrer">Переглянути датасет на Kaggle ↗<span className="sr-only"> (у новій вкладці)</span></a>}</section>
      <details className="document-details"><summary>Технічні дані</summary><dl><dt>ID документа</dt><dd>{doc.id}</dd><dt>Ключ джерела</dt><dd>{doc.source_id}</dd>{Object.entries(labels).filter(([key])=>key in m).map(([key,label])=><React.Fragment key={key}><dt>{label}</dt><dd>{shown(m[key])}</dd></React.Fragment>)}</dl></details>
    </div>
  </article>;
}
