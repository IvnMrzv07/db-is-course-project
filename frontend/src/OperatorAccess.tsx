import {createContext, useContext, useState, type ReactNode} from 'react';

const OperatorContext = createContext({token: '', setToken: (_value: string) => {}});

export function OperatorSession({children}: {children: ReactNode}) {
  const [token, setToken] = useState('');
  return <OperatorContext.Provider value={{token, setToken}}>{children}</OperatorContext.Provider>;
}

export const useOperator = () => useContext(OperatorContext);

export function OperatorSignIn() {
  const {setToken} = useOperator();
  const [draft, setDraft] = useState('');
  return <form className="auth" onSubmit={event => {event.preventDefault(); setToken(draft);}}>
    <label>Токен оператора<input type="password" required minLength={24} value={draft}
      onChange={event => setDraft(event.target.value)} autoComplete="off" /></label>
    <button className="primary">Підключитися</button>
  </form>;
}
