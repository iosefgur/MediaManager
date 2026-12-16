import { createPortal } from 'react-dom';
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent, type RefObject } from 'react';

import { t } from '../i18n/strings';
import { addSearch, matchSearches, removeSearch } from '../lib/searchHistory';
import { historyScope, loadSearchHistory, saveSearchHistory } from '../platform/searchHistory';
import { useBrowse } from '../state/browse';
import { useSession } from '../state/session';

/**
 * The search box with the list of earlier searches (a combobox with a listbox). Only searches that
 * were submitted are kept, per server and account, on this PC.
 */
export function SearchBox({ inputRef }: { inputRef: RefObject<HTMLInputElement | null> }) {
  const server = useSession((s) => s.server);
  const userId = useSession((s) => s.user?.id);
  const scope = historyScope(server, userId);
  const setSearch = useBrowse((s) => s.setSearch);
  const active = useBrowse((s) => s.search);
  const [text, setText] = useState(active);
  const [history, setHistory] = useState<string[]>(() => loadSearchHistory(scope));
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(-1);
  // Only typing narrows the list: the box still holds the last search when it is opened.
  const [typed, setTyped] = useState(false);
  const [place, setPlace] = useState<{ top: number; start: number; width: number; rtl: boolean } | null>(null);
  const popup = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const id = useId();
  const listId = `${id}-list`;

  // The text box follows the search when the history goes back to another one.
  useEffect(() => {
    setText(active);
    setTyped(false);
  }, [active]);
  // Another account or server: its own list, and nothing of the previous one.
  useEffect(() => {
    setHistory(loadSearchHistory(scope));
    setOpen(false);
  }, [scope]);

  const shown = useMemo(() => matchSearches(history, typed ? text : ''), [history, text, typed]);
  const visible = open && history.length > 0 && shown.length > 0;
  // The list sits outside the top bar (which clips its content), under the box, and follows its place.
  useLayoutEffect(() => {
    if (!visible) return;
    const put = () => {
      const el = inputRef.current;
      if (!el) return;
      const r = el.getBoundingClientRect();
      const rtl = getComputedStyle(el).direction === 'rtl';
      const width = Math.min(Math.max(r.width, 260), window.innerWidth - 16);
      const start = rtl ? Math.min(Math.max(8, window.innerWidth - r.right), window.innerWidth - width - 8) : Math.min(Math.max(8, r.left), window.innerWidth - width - 8);
      setPlace({ top: r.bottom + 2, start, width, rtl });
    };
    put();
    window.addEventListener('resize', put);
    return () => window.removeEventListener('resize', put);
  }, [visible, inputRef]);
  const optionId = (i: number) => `${id}-opt-${i}`;

  function commit(next: string[]) {
    setHistory(next);
    saveSearchHistory(scope, next);
  }

  function run(query: string) {
    const q = query.trim();
    setText(q);
    setOpen(false);
    setCursor(-1);
    setTyped(false);
    if (q && scope) commit(addSearch(history, q));
    setSearch(q);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    run(cursor >= 0 && shown[cursor] !== undefined && visible ? shown[cursor]! : text);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (history.length === 0 || shown.length === 0) return;
      e.preventDefault();
      if (!visible) {
        setOpen(true);
        setCursor(e.key === 'ArrowDown' ? 0 : shown.length - 1);
        return;
      }
      const step = e.key === 'ArrowDown' ? 1 : -1;
      // -1 (the text itself) is part of the cycle, so the arrows can leave the list again.
      setCursor((c) => ((c + 1 + step + shown.length + 1) % (shown.length + 1)) - 1);
    } else if (e.key === 'Escape' && visible) {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      setCursor(-1);
      setTyped(false);
    } else if (e.key === 'Delete' && visible && cursor >= 0 && shown[cursor] !== undefined) {
      e.preventDefault();
      commit(removeSearch(history, shown[cursor]!));
      setCursor(-1);
    }
  }

  function remove(entry: string) {
    commit(removeSearch(history, entry));
    setCursor(-1);
    inputRef.current?.focus();
  }

  function clearAll() {
    commit([]);
    setOpen(false);
    inputRef.current?.focus();
  }

  return (
    <form role="search" className="search" onSubmit={submit}>
      <div
        className="search-box"
        ref={box}
        onBlur={(e) => {
          const to = e.relatedTarget as Node | null;
          if (!box.current?.contains(to) && !popup.current?.contains(to)) {
            setOpen(false);
            setCursor(-1);
            setTyped(false);
          }
        }}
      >
        <input
          ref={inputRef}
          type="search"
          role="combobox"
          aria-label={t('search')}
          aria-expanded={visible}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={visible && cursor >= 0 ? optionId(cursor) : undefined}
          placeholder={t('searchPlaceholder')}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setTyped(true);
            setOpen(true);
            setCursor(-1);
          }}
          onFocus={() => setOpen(true)}
          onClick={() => setOpen(true)}
          onKeyDown={onKeyDown}
          dir="auto"
          maxLength={300}
          autoComplete="off"
          data-testid="search-input"
        />
        {visible &&
          createPortal(
          <div
            className="search-history"
            data-testid="search-history"
            ref={popup}
            dir={place?.rtl ? 'rtl' : undefined}
            style={place ? { top: place.top, width: place.width, ...(place.rtl ? { right: place.start } : { left: place.start }) } : { visibility: 'hidden' }}
          >
            <ul id={listId} role="listbox" aria-label={t('searchHistory')} className="plain">
              {shown.map((entry, i) => (
                <li key={entry} role="presentation" className={i === cursor ? 'current' : undefined}>
                  <div
                    id={optionId(i)}
                    role="option"
                    aria-selected={i === cursor}
                    data-testid="search-history-item"
                    dir="auto"
                    className="sh-text"
                    tabIndex={-1}
                    onKeyDown={(e) => e.key === 'Enter' && run(entry)}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => run(entry)}
                  >
                    {entry}
                  </div>
                  <button type="button" className="sh-remove" data-testid="search-history-remove" aria-label={t('searchHistoryRemove', { text: entry })} title={t('searchHistoryRemove', { text: entry })} onClick={() => remove(entry)}>
                    ×
                  </button>
                </li>
              ))}
            </ul>
            <button type="button" className="sh-clear" data-testid="search-history-clear" onClick={clearAll}>
              {t('searchHistoryClear')}
            </button>
          </div>,
          document.body,
        )}
      </div>
      <button type="submit" className="bar-btn" aria-label={t('search')} title={t('search')}>
        ⌕
      </button>
    </form>
  );
}
