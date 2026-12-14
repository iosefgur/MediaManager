import type { ReactNode, Ref } from 'react';

import { THUMB_MAX, THUMB_MIN, THUMB_STEP } from '../lib/thumbSize';
import { t } from '../i18n/strings';

interface Props {
  filterCount: number;
  filtersOpen: boolean;
  onToggleFilters: () => void;
  filterButtonRef?: Ref<HTMLButtonElement>;
  /** Photos loaded so far; `more` is true when the list goes on. */
  count: number;
  more: boolean;
  slideshowSelected: number;
  canSlideshow: boolean;
  onSlideshow: () => void;
  thumb: number;
  onThumb: (value: number) => void;
  /** The filter chips. */
  children?: ReactNode;
}

/** The library's own row of controls, above the photos. It wraps instead of overlapping. */
export function LibraryToolbar(p: Props) {
  const countText = p.count > 0 ? (p.count === 1 && !p.more ? t('photoCount_one') : t('photosCount', { count: `${p.count}${p.more ? '+' : ''}` })) : '';
  const slideshowLabel = p.slideshowSelected > 0 ? t('slideshowFromSelection') : t('slideshowFromHere');
  return (
    <div className="lib-bar" role="toolbar" aria-label={t('libraryToolbar')} data-testid="library-toolbar">
      <button
        ref={p.filterButtonRef}
        type="button"
        className="tb-btn"
        data-testid="filters-button"
        aria-expanded={p.filtersOpen}
        aria-controls="filter-popover"
        aria-label={p.filterCount > 0 ? t('filtersActive', { count: p.filterCount }) : undefined}
        onClick={p.onToggleFilters}
      >
        <span>{t('filters')}</span>
        {p.filterCount > 0 && (
          <span className="tb-badge" data-testid="filters-badge" aria-hidden="true">
            {p.filterCount}
          </span>
        )}
      </button>
      {p.children}
      <span className="tb-grow" />
      <span className="tb-count" data-testid="library-count" aria-live="polite">
        {countText}
      </span>
      <button type="button" className="tb-btn" data-testid="slideshow-start" title={slideshowLabel} aria-label={slideshowLabel} disabled={!p.canSlideshow} onClick={p.onSlideshow}>
        {p.slideshowSelected > 0 ? t('slideshowSelectionButton', { count: p.slideshowSelected }) : t('slideshowButton')}
      </button>
      <label className="tb-size">
        <span className="sr-only">{t('thumbnailSize')}</span>
        <input
          type="range"
          data-testid="thumb-size"
          aria-label={t('thumbnailSize')}
          title={t('thumbnailSize')}
          min={THUMB_MIN}
          max={THUMB_MAX}
          step={THUMB_STEP}
          value={p.thumb}
          onChange={(e) => p.onThumb(Number(e.target.value))}
        />
      </label>
    </div>
  );
}
