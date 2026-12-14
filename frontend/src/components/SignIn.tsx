import { useState, type FormEvent } from 'react';

import { AddressError } from '../api/transport';
import { errorMessage } from '../api/errors';
import { t, type StringKey } from '../i18n/strings';
import { loadPrefs } from '../platform/prefs';
import { useSession } from '../state/session';

export function SignIn() {
  const prefs = loadPrefs();
  const notice = useSession((s) => s.notice);
  const signIn = useSession((s) => s.signIn);
  const [server, setServer] = useState(prefs.server);
  const [username, setUsername] = useState(prefs.username);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signIn(server, username.trim(), password);
    } catch (err) {
      setError(err instanceof AddressError ? t('err_bad_address') : errorMessage(err));
      setPassword('');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="signin">
      <form onSubmit={submit} aria-labelledby="signin-title">
        <h1 id="signin-title">{t('appName')}</h1>
        <h2>{t('signInTitle')}</h2>
        {notice && <p className="note">{t(notice as StringKey)}</p>}
        <label>
          {t('serverAddress')}
          <input
            type="url"
            inputMode="url"
            value={server}
            onChange={(e) => setServer(e.target.value)}
            placeholder="http://"
            aria-describedby="server-hint"
            required
            dir="ltr"
          />
        </label>
        <p id="server-hint" className="hint">
          {t('serverAddressHint')}
        </p>
        <label>
          {t('username')}
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required dir="auto" />
        </label>
        <label>
          {t('password')}
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? t('signingIn') : t('signIn')}
        </button>
      </form>
    </main>
  );
}
