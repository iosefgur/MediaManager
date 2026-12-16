import { useEffect, useRef, useState } from 'react';

import { t, type StringKey } from '../i18n/strings';
import { generateTheme, normalizeHex, type ThemeMode, type TintStrength } from '../lib/themeGen';
import {
  copyName,
  MAX_NAME,
  MAX_SAVED_THEMES,
  nameProblem,
  newThemeId,
  READY_THEMES,
  STANDARD_SWATCH,
  swatchOf,
  type NameProblem,
  type SavedTheme,
  type StandardTheme,
} from '../lib/themes';
import { applySavedTheme, applyVars, loadPrefs, savePrefs, type Prefs } from '../platform/prefs';
import { useUi } from '../state/ui';
import { Dialog } from './Dialog';

interface Draft {
  id: string | null;
  name: string;
  hex: string;
  mode: ThemeMode;
  strength: TintStrength;
  contrast: boolean;
}

const STRENGTH_LABEL: Record<TintStrength, StringKey> = { none: 'themeStrengthNone', little: 'themeStrengthLittle', strong: 'themeStrengthStrong' };
const STANDARD: { id: StandardTheme; label: StringKey }[] = [
  { id: 'dark', label: 'themeDark' },
  { id: 'light', label: 'themeLight' },
  { id: 'auto', label: 'themeAuto' },
];

function Swatch({ colours }: { colours: readonly string[] }) {
  return (
    <span className="theme-swatch" aria-hidden="true">
      {colours.map((c, i) => (
        <i key={i} style={{ background: c }} />
      ))}
    </span>
  );
}

const problemText = (p: NameProblem) => t(p, { max: MAX_NAME });

/** View > Theme > Customise: choose, make, rename, copy and delete themes. The theme being edited shows in the whole app. */
export function ThemesDialog() {
  const open = useUi((s) => s.themesOpen);
  const setOpen = useUi((s) => s.setThemes);
  if (!open) return null;
  return <ThemesWindow onClose={() => setOpen(false)} />;
}

