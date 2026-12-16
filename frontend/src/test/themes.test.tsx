import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { ContextMenu } from '../components/ContextMenu';
import { themeMenu } from '../components/themeMenu';
import { ThemesWindow } from '../components/ThemesDialog';
import { MAX_SAVED_THEMES, nameProblem, normalizeSaved, copyName, READY_THEMES, resolveTheme, type SavedTheme } from '../lib/themes';
import { applySavedTheme, loadPrefs, savePrefs } from '../platform/prefs';
import { closeMenu, useContextMenu } from '../state/contextMenu';

const KEY = 'mm.prefs.v1';
const mk = (n: number, over: Partial<SavedTheme> = {}): SavedTheme => ({ id: `my:${n}`, name: `Theme ${n}`, base: '#3a6df0', mode: 'dark', strength: 'little', ...over });
const root = document.documentElement;
const dataTheme = () => root.dataset['theme'];

beforeEach(() => {
  localStorage.clear();
  root.removeAttribute('style');
  root.dataset['theme'] = 'dark';
});
afterEach(() => {
  closeMenu();
  document.body.innerHTML = '';
});

describe('theme storage', () => {
  it('keeps an old choice working and starts with no saved themes', () => {
    localStorage.setItem(KEY, JSON.stringify({ theme: 'light', themeSet: true }));
    const p = loadPrefs();
    expect(p.theme).toBe('light');
    expect(p.customThemes).toEqual([]);
    expect(p.themeId).toBeUndefined();
    applySavedTheme(p);
    expect(dataTheme()).toBe('light');
    expect(root.style.getPropertyValue('--bg')).toBe('');
  });

  it('ignores broken entries, repeated names and everything past the limit', () => {
    const good = mk(1);
    const raw = [
      good,
      null,
      7,
      'x',
      { ...mk(2), base: 'blue' },
      { ...mk(3), mode: 'sepia' },
      { ...mk(4), strength: 'huge' },
      { ...mk(5), name: '   ' },
      { ...mk(6), name: 'x'.repeat(41) },
      { ...mk(7), id: 'ready:forest' },
      { ...mk(8), name: 'THEME 1' },
      { ...mk(9), id: 'my:1' },
      { ...mk(10), base: '#ABC' },
    ];
    const list = normalizeSaved(raw);
    expect(list.map((x) => x.id)).toEqual(['my:1', 'my:10']);
    expect(list[1]!.base).toBe('#aabbcc');
    expect(normalizeSaved('nonsense')).toEqual([]);
    const many = normalizeSaved(Array.from({ length: 80 }, (_, i) => mk(i)));
    expect(many).toHaveLength(MAX_SAVED_THEMES);
  });

  it('does not stop loading when the stored data is garbage, and falls back for an unknown theme id', () => {
    localStorage.setItem(KEY, JSON.stringify({ theme: 'dark', themeSet: true, themeId: 'my:gone', customThemes: { a: 1 } }));
    const p = loadPrefs();
    expect(p.customThemes).toEqual([]);
    expect(resolveTheme(p.theme, p.themeId, p.customThemes)).toEqual({ kind: 'standard', theme: 'dark' });
    localStorage.setItem(KEY, '{not json');
    expect(() => applySavedTheme()).not.toThrow();
    expect(dataTheme()).toBe('dark');
  });

  it('computes colours on load for a ready-made and a saved theme, and a standard choice clears them', () => {
    savePrefs({ theme: 'dark', themeId: READY_THEMES[0]!.id });
    applySavedTheme();
    expect(dataTheme()).toBe('custom');
    expect(root.style.getPropertyValue('--bg')).toMatch(/^#[0-9a-f]{6}$/);
    expect(root.style.getPropertyValue('color-scheme')).toBe('dark');
    savePrefs({ theme: 'light', themeId: 'my:1', customThemes: [mk(1, { mode: 'light' })] });
    applySavedTheme();
    expect(root.style.getPropertyValue('color-scheme')).toBe('light');
    savePrefs({ theme: 'auto', themeId: undefined });
    applySavedTheme();
    expect(dataTheme()).toBe('auto');
    expect(root.style.getPropertyValue('--bg')).toBe('');
  });
});

describe('theme names', () => {
  const saved = [mk(1, { name: 'Sea' }), mk(2, { name: 'שקיעה' })];
  it('trims, limits to 40 characters, and is unique ignoring case', () => {
    expect(nameProblem('   ', saved, null)).toBe('themeNameEmpty');
    expect(nameProblem('x'.repeat(41), saved, null)).toBe('themeNameLong');
    expect(nameProblem('x'.repeat(40), saved, null)).toBeNull();
    expect(nameProblem('  sEa ', saved, null)).toBe('themeNameTaken');
    expect(nameProblem('sea', saved, 'my:1')).toBeNull();
    expect(nameProblem('שקיעה', saved, null)).toBe('themeNameTaken');
    expect(nameProblem('Forest', saved, null, ['forest'])).toBe('themeNameTaken');
    expect(nameProblem('ים', saved, null)).toBeNull();
  });
  it('makes a free copy name within the limit', () => {
    expect(copyName('Sea', saved)).toBe('Sea (2)');
    expect(copyName('Sea', [...saved, mk(3, { name: 'Sea (2)' })])).toBe('Sea (3)');
    expect([...copyName('x'.repeat(40), saved)].length).toBeLessThanOrEqual(40);
  });
});

describe('themes window', () => {
  it('lists the standard, ready-made and saved themes; ready-made ones can be copied, not changed', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' })] });
    render(<ThemesWindow onClose={() => {}} />);
    expect(screen.getByRole('button', { name: 'Use: Forest' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy: Forest' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit: Forest' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete: Forest' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Copy: Forest' }));
    expect(loadPrefs().customThemes.map((c) => c.name)).toEqual(['Sea', 'Forest (2)']);
    expect(loadPrefs().customThemes[1]!.mode).toBe('dark');
  });

  it('uses a theme at once and marks the one in use', async () => {
    render(<ThemesWindow onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Use: Warm sepia' }));
    expect(loadPrefs().themeId).toBe('ready:sepia');
    expect(loadPrefs().theme).toBe('light');
    expect(dataTheme()).toBe('custom');
    expect(screen.queryByRole('button', { name: 'Use: Warm sepia' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Use: Dark' }));
    expect(loadPrefs().themeId).toBeUndefined();
    expect(dataTheme()).toBe('dark');
  });

  it('makes a theme: validates the base colour and the name, previews live, saves and uses it', async () => {
    const onClose = () => {};
    render(<ThemesWindow onClose={onClose} />);
    await userEvent.click(screen.getByRole('button', { name: 'New theme' }));
    const hex = screen.getByLabelText(/Base colour as hex/);
    const save = screen.getByRole('button', { name: 'Save' });
    fireEvent.change(hex, { target: { value: '#00ff00' } });
    const green = root.style.getPropertyValue('--accent');
    expect(dataTheme()).toBe('custom');
    fireEvent.change(hex, { target: { value: '#ff00ff' } });
    expect(root.style.getPropertyValue('--accent')).not.toBe(green);
    fireEvent.change(hex, { target: { value: '#12' } });
    expect(screen.getByTestId('theme-hex-error')).toHaveTextContent('hex colour');
    expect(save).toBeDisabled();
    expect(hex).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(hex, { target: { value: '#ABC' } });
    expect(save).toBeEnabled();
    const name = screen.getByLabelText('Name');
    fireEvent.change(name, { target: { value: '   ' } });
    expect(save).toBeDisabled();
    fireEvent.change(name, { target: { value: 'Forest' } });
    expect(screen.getByTestId('theme-name-error')).toHaveTextContent('already has this name');
    fireEvent.change(name, { target: { value: '  ים שקט  ' } });
    await userEvent.click(screen.getByRole('radio', { name: 'Light' }));
    await userEvent.click(screen.getByRole('radio', { name: 'Strong' }));
    expect(screen.getByTestId('theme-sample')).toBeInTheDocument();
    await userEvent.click(save);
    const p = loadPrefs();
    expect(p.customThemes).toEqual([{ id: p.themeId, name: 'ים שקט', base: '#aabbcc', mode: 'light', strength: 'strong' }]);
    expect(p.theme).toBe('light');
    expect(screen.getByTestId(`theme-row-${p.themeId}`)).toHaveTextContent('In use');
  });

  it('Cancel restores the previous theme, and so does closing', async () => {
    savePrefs({ theme: 'light' });
    applySavedTheme();
    let closed = 0;
    const { unmount } = render(<ThemesWindow onClose={() => closed++} />);
    await userEvent.click(screen.getByRole('button', { name: 'New theme' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#ff0000' } });
    expect(dataTheme()).toBe('custom');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(dataTheme()).toBe('light');
    expect(root.style.getPropertyValue('--bg')).toBe('');
    expect(loadPrefs().customThemes).toEqual([]);
    await userEvent.click(screen.getByRole('button', { name: 'New theme' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#ff0000' } });
    await userEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(closed).toBe(1);
    expect(dataTheme()).toBe('light');
    unmount();
    expect(dataTheme()).toBe('light');
  });

  it('renames with the same rules, and edits a saved theme', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' }), mk(2, { name: 'Sky' })] });
    render(<ThemesWindow onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Rename: Sea' }));
    const input = screen.getByRole('textbox', { name: 'Rename: Sea' });
    await userEvent.clear(input);
    await userEvent.type(input, 'sky');
    expect(screen.getByRole('alert')).toHaveTextContent('already has this name');
    await userEvent.keyboard('{Enter}');
    expect(loadPrefs().customThemes[0]!.name).toBe('Sea');
    await userEvent.clear(input);
    await userEvent.type(input, 'Ocean{Enter}');
    expect(loadPrefs().customThemes[0]!.name).toBe('Ocean');
    await userEvent.click(screen.getByRole('button', { name: 'Edit: Ocean' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#22aa66' } });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    const p = loadPrefs();
    expect(p.customThemes[0]).toMatchObject({ id: 'my:1', name: 'Ocean', base: '#22aa66' });
    expect(p.themeId).toBeUndefined();
    expect(p.customThemes).toHaveLength(2);
  });

  it('asks before deleting, and deleting the theme in use falls back by its mode', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea', mode: 'light' }), mk(2, { name: 'Sky' })], themeId: 'my:1', theme: 'light' });
    applySavedTheme();
    render(<ThemesWindow onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sky' }));
    expect(screen.getByText(/Delete the theme "Sky"\?/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(loadPrefs().customThemes).toHaveLength(2);
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sea' }));
    expect(screen.getByRole('group')).toHaveTextContent('back to Light');
    await userEvent.click(within(screen.getByRole('group')).getByRole('button', { name: 'Delete' }));
    const p = loadPrefs();
    expect(p.customThemes.map((c) => c.id)).toEqual(['my:2']);
    expect(p.themeId).toBeUndefined();
    expect(p.theme).toBe('light');
    expect(dataTheme()).toBe('light');
  });

  it('stops at the limit of saved themes', async () => {
    savePrefs({ customThemes: Array.from({ length: MAX_SAVED_THEMES }, (_, i) => mk(i)) });
    render(<ThemesWindow onClose={() => {}} />);
    expect(screen.getByRole('button', { name: 'New theme' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Copy: Forest' }));
    expect(loadPrefs().customThemes).toHaveLength(MAX_SAVED_THEMES);
  });
});

describe('Theme menu', () => {
  it('lists standard, ready-made and saved themes with swatches, checks the one in use and picks one', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' })], themeId: 'my:1', theme: 'dark' });
    let opened = 0;
    render(<ContextMenu />);
    act(() => useContextMenu.getState().open({ x: 5, y: 5 }, themeMenu(loadPrefs(), () => opened++)));
    const items = screen.getAllByRole('menuitemcheckbox');
    expect(items.map((i) => i.textContent?.replace('✓', ''))).toEqual(['Dark', 'Light', 'Match system', 'Midnight blue', 'Forest', 'Warm sepia', 'Plum', 'Soft grey', 'High contrast dark', 'Sea']);
    expect(items.filter((i) => i.getAttribute('aria-checked') === 'true').map((i) => i.textContent)).toEqual(['✓Sea']);
    expect(items[3]!.querySelectorAll('.ctx-swatch i')).toHaveLength(4);
    expect(screen.getByTestId('ctx-menu')).toHaveClass('scroll');
    await userEvent.click(screen.getByTestId('ctx-theme-ready:plum'));
    expect(loadPrefs().themeId).toBe('ready:plum');
    expect(dataTheme()).toBe('custom');
    act(() => useContextMenu.getState().open({ x: 5, y: 5 }, themeMenu(loadPrefs(), () => opened++)));
    await userEvent.click(screen.getByTestId('ctx-theme-customise'));
    expect(opened).toBe(1);
    act(() => useContextMenu.getState().open({ x: 5, y: 5 }, themeMenu(loadPrefs(), () => opened++)));
    await userEvent.click(screen.getByTestId('ctx-theme-light'));
    expect(loadPrefs()).toMatchObject({ theme: 'light', themeId: undefined });
    expect(dataTheme()).toBe('light');
  });
});

describe('menu keyboard (D1)', () => {
  const menu = () => [
    { id: 'a', label: 'A', onSelect: () => {} },
    { id: 's1', separator: true as const },
    { id: 'b', label: 'B', onSelect: () => {} },
    { id: 'sub', label: 'Sub', submenu: [{ id: 'x', label: 'X', onSelect: () => {} }, { id: 's2', separator: true as const }, { id: 'y', label: 'Y', onSelect: () => {} }] },
    { id: 's3', separator: true as const },
    { id: 'c', label: 'C', onSelect: () => {} },
  ];
  it('visits every item in order across separators, wraps, and opens and leaves a submenu', async () => {
    render(<ContextMenu />);
    act(() => useContextMenu.getState().open({ x: 5, y: 5 }, menu()));
    const on = () => document.activeElement?.getAttribute('data-testid');
    expect(on()).toBe('ctx-a');
    const seen: (string | null | undefined)[] = [];
    for (let i = 0; i < 4; i++) {
      await userEvent.keyboard('{ArrowDown}');
      seen.push(on());
    }
    expect(seen).toEqual(['ctx-b', 'ctx-sub', 'ctx-c', 'ctx-a']);
    await userEvent.keyboard('{ArrowUp}{ArrowUp}');
    expect(on()).toBe('ctx-sub');
    await userEvent.keyboard('{ArrowRight}');
    expect(on()).toBe('ctx-x');
    await userEvent.keyboard('{ArrowDown}');
    expect(on()).toBe('ctx-y');
    await userEvent.keyboard('{ArrowLeft}');
    expect(on()).toBe('ctx-sub');
    expect(screen.queryByTestId('ctx-submenu')).toBeNull();
    await userEvent.keyboard('{Enter}');
    expect(on()).toBe('ctx-x');
    await userEvent.keyboard('{Escape}');
    expect(on()).toBe('ctx-sub');
    expect(screen.getByTestId('ctx-menu')).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('ctx-menu')).toBeNull();
  });
});

describe('themes window focus and Esc (D2, D3, D4)', () => {
  const at = () => document.activeElement;
  it('keeps the focus in the window through rename, delete and use', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' }), mk(2, { name: 'Sky' })] });
    render(<ThemesWindow onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Rename: Sea' }));
    expect(at()).toBe(screen.getByRole('textbox', { name: 'Rename: Sea' }));
    await userEvent.keyboard('{Escape}');
    expect(at()).toBe(screen.getByRole('button', { name: 'Rename: Sea' }));
    await userEvent.keyboard('{Enter}');
    await userEvent.type(at() as Element, '2{Enter}');
    expect(at()).toBe(screen.getByRole('button', { name: 'Rename: Sea2' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sea2' }));
    expect(at()).toBe(within(screen.getByRole('group')).getByRole('button', { name: 'Delete' }));
    await userEvent.click(within(screen.getByRole('group')).getByRole('button', { name: 'Cancel' }));
    expect(at()).toBe(screen.getByRole('button', { name: 'Delete: Sea2' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sea2' }));
    await userEvent.click(within(screen.getByRole('group')).getByRole('button', { name: 'Delete' }));
    expect(at()).toBe(screen.getByRole('button', { name: 'Rename: Sky' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sky' }));
    await userEvent.click(within(screen.getByRole('group')).getByRole('button', { name: 'Delete' }));
    expect(at()).toBe(screen.getByRole('button', { name: 'New theme' }));
    await userEvent.click(screen.getByRole('button', { name: 'Use: Light' }));
    expect(screen.getByRole('dialog').contains(at())).toBe(true);
    expect(at()).not.toBe(document.body);
  });

  it('Esc in the editor returns to the list and restores the theme in use; Esc in the list closes', async () => {
    let closed = 0;
    render(<ThemesWindow onClose={() => closed++} />);
    await userEvent.click(screen.getByRole('button', { name: 'New theme' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#22aa66' } });
    expect(dataTheme()).toBe('custom');
    await userEvent.keyboard('{Escape}');
    expect(closed).toBe(0);
    expect(screen.queryByTestId('theme-editor')).toBeNull();
    expect(dataTheme()).toBe('dark');
    await userEvent.keyboard('{Escape}');
    expect(closed).toBe(1);
  });

  const bgOf = () => { const p = loadPrefs(); const r = resolveTheme(p.theme, p.themeId, p.customThemes); return r.kind === 'generated' ? r.vars['--bg'] : ''; };
  it('saving an edit of a theme that is not in use leaves the theme in use; the one in use is applied', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' }), mk(2, { name: 'Sky' })], themeId: 'my:2', theme: 'dark' });
    applySavedTheme();
    render(<ThemesWindow onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Edit: Sea' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#22aa66' } });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(loadPrefs().themeId).toBe('my:2');
    expect(loadPrefs().customThemes[0]!.base).toBe('#22aa66');
    expect(root.style.getPropertyValue('--bg')).toBe(bgOf());
    await userEvent.click(screen.getByRole('button', { name: 'Edit: Sky' }));
    fireEvent.change(screen.getByLabelText(/Base colour as hex/), { target: { value: '#aa2266' } });
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(loadPrefs().themeId).toBe('my:2');
    expect(root.style.getPropertyValue('--bg')).toBe(bgOf());
  });
});

describe('delete confirmation Esc (N3)', () => {
  it('cancels only the confirmation and focuses the row Delete button', async () => {
    savePrefs({ customThemes: [mk(1, { name: 'Sea' })] });
    let closed = 0;
    render(<ThemesWindow onClose={() => closed++} />);
    await userEvent.click(screen.getByRole('button', { name: 'Delete: Sea' }));
    await userEvent.keyboard('{Escape}');
    expect(closed).toBe(0);
    expect(screen.queryByRole('group')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete: Sea' }));
    expect(loadPrefs().customThemes).toHaveLength(1);
  });
});
