import { useRef } from 'react';

import { t, type StringKey } from '../i18n/strings';
import { useUi, type SidebarTab } from '../state/ui';
import { FolderTree } from './FolderTree';
import { PeoplePanel } from './PeoplePanel';
import { SavedViews } from './SavedViews';
import { SetsPanel } from './SetsPanel';
import { Timeline } from './Timeline';

const TABS = ['folders', 'timeline', 'sets', 'people', 'views'] as const;
type Tab = SidebarTab;
const LABEL: Record<Tab, StringKey> = { folders: 'tabFolders', timeline: 'tabTimeline', sets: 'tabSets', people: 'tabPeople', views: 'tabViews' };

export function Sidebar({ overlay, onClose }: { overlay?: boolean; onClose?: () => void }) {
  const tab = useUi((s) => s.sidebarTab);
  const setTab = useUi((s) => s.setSidebarTab);
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  function onKeyDown(e: React.KeyboardEvent, index: number) {
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const forward = rtl ? 'ArrowLeft' : 'ArrowRight';
    const back = rtl ? 'ArrowRight' : 'ArrowLeft';
    let next = index;
    if (e.key === forward) next = (index + 1) % TABS.length;
    else if (e.key === back) next = (index + TABS.length - 1) % TABS.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = TABS.length - 1;
    else return;
    e.preventDefault();
    setTab(TABS[next]!);
    refs.current[TABS[next]!]?.focus();
  }

  return (
    // Esc closes the overlay version.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <nav
      className={`sidebar${overlay ? ' overlay' : ''}`}
      aria-label={t('sidebar')}
      data-testid="sidebar"
      onKeyDown={(e) => {
        if (overlay && e.key === 'Escape') {
          e.stopPropagation();
          onClose?.();
        }
      }}
    >
      <div role="tablist" aria-label={t('sidebar')} className="tabs">
        {TABS.map((id, i) => (
          <button
            key={id}
            ref={(el) => {
              refs.current[id] = el;
            }}
            type="button"
            role="tab"
            id={`tab-${id}`}
            aria-selected={tab === id}
            aria-controls={`panel-${id}`}
            tabIndex={tab === id ? 0 : -1}
            title={id === 'views' ? t('tabViewsFull') : undefined}
            aria-label={id === 'views' ? t('tabViewsFull') : undefined}
            onClick={() => setTab(id)}
            onKeyDown={(e) => onKeyDown(e, i)}
          >
            {t(LABEL[id])}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="panel">
        {tab === 'folders' && <FolderTree />}
        {tab === 'timeline' && <Timeline />}
        {tab === 'sets' && <SetsPanel />}
        {tab === 'people' && <PeoplePanel />}
        {tab === 'views' && <SavedViews />}
      </div>
    </nav>
  );
}
