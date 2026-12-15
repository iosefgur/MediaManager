import { createEvent, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { Grid } from '../components/Grid';
import { useSelection } from '../state/selection';

class RO {
  observe() {}
  disconnect() {}
  unobserve() {}
}
vi.stubGlobal('ResizeObserver', RO);

const grid = (reorderable: boolean) =>
  render(<Grid items={[]} cell={100} layout="square" grouped={false} loading={false} hasMore={false} loadMore={() => {}} onOpen={() => {}} reorderable={reorderable} emptyText="none" />);

function press(key: string, altKey: boolean) {
  const el = screen.getByTestId('grid');
  const ev = createEvent.keyDown(el, { key, altKey });
  fireEvent(el, ev);
  return ev.defaultPrevented;
}

describe('grid Alt+arrows', () => {
  it('are left to Back and Forward unless a set selection is being reordered', () => {
    useSelection.setState({ ids: new Set(), cursor: 0 });
    grid(false);
    expect(press('ArrowLeft', true)).toBe(false);
    expect(press('ArrowRight', true)).toBe(false);
  });
  it('are taken for reordering with a selection in a set', () => {
    document.body.innerHTML = '';
    useSelection.setState({ ids: new Set([1]), cursor: 0 });
    grid(true);
    expect(press('ArrowLeft', true)).toBe(true);
    useSelection.setState({ ids: new Set(), cursor: 0 });
  });
});
