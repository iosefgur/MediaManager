import { useEffect, useId, useRef, useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage, isAbort } from '../api/errors';
import type { Tag } from '../api/types';
import { t } from '../i18n/strings';
import { toastError } from '../state/toast';

interface Props {
  onPick: (tag: Tag) => void;
  allowCreate?: boolean;
  placeholder?: string;
  label: string;
  skipIds?: number[];
  inputRef?: React.Ref<HTMLInputElement>;
}

type Option = { kind: 'tag'; tag: Tag } | { kind: 'create'; name: string };

/** Type to search tags by name (Hebrew works); optionally create a new one. */
export function TagPicker({ onPick, allowCreate, placeholder, label, skipIds = [], inputRef }: Props) {
  const [text, setText] = useState('');
  const [found, setFound] = useState<{ q: string; tags: Tag[] }>({ q: '', tags: [] });
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    const controller = new AbortController();
    const q = text.trim();
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      call(api.GET('/tags', { params: { query: { q: q || undefined, limit: 12 } }, signal: controller.signal }))
        .then((r) => setFound({ q, tags: r.items }))
        .catch((e) => {
          if (!isAbort(e)) setFound({ q, tags: [] });
        });
    }, 150);
    return () => {
      clearTimeout(timer.current);
      controller.abort();
    };
  }, [text]);

  const name = text.trim();
  // Suggestions that answer an older text are never offered, so a quick Enter cannot take a stale first row.
  const fresh = found.q === name;
  const tags = fresh ? found.tags : [];
  const options: Option[] = tags.filter((x) => !skipIds.includes(x.id)).map((tag) => ({ kind: 'tag', tag }));
  if (fresh && allowCreate && name && !tags.some((x) => x.name.toLowerCase() === name.toLowerCase())) {
    options.push({ kind: 'create', name });
  }

  async function choose(option: Option | undefined) {
    if (!option) return;
    try {
      if (option.kind === 'tag') onPick(option.tag);
      else {
        const tag = await call(api.POST('/tags', { body: { name: option.name } }));
        onPick(tag);
      }
      setText('');
      setOpen(false);
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setOpen(true);
      setActive((a) => Math.min(options.length - 1, a + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((a) => Math.max(0, a - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      // With no suggestion highlighted, Enter takes an exact match or creates.
      void choose(options[active] ?? options[0]);
    } else if (e.key === 'Escape' && open) {
      e.stopPropagation();
      setOpen(false);
    }
  }

  return (
    <div className="picker">
      <input
        ref={inputRef}
        role="combobox"
        aria-label={label}
        aria-expanded={open && options.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && options[active] ? `${listId}-${active}` : undefined}
        value={text}
        placeholder={placeholder}
        dir="auto"
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={onKeyDown}
      />
      {open && options.length > 0 && (
        <ul id={listId} role="listbox" className="picker-list">
          {options.map((o, i) => (
            // Keyboard use goes through the input; the options are for the pointer.
            <li
              key={o.kind === 'tag' ? o.tag.id : `new:${o.name}`}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? 'active' : ''}
              dir="auto"
              onMouseDown={(e) => {
                e.preventDefault();
                void choose(o);
              }}
            >
              {o.kind === 'tag' ? (
                <>
                  <span>{o.tag.name}</span>
                  <span className="count">{o.tag.asset_count}</span>
                </>
              ) : (
                t('tagCreate', { name: o.name })
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
