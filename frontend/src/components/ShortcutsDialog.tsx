import { t, type StringKey } from '../i18n/strings';
import { canChangeFiles } from '../lib/permissions';
import { useSession } from '../state/session';
import { useUi } from '../state/ui';
import { Dialog } from './Dialog';

type Row = [string, StringKey];
export const GROUPS: { title: StringKey; rows: Row[] }[] = [
  {
    title: 'keysWindow',
    rows: [
      ['Ctrl+B / F9', 'keySidebar'],
      ['F11 / Esc', 'keyFullscreen'],
      ['/ or Ctrl+F', 'keySearch'],
      ['Alt+← / Alt+→', 'keyHistory'],
      ['Alt+Home', 'keyAllPhotos'],
      ['?', 'keyHelp'],
      ['Menu / Shift+F10', 'keyContext'],
    ],
  },
  {
    title: 'keysBrowse',
    rows: [
      ['← → ↑ ↓ PgUp PgDn', 'keyMove'],
      ['Home / End', 'keyListNav'],
      ['Enter', 'keyOpen'],
      ['Space / Ctrl+A / Esc', 'keySelect'],
      ['Ctrl+wheel', 'keySize'],
      ['E', 'keyEdit'],
    ],
  },
  {
    title: 'keysFolders',
    rows: [
      ['Alt+↓ / Alt+↑', 'keyFolderStep'],
      ['G', 'keyFolderFocus'],
      ['← → ↑ ↓', 'keyTreeMove'],
      ['Enter / Space', 'keyTreeChoose'],
      ['Home / End', 'keyTreeEnds'],
    ],
  },
  {
    title: 'keysDates',
    rows: [
      ['↑ ↓ Home End', 'keyDateStrip'],
      ['→ ← Enter', 'keyDateStripMonths'],
    ],
  },
  {
    title: 'keysFaces',
    rows: [
      ['← → ↑ ↓ Enter', 'keyFaces'],
      ['Ctrl+wheel', 'keyFaceSize'],
    ],
  },
  {
    title: 'keysViewer',
    rows: [
      ['← → / Space / Backspace', 'keyNext'],
      ['W D H C A', 'keyFit'],
      ['L', 'keyRefit'],
      ['U', 'keyUpscale'],
      ['+ − / Ctrl+0 / Enter', 'keyZoom'],
      ['R / Shift+R', 'keyRotate'],
      ['1–5 / 0, F', 'keyRate'],
      ['T / I', 'keyTagInfo'],
      ['B', 'keyFilmstrip'],
      ['S', 'keySlideshow'],
      ['E', 'keyEdit'],
      ['Esc', 'keyClose'],
    ],
  },
];

export function ShortcutsDialog() {
  const open = useUi((s) => s.shortcutsOpen);
  const set = useUi((s) => s.setShortcuts);
  const admin = canChangeFiles(useSession((x) => x.user));
  if (!open) return null;
  return (
    <Dialog title={t('keyboardShortcuts')} onClose={() => set(false)} wide>
      <div className="keys" data-testid="shortcuts">
        {GROUPS.map((g) => ({ ...g, rows: admin ? g.rows : g.rows.filter(([, what]) => what !== 'keyEdit') })).map((g) => (
          <section key={g.title}>
            <h3>{t(g.title)}</h3>
            <dl>
              {g.rows.map(([keys, what]) => (
                <div key={keys + what}>
                  <dt><kbd dir="ltr">{keys}</kbd></dt>
                  <dd>{t(what)}</dd>
                </div>
              ))}
            </dl>
          </section>
        ))}
      </div>
    </Dialog>
  );
}
