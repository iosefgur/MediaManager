import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { t } from '../i18n/strings';
import { closeMenu, useContextMenu, type MenuItem } from '../state/contextMenu';

const usable = (i: MenuItem) => !i.separator && !i.disabled;

/** One level of a menu. Submenus open to the side and use the same component. */
function MenuList({ items, x, y, depth, onDone, onBack, parentRef }: { items: MenuItem[]; x: number; y: number; depth: number; onDone: () => void; onBack?: () => void; parentRef?: HTMLElement | null }) {
  const ref = useRef<HTMLUListElement>(null);
  const [pos, setPos] = useState({ left: x, top: y });
  const [openSub, setOpenSub] = useState<string | null>(null);
  const [active, setActive] = useState(() => items.findIndex(usable));

  // Keep the menu on screen: flip a submenu to the other side, move a tall menu up.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    let left = x;
    let top = y;
    if (left + r.width > window.innerWidth - 4) left = parentRef ? parentRef.getBoundingClientRect().left - r.width : window.innerWidth - r.width - 4;
    if (top + r.height > window.innerHeight - 4) top = Math.max(4, window.innerHeight - r.height - 4);
    setPos({ left: Math.max(4, left), top: Math.max(4, top) });
  }, [x, y, parentRef]);

  // Focus follows the active item. While a submenu is open it holds the focus, so this waits until it closes.
  useEffect(() => {
    if (active >= 0 && !openSub) ref.current?.querySelector<HTMLElement>(`:scope > li > [data-index="${active}"]`)?.focus();
  }, [active, openSub]);

  function step(from: number, d: 1 | -1): number {
    for (let k = 1; k <= items.length; k++) {
      const i = (from + d * k + items.length * 2) % items.length;
      if (usable(items[i]!)) return i;
    }
    return from;
  }

  function onKeyDown(e: React.KeyboardEvent) {
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const into = rtl ? 'ArrowLeft' : 'ArrowRight';
    const out = rtl ? 'ArrowRight' : 'ArrowLeft';
    const item = items[active];
    if (e.key === 'ArrowDown') setActive(step(active, 1));
    else if (e.key === 'ArrowUp') setActive(step(active, -1));
    else if (e.key === 'Home') setActive(items.findIndex(usable));
    else if (e.key === 'End') setActive(items.length - 1 - [...items].reverse().findIndex(usable));
    else if (e.key === into && item?.submenu && !item.disabled) setOpenSub(item.id);
    else if ((e.key === out || e.key === 'Escape') && depth > 0) onBack?.();
    else if ((e.key === 'Enter' || e.key === ' ') && item && !item.disabled) {
      if (item.submenu) setOpenSub(item.id);
      else {
        onDone();
        item.onSelect?.();
      }
    } else {
      // Other keys do nothing, and must not reach the page behind the menu.
      e.stopPropagation();
      return;
    }
    e.preventDefault();
    e.stopPropagation();
  }

  return (
    // A menu is a keyboard widget; the keys are handled here for all of its items.
    <ul ref={ref} className={`ctx-menu${depth > 0 ? ' sub' : ''}${items.length > 9 && !items.some((i) => i.submenu) ? ' scroll' : ''}`} role="menu" data-testid={depth === 0 ? 'ctx-menu' : 'ctx-submenu'} style={{ left: pos.left, top: pos.top }} onKeyDown={onKeyDown}>
      {items.map((item, i) =>
        item.separator ? (
          <li key={item.id} role="separator" className="ctx-sep" />
        ) : (
          <li key={item.id} role="none" className="ctx-li">
            <button
              type="button"
              role={item.checked !== undefined ? 'menuitemcheckbox' : 'menuitem'}
              aria-checked={item.checked}
              aria-haspopup={item.submenu ? 'menu' : undefined}
              aria-expanded={item.submenu ? openSub === item.id : undefined}
              aria-disabled={item.disabled || undefined}
              tabIndex={i === active ? 0 : -1}
              data-index={i}
              data-testid={`ctx-${item.id}`}
              className={`ctx-item${item.danger ? ' danger' : ''}`}
              onMouseEnter={() => {
                if (item.disabled) return;
                setActive(i);
                setOpenSub(item.submenu ? item.id : null);
              }}
              onClick={(e) => {
                e.stopPropagation();
                if (item.disabled) return;
                if (item.submenu) {
                  setOpenSub(item.id);
                  return;
                }
                onDone();
                item.onSelect?.();
              }}
            >
              <span className="ctx-check" aria-hidden="true">{item.checked ? '✓' : ''}</span>
              {item.swatch && (
                <span className="ctx-swatch" aria-hidden="true">
                  {item.swatch.map((c, k) => (
                    <i key={k} style={{ background: c }} />
                  ))}
                </span>
              )}
              <span className="ctx-label" dir="auto">{item.label}</span>
              {item.hint && <span className="ctx-hint">{item.hint}</span>}
              {item.submenu && <span className="ctx-arrow" aria-hidden="true">›</span>}
            </button>
            {item.submenu && openSub === item.id && (
              <SubMenu items={item.submenu} depth={depth + 1} onDone={onDone} onBack={() => setOpenSub(null)} />
            )}
          </li>
        ),
      )}
    </ul>
  );
}

