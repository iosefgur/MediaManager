import { t } from '../i18n/strings';
import { READY_THEMES, STANDARD_SWATCH, swatchOf } from '../lib/themes';
import { applySavedTheme, savePrefs, type Prefs } from '../platform/prefs';
import type { MenuItem } from '../state/contextMenu';

/** View > Theme: the standard, ready-made and saved themes with their colours, the one in use checked, and the themes window. */
export function themeMenu(prefs: Prefs, openWindow: () => void): MenuItem[] {
  const setTheme = (theme: Prefs['theme']) => applySavedTheme(savePrefs({ theme, themeId: undefined }));
  const chooseTheme = (id: string, mode: Prefs['theme']) => applySavedTheme(savePrefs({ theme: mode, themeId: id }));
  const current = prefs.themeId && (READY_THEMES.some((r) => r.id === prefs.themeId) || prefs.customThemes.some((c) => c.id === prefs.themeId)) ? prefs.themeId : null;
  return [
    { id: 'theme-dark', label: t('themeDark'), swatch: STANDARD_SWATCH.dark, checked: !current && prefs.theme === 'dark', onSelect: () => setTheme('dark') },
    { id: 'theme-light', label: t('themeLight'), swatch: STANDARD_SWATCH.light, checked: !current && prefs.theme === 'light', onSelect: () => setTheme('light') },
    { id: 'theme-auto', label: t('themeAuto'), swatch: STANDARD_SWATCH.auto, checked: !current && prefs.theme === 'auto', onSelect: () => setTheme('auto') },
    { id: 'theme-sep1', separator: true },
    ...READY_THEMES.map((r) => ({ id: `theme-${r.id}`, label: t(r.nameKey), swatch: swatchOf(r.spec), checked: current === r.id, onSelect: () => chooseTheme(r.id, r.spec.mode) })),
    { id: 'theme-sep2', separator: true },
    ...prefs.customThemes.map((c) => ({ id: `theme-${c.id}`, label: c.name, swatch: swatchOf(c), checked: current === c.id, onSelect: () => chooseTheme(c.id, c.mode) })),
    { id: 'theme-sep3', separator: true },
    { id: 'theme-customise', label: t('themeCustomise'), onSelect: openWindow },
  ];
}