export function ThemesWindow({ onClose }: { onClose: () => void }) {
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs());
  const [draft, setDraft] = useState<Draft | null>(null);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const box = useRef<HTMLDivElement>(null);
  // Where focus goes after the next render, so it never falls to the page when a control goes away.
  const focusNext = useRef<string | null>(null);
  const row = (id: string, part: string) => `[data-testid="theme-row-${id}"] [data-act="${part}"]`;
  const saved = prefs.customThemes;
  const readyNames = READY_THEMES.map((r) => t(r.nameKey));
  const current = prefs.themeId && (READY_THEMES.some((r) => r.id === prefs.themeId) || saved.some((s) => s.id === prefs.themeId)) ? prefs.themeId : null;
  const isStandardInUse = (id: StandardTheme) => !current && prefs.theme === id;

  // Whatever happens, the saved choice is on the page when this window goes.
  useEffect(() => () => applySavedTheme(), []);

  // The live preview: the whole app shows the colours while the base colour is valid.
  const hexOk = draft ? normalizeHex(draft.hex) : null;
  const previewKey = draft && hexOk ? `${hexOk}|${draft.mode}|${draft.strength}|${draft.contrast}` : '';
  useEffect(() => {
    if (!previewKey) return;
    const [base, mode, strength, contrast] = previewKey.split('|') as [string, ThemeMode, TintStrength, string];
    applyVars(generateTheme({ base, mode, strength, contrast: contrast === 'true' ? 'high' : 'normal' }), mode);
  }, [previewKey]);

  // After switching between the list and the editor, focus goes to the first control of the new view.
  const view = draft ? 'edit' : 'list';
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    box.current?.querySelector<HTMLElement>('[data-first]')?.focus();
  }, [view]);

  // Declared after the view effect, so it wins when both want the focus.
  useEffect(() => {
    const want = focusNext.current;
    if (!want) return;
    focusNext.current = null;
    box.current?.querySelector<HTMLElement>(want)?.focus();
  });

  function change(patch: Partial<Prefs>): Prefs {
    const next = savePrefs(patch);
    setPrefs(next);
    applySavedTheme(next);
    return next;
  }

  const useStandard = (id: StandardTheme) => {
    focusNext.current = `[data-testid="std-${id}"] [data-act="inuse"]`;
    change({ theme: id, themeId: undefined });
  };
  const useTheme = (id: string, mode: ThemeMode) => {
    focusNext.current = `[data-testid="theme-row-${id}"] [data-act="inuse"]`;
    change({ theme: mode, themeId: id });
  };

  function startEdit(theme: SavedTheme | null) {
    setMessage('');
    setDraft(
      theme
        ? { id: theme.id, name: theme.name, hex: theme.base, mode: theme.mode, strength: theme.strength, contrast: theme.contrast === 'high' }
        : { id: null, name: copyName(t('themeNewName'), saved, readyNames), hex: '#3a6df0', mode: 'dark', strength: 'little', contrast: false },
    );
  }

  function cancelEdit() {
    focusNext.current = draft?.id ? row(draft.id, 'edit') : '[data-act="new"]';
    setDraft(null);
    applySavedTheme(loadPrefs());
  }

  const draftProblem = draft ? nameProblem(draft.name, saved, draft.id, readyNames) : null;
  const atLimit = draft?.id === null && saved.length >= MAX_SAVED_THEMES;

  function saveDraft() {
    if (!draft || !hexOk || draftProblem || atLimit) return;
    const id = draft.id ?? newThemeId();
    const theme: SavedTheme = { id, name: draft.name.trim().replace(/\s+/g, ' '), base: hexOk, mode: draft.mode, strength: draft.strength };
    if (draft.contrast) theme.contrast = 'high';
    const list = draft.id ? saved.map((s) => (s.id === id ? theme : s)) : [...saved, theme];
    // A new theme, or the one in use, shows at once; editing another theme leaves the one in use alone.
    change(draft.id && current !== id ? { customThemes: list } : { customThemes: list, theme: theme.mode, themeId: id });
    setMessage(t('themeSaved', { name: theme.name }));
    focusNext.current = row(id, 'edit');
    setDraft(null);
  }

  function copy(name: string, spec: { base: string; mode: ThemeMode; strength: TintStrength; contrast?: string }) {
    if (saved.length >= MAX_SAVED_THEMES) {
      setMessage(t('themeLimit', { max: MAX_SAVED_THEMES }));
      return;
    }
    const theme: SavedTheme = { id: newThemeId(), name: copyName(name, saved, readyNames), base: spec.base, mode: spec.mode, strength: spec.strength };
    if (spec.contrast === 'high') theme.contrast = 'high';
    change({ customThemes: [...saved, theme] });
    setMessage(t('themeSaved', { name: theme.name }));
  }

  function rename() {
    if (!renaming || nameProblem(renaming.name, saved, renaming.id, readyNames)) return;
    change({ customThemes: saved.map((s) => (s.id === renaming.id ? { ...s, name: renaming.name.trim().replace(/\s+/g, ' ') } : s)) });
    focusNext.current = row(renaming.id, 'rename');
    setRenaming(null);
  }

  function stopRename(id: string) {
    focusNext.current = row(id, 'rename');
    setRenaming(null);
  }

  function stopDelete(id: string) {
    focusNext.current = row(id, 'delete');
    setDeleting(null);
  }

  function remove(theme: SavedTheme) {
    const inUse = current === theme.id;
    const at = saved.findIndex((s) => s.id === theme.id);
    const near = saved[at + 1] ?? saved[at - 1];
    focusNext.current = near ? row(near.id, 'rename') : '[data-act="new"]';
    change({ customThemes: saved.filter((s) => s.id !== theme.id), ...(inUse ? { theme: theme.mode, themeId: undefined } : {}) });
    setDeleting(null);
  }

  const renameProblem = renaming ? nameProblem(renaming.name, saved, renaming.id, readyNames) : null;

  return (
    <Dialog title={t('themeWindowTitle')} onEscape={draft ? cancelEdit : deleting ? () => stopDelete(deleting) : undefined} onClose={() => { applySavedTheme(loadPrefs()); onClose(); }} wide>
      <div ref={box} className="themes" data-testid="themes">
        <p className="sr-only" role="status" aria-live="polite">{message}</p>
        {draft ? (
          <form
            className="stack"
            data-testid="theme-editor"
            onSubmit={(e) => {
              e.preventDefault();
              saveDraft();
            }}
          >
            <label>
              {t('themeName')}
              <input
                data-first
                dir="auto"
                value={draft.name}
                aria-invalid={draftProblem ? true : undefined}
                aria-describedby="theme-name-err"
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </label>
            <p id="theme-name-err" className="error" role={draftProblem ? 'alert' : undefined} data-testid="theme-name-error">
              {draftProblem ? problemText(draftProblem) : ''}
            </p>
            <div className="row">
              <label className="theme-color">
                {t('themeBase')}
                <span className="row">
                  <input
                    type="color"
                    aria-label={t('themeBasePicker')}
                    value={hexOk ?? '#000000'}
                    onChange={(e) => setDraft({ ...draft, hex: e.target.value })}
                  />
                  <input
                    dir="ltr"
                    className="theme-hex"
                    aria-label={t('themeBaseHex')}
                    aria-invalid={hexOk ? undefined : true}
                    aria-describedby="theme-hex-err"
                    value={draft.hex}
                    maxLength={7}
                    spellCheck={false}
                    onChange={(e) => setDraft({ ...draft, hex: e.target.value })}
                  />
                </span>
              </label>
              <fieldset className="theme-opts">
                <legend>{t('themeMode')}</legend>
                {(['dark', 'light'] as const).map((m) => (
                  <label key={m} className="check">
                    <input type="radio" name="theme-mode" checked={draft.mode === m} onChange={() => setDraft({ ...draft, mode: m })} />
                    {t(m === 'dark' ? 'themeDark' : 'themeLight')}
                  </label>
                ))}
              </fieldset>
              <fieldset className="theme-opts">
                <legend>{t('themeStrength')}</legend>
                {(['none', 'little', 'strong'] as const).map((s) => (
                  <label key={s} className="check">
                    <input type="radio" name="theme-strength" checked={draft.strength === s} onChange={() => setDraft({ ...draft, strength: s })} />
                    {t(STRENGTH_LABEL[s])}
                  </label>
                ))}
              </fieldset>
            </div>
            <p id="theme-hex-err" className="error" role={hexOk ? undefined : 'alert'} data-testid="theme-hex-error">
              {hexOk ? '' : t('themeBaseBad')}
            </p>
            <label className="check">
              <input type="checkbox" checked={draft.contrast} onChange={(e) => setDraft({ ...draft, contrast: e.target.checked })} />
              {t('themeHighContrast')}
            </label>
            <section aria-label={t('themePreview')} className="theme-sample" data-testid="theme-sample">
              <h3>{t('themePreview')}</h3>
              <p className="hint">{t('themePreviewHint')}</p>
              <div className="row">
                <button type="button" tabIndex={-1}>{t('themeSampleButton')}</button>
                <button type="button" className="primary" tabIndex={-1}>{t('themeSamplePrimary')}</button>
                <span className="chip">{t('themeSampleChip')}</span>
                <span className="theme-sample-sel" dir="auto">{t('themeSampleRow')}</span>
              </div>
              <p className="note">{t('themeSampleWarning')}</p>
              <p className="error">{t('themeSampleError')}</p>
              <div className="theme-sample-scroll" role="img" aria-label={t('themeSampleScroll')}>
                <div />
              </div>
            </section>
            {atLimit && <p className="error">{t('themeLimit', { max: MAX_SAVED_THEMES })}</p>}
            <div className="row end">
              <button type="button" onClick={cancelEdit}>{t('themeCancel')}</button>
              <button type="submit" className="primary" disabled={!hexOk || !!draftProblem || atLimit}>{t('themeSave')}</button>
            </div>
          </form>
        ) : (
          <div className="stack">
            <section aria-label={t('themeStandardGroup')}>
              <h3>{t('themeStandardGroup')}</h3>
              <ul className="plain theme-list">
                {STANDARD.map((s) => (
                  <li key={s.id} className="theme-row" data-testid={`std-${s.id}`}>
                    <Swatch colours={STANDARD_SWATCH[s.id]} />
                    <span className="theme-name" dir="auto">{t(s.label)}</span>
                    {isStandardInUse(s.id) ? (
                      <span className="pill ok" tabIndex={-1} data-act="inuse">{t('themeInUse')}</span>
                    ) : (
                      <button type="button" aria-label={t('themeActionOn', { action: t('themeUse'), name: t(s.label) })} onClick={() => useStandard(s.id)}>{t('themeUse')}</button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
            <section aria-label={t('themeReadyGroup')}>
              <h3>{t('themeReadyGroup')}</h3>
              <ul className="plain theme-list">
                {READY_THEMES.map((r) => (
                  <li key={r.id} className="theme-row" data-testid={`theme-row-${r.id}`}>
                    <Swatch colours={swatchOf(r.spec)} />
                    <span className="theme-name" dir="auto">{t(r.nameKey)}</span>
                    {current === r.id ? (
                      <span className="pill ok" tabIndex={-1} data-act="inuse">{t('themeInUse')}</span>
                    ) : (
                      <button type="button" aria-label={t('themeActionOn', { action: t('themeUse'), name: t(r.nameKey) })} onClick={() => useTheme(r.id, r.spec.mode)}>{t('themeUse')}</button>
                    )}
                    <button type="button" aria-label={t('themeActionOn', { action: t('themeCopy'), name: t(r.nameKey) })} onClick={() => copy(t(r.nameKey), r.spec)}>{t('themeCopy')}</button>
                  </li>
                ))}
              </ul>
            </section>
            <section aria-label={t('themeSavedGroup')}>
              <h3>{t('themeSavedGroup')}</h3>
              {saved.length === 0 && <p className="hint">{t('themeNone')}</p>}
              <ul className="plain theme-list" data-testid="theme-saved">
                {saved.map((s) => (
                  <li key={s.id} className="theme-row" data-testid={`theme-row-${s.id}`}>
                    <Swatch colours={swatchOf(s)} />
                    {renaming?.id === s.id ? (
                      <span className="theme-rename">
                        <input
                          data-first
                          data-act="input"
                          dir="auto"
                          aria-label={t('themeActionOn', { action: t('themeRename'), name: s.name })}
                          aria-invalid={renameProblem ? true : undefined}
                          value={renaming.name}
                          onChange={(e) => setRenaming({ id: s.id, name: e.target.value })}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              rename();
                            } else if (e.key === 'Escape') {
                              e.stopPropagation();
                              stopRename(s.id);
                            }
                          }}
                        />
                        <button type="button" className="primary" disabled={!!renameProblem} onClick={rename}>{t('themeSave')}</button>
                        <button type="button" onClick={() => stopRename(s.id)}>{t('themeCancel')}</button>
                        {renameProblem && <span className="error" role="alert">{problemText(renameProblem)}</span>}
                      </span>
                    ) : deleting === s.id ? (
                      <span className="theme-rename" role="group" aria-label={t('themeDeleteAsk', { name: s.name })}>
                        <span dir="auto">
                          {t('themeDeleteAsk', { name: s.name })} {current === s.id ? t('themeDeleteInUse', { mode: t(s.mode === 'dark' ? 'themeDark' : 'themeLight') }) : ''}
                        </span>
                        <button type="button" className="danger" data-first data-act="confirm" onClick={() => remove(s)}>{t('themeDeleteYes')}</button>
                        <button type="button" onClick={() => stopDelete(s.id)}>{t('themeCancel')}</button>
                      </span>
                    ) : (
                      <>
                        <span className="theme-name" dir="auto">{s.name}</span>
                        {current === s.id ? (
                          <span className="pill ok" tabIndex={-1} data-act="inuse">{t('themeInUse')}</span>
                        ) : (
                          <button type="button" aria-label={t('themeActionOn', { action: t('themeUse'), name: s.name })} onClick={() => useTheme(s.id, s.mode)}>{t('themeUse')}</button>
                        )}
                        <button type="button" aria-label={t('themeActionOn', { action: t('themeRename'), name: s.name })} data-act="rename" onClick={() => { focusNext.current = row(s.id, 'input'); setRenaming({ id: s.id, name: s.name }); }}>{t('themeRename')}</button>
                        <button type="button" aria-label={t('themeActionOn', { action: t('themeEdit'), name: s.name })} data-act="edit" onClick={() => startEdit(s)}>{t('themeEdit')}</button>
                        <button type="button" aria-label={t('themeActionOn', { action: t('themeCopy'), name: s.name })} onClick={() => copy(s.name, s)}>{t('themeCopy')}</button>
                        <button type="button" className="danger" data-act="delete" aria-label={t('themeActionOn', { action: t('themeDelete'), name: s.name })} onClick={() => { focusNext.current = row(s.id, 'confirm'); setRenaming(null); setDeleting(s.id); }}>{t('themeDelete')}</button>
                      </>
                    )}
                  </li>
                ))}
              </ul>
              {message && <p className="hint" aria-hidden="true">{message}</p>}
            </section>
            <div className="row end">
              <button type="button" data-first data-act="new" data-autofocus onClick={() => startEdit(null)} disabled={saved.length >= MAX_SAVED_THEMES} title={saved.length >= MAX_SAVED_THEMES ? t('themeLimit', { max: MAX_SAVED_THEMES }) : undefined}>
                {t('themeNew')}
              </button>
              <button type="button" className="primary" onClick={() => { applySavedTheme(loadPrefs()); onClose(); }}>{t('close')}</button>
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}