function SubMenu({ items, depth, onDone, onBack }: { items: MenuItem[]; depth: number; onDone: () => void; onBack: () => void }) {
  const anchor = useRef<HTMLSpanElement>(null);
  const [rect, setRect] = useState<DOMRect | null>(null);
  useLayoutEffect(() => {
    const li = anchor.current?.parentElement;
    if (li) setRect(li.getBoundingClientRect());
  }, []);
  return (
    <>
      <span ref={anchor} hidden />
      {rect && <MenuList items={items} x={rect.right - 2} y={rect.top - 4} depth={depth} onDone={onDone} onBack={onBack} parentRef={anchor.current?.parentElement} />}
    </>
  );
}

/** The one context menu of the app. Open it with `showMenu` from the state module. */
export function ContextMenu() {
  const at = useContextMenu((s) => s.at);
  const items = useContextMenu((s) => s.items);
  const returnTo = useContextMenu((s) => s.returnTo);

  useEffect(() => {
    if (!at) return;
    const away = (e: Event) => {
      if (!(e.target as HTMLElement | null)?.closest?.('.ctx-menu')) closeMenu();
    };
    const onKey = (e: KeyboardEvent) => {
      // In a submenu, Esc goes back to the parent item (the submenu handles it); anywhere else it closes the menu.
      if (e.key === 'Escape') {
        if ((document.activeElement as HTMLElement | null)?.closest?.('.ctx-menu.sub')) return;
        e.preventDefault();
        e.stopPropagation();
        closeMenu();
      } else if (e.key === 'Tab') {
        e.preventDefault();
      }
    };
    const shut = () => closeMenu();
    // Captured, so a click on the page closes the menu before the page reacts, and Esc does not also close the viewer.
    window.addEventListener('mousedown', away, true);
    window.addEventListener('contextmenu', away, true);
    window.addEventListener('wheel', shut, { capture: true, passive: true });
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('blur', shut);
    window.addEventListener('resize', shut);
    return () => {
      window.removeEventListener('mousedown', away, true);
      window.removeEventListener('contextmenu', away, true);
      window.removeEventListener('wheel', shut, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('blur', shut);
      window.removeEventListener('resize', shut);
      // Back to where the keyboard was, if it was somewhere sensible.
      if (returnTo && document.contains(returnTo)) returnTo.focus({ preventScroll: true });
    };
  }, [at, returnTo]);

  if (!at) return null;
  return (
    <div className="ctx-layer" role="presentation" aria-label={t('contextMenu')}>
      <MenuList items={items} x={at.x} y={at.y} depth={0} onDone={closeMenu} />
    </div>
  );
}
