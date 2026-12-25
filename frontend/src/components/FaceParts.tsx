import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { Person } from '../api/types';
import { useRemote } from '../data/useRemote';
import { useFaceImage } from '../data/people';
import { t } from '../i18n/strings';
import { nameKey } from '../lib/peopleText';
import { useLive } from '../state/events';
import { Dialog } from './Dialog';

/** The square crop of one face. */
export function FaceThumb({ faceId, revision, label }: { faceId: number; revision: number; label: string }) {
  const { url, failed } = useFaceImage(faceId, revision);
  if (url) return <img className="face-img" src={url} alt={label} draggable={false} />;
  return (
    <span className={`face-img ph${failed ? ' failed' : ''}`} role="img" aria-label={label}>
      {failed ? '?' : ''}
    </span>
  );
}

/** Like FaceThumb, but the crop is requested only once the element is near the screen (long lists). */
export function LazyFaceThumb({ faceId, revision, label }: { faceId: number; revision: number; label: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [seen, setSeen] = useState(typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    const el = ref.current;
    if (seen || !el) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setSeen(true);
        io.disconnect();
      }
    }, { rootMargin: '200px' });
    io.observe(el);
    return () => io.disconnect();
  }, [seen]);
  if (seen) return <FaceThumb faceId={faceId} revision={revision} label={label} />;
  return <span ref={ref} className="face-img ph" role="img" aria-label={label} />;
}

/** One text field in a dialog: add or rename a person. */
export function NameDialog({ title, initial, onClose, onSave }: { title: string; initial: string; onClose: () => void; onSave: (name: string) => Promise<void> }) {
  const [name, setName] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await onSave(name.trim());
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }
  return (
    <Dialog title={title} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <label>
          {t('peopleName')}
          <input data-testid="person-name" value={name} onChange={(e) => setName(e.target.value)} dir="auto" required maxLength={200} />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="row end">
          <button type="button" onClick={onClose}>
            {t('cancel')}
          </button>
          <button type="submit" className="primary" disabled={busy || name.trim() === ''}>
            {t('save')}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** Choose an existing person, or add a new one by typing a name. */
export function PersonPicker({ title, exclude, allowCreate = true, onPick, onClose }: { title: string; exclude?: number; allowCreate?: boolean; onPick: (person: Person) => void | Promise<void>; onClose: () => void }) {
  const epoch = useLive((s) => s.peopleEpoch);
  const people = useRemote(async (signal) => (await call(api.GET('/people', { signal }))).items, [epoch]);
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const q = nameKey(text);
  const shown = useMemo(() => (people.data ?? []).filter((p) => p.id !== exclude && (q === '' || nameKey(p.name).includes(q))), [people.data, exclude, q]);
  // Nobody is added before the whole list is known: a person that exists must never be added twice.
  const ready = people.data !== null && !people.loading && !people.error;
  const same = ready ? (people.data ?? []).find((p) => nameKey(p.name) === q) : undefined;
  const exact = same !== undefined;

  async function pick(p: Person) {
    setBusy(true);
    try {
      await onPick(p);
      onClose();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }
  async function create() {
    if (!ready || q === '') return;
    if (same) {
      await pick(same);
      return;
    }
    setBusy(true);
    try {
      const p = await call(api.POST('/people', { body: { name: text.trim() } }));
      await onPick(p);
      onClose();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  return (
    <Dialog title={title} onClose={onClose}>
      <div className="stack">
        <label>
          {t('pickPersonSearch')}
          <input data-testid="picker-search" value={text} onChange={(e) => setText(e.target.value)} dir="auto" maxLength={200} />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <ul className="plain picker-people" aria-label={t('pickPerson')}>
          {shown.map((p) => (
            <li key={p.id}>
              <button type="button" data-testid="picker-person" data-person-id={p.id} disabled={busy} onClick={() => void pick(p)}>
                <span dir="auto">{p.name}</span>
              </button>
            </li>
          ))}
        </ul>
        {!ready && !people.error && (
          <p className="hint" role="status" data-testid="picker-loading">
            {t('pickPersonLoading')}
          </p>
        )}
        {people.error !== null && (
          <div className="row wrap" data-testid="picker-load-error">
            <p className="error" role="alert">
              {allowCreate ? t('pickPersonLoadFailed') : errorMessage(people.error)}
            </p>
            <button type="button" data-testid="picker-retry" onClick={people.reload}>
              {t('retry')}
            </button>
          </div>
        )}
        {shown.length === 0 && ready && (!allowCreate || q === '') && <p className="hint">{t('pickPersonNone')}</p>}
        {allowCreate && ready && q !== '' && !exact && (
          <button type="button" data-testid="picker-create" disabled={busy} onClick={() => void create()}>
            <span dir="auto">{t('pickPersonCreate', { name: text.trim() })}</span>
          </button>
        )}
      </div>
    </Dialog>
  );
}
