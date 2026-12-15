import {createContext, useContext, useState, type ReactNode} from 'react';

const OperatorContext = createContext({token: '', setToken: (_value: string) => {}});

export function OperatorSession({children}: {children: ReactNode}) {
  const [token, setToken] = useState('');
  return <OperatorContext.Provider value={{token, setToken}}>{children}</OperatorContext.Provider>;
}

export const useOperator = () => useContext(OperatorContext);

/** Exchanges the demo password (OPERATOR_PASSWORD) for the operator token: POST /api/v1/operator/token. */
function PasswordCard({onUse}: {onUse: (token: string) => void}) {
  const [password, setPassword] = useState('');
  const [issued, setIssued] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);

  async function request() {
    setBusy(true); setMessage(null); setIssued('');
    try {
      const response = await fetch('/api/v1/operator/token', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({password})});
      if (response.status === 401) throw new Error('Невірний пароль оператора.');
      if (response.status === 503) throw new Error('Вхід за паролем вимкнено на цьому стенді.');
      if (!response.ok) throw new Error('Сервіс тимчасово недоступний.');
      const result: {token: string} = await response.json();
      setIssued(result.token); setPassword('');
      setMessage({text: 'Токен отримано. Скопіюйте його або підставте у поле «Токен оператора».', error: false});
    } catch (error) {
      setMessage({text: (error as Error).message || 'Немає зв’язку із сервером.', error: true});
    } finally {setBusy(false);}
  }

  async function copy() {
    try {await navigator.clipboard.writeText(issued); setMessage({text: 'Токен скопійовано в буфер обміну.', error: false});}
    catch {setMessage({text: 'Браузер не дав доступу до буфера обміну. Виділіть токен у полі й скопіюйте вручну.', error: true});}
  }

  return <form className="access-card" onSubmit={event => {event.preventDefault(); void request();}}>
    <h3>Отримати токен за паролем</h3>
    <p>Демонстраційний пароль задає змінна <code>OPERATOR_PASSWORD</code> стенда.</p>
    <label>Пароль оператора<input type="password" required value={password} placeholder="Введіть пароль оператора"
      onChange={event => setPassword(event.target.value)} autoComplete="current-password" /></label>
    <button className="primary" disabled={busy || !password}>{busy ? 'Перевірка…' : 'Отримати токен'}</button>
    {issued && <div className="issued-token">
      <label>Отриманий токен<input readOnly value={issued} onFocus={event => event.currentTarget.select()} /></label>
      <div className="issued-actions">
        <button type="button" onClick={() => void copy()}>Скопіювати</button>
        <button type="button" onClick={() => onUse(issued)}>Підставити в поле токена</button>
      </div>
    </div>}
    {message && <p className={message.error ? 'error' : 'notice'} role={message.error ? 'alert' : 'status'}>{message.text}</p>}
  </form>;
}

/** Operator sign-in: the token card and the password card side by side. */
export function OperatorSignIn({label = 'Токен оператора'}: {label?: string}) {
  const {setToken} = useOperator();
  const [draft, setDraft] = useState('');
  return <div className="operator-access">
    <form className="access-card" onSubmit={event => {event.preventDefault(); setToken(draft); setDraft('');}}>
      <h3>Увійти з токеном</h3>
      <p>Токен зберігається лише в пам’яті цієї сторінки.</p>
      <label>{label}<input type="password" required minLength={24} value={draft}
        onChange={event => setDraft(event.target.value)} autoComplete="off" /></label>
      <button className="primary">Підключитися</button>
    </form>
    <PasswordCard onUse={setDraft} />
  </div>;
}
