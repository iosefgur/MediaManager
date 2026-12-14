import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { LibraryToolbar } from '../components/LibraryToolbar';

const base = {
  filterCount: 0,
  filtersOpen: false,
  onToggleFilters: () => undefined,
  count: 16,
  more: false,
  slideshowSelected: 0,
  canSlideshow: true,
  onSlideshow: () => undefined,
  thumb: 200,
  onThumb: () => undefined,
};

describe('library toolbar', () => {
  it('labels the count as photos and marks an open-ended list', () => {
    const { rerender } = render(<LibraryToolbar {...base} />);
    expect(screen.getByTestId('library-count').textContent).toBe('16 photos');
    rerender(<LibraryToolbar {...base} more />);
    expect(screen.getByTestId('library-count').textContent).toBe('16+ photos');
    rerender(<LibraryToolbar {...base} count={0} />);
    expect(screen.getByTestId('library-count').textContent).toBe('');
  });

  it('shows the Filters label, and a badge with an accessible name only when filters are on', () => {
    const { rerender } = render(<LibraryToolbar {...base} />);
    expect(screen.getByRole('button', { name: 'Filters' })).toBeTruthy();
    expect(screen.queryByTestId('filters-badge')).toBeNull();
    rerender(<LibraryToolbar {...base} filterCount={2} />);
    expect(screen.getByTestId('filters-badge').textContent).toBe('2');
    expect(screen.getByRole('button', { name: 'Filters, 2 active' })).toBeTruthy();
  });

  it('keeps every control, in a toolbar, and calls back', async () => {
    const toggle = vi.fn();
    const play = vi.fn();
    render(<LibraryToolbar {...base} onToggleFilters={toggle} onSlideshow={play} slideshowSelected={3} />);
    expect(screen.getByRole('toolbar', { name: 'Library toolbar' })).toBeTruthy();
    expect(screen.getByTestId('thumb-size')).toBeTruthy();
    await userEvent.click(screen.getByTestId('filters-button'));
    await userEvent.click(screen.getByTestId('slideshow-start'));
    expect(toggle).toHaveBeenCalledTimes(1);
    expect(play).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('slideshow-start').textContent).toBe('Slideshow (3)');
  });
});
