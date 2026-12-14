import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const setFs = vi.hoisted(() => vi.fn((on: boolean) => Promise.resolve(on)));
vi.mock('../platform/windowing', () => ({ setFullscreen: setFs, isFullscreen: () => Promise.resolve(false) }));

import { FullscreenExit, useWindowKeys } from '../App';
import { useUi } from '../state/ui';

function Harness() {
  useWindowKeys();
  return <FullscreenExit />;
}

describe('leaving full screen', () => {
  beforeEach(() => {
    setFs.mockClear();
    useUi.setState({ fullscreen: true });
  });
  afterEach(() => {
    document.body.innerHTML = '';
    useUi.setState({ fullscreen: false });
  });

  it('Esc leaves full screen in the library', async () => {
    render(<Harness />);
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });
    expect(setFs).toHaveBeenCalledWith(false);
    expect(useUi.getState().fullscreen).toBe(false);
  });

  it('Esc does nothing when a handler already took it or the viewer is open', async () => {
    render(<Harness />);
    const viewer = document.createElement('div');
    viewer.dataset['testid'] = 'viewer';
    viewer.setAttribute('data-testid', 'viewer');
    document.body.appendChild(viewer);
    await act(async () => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });
    expect(setFs).not.toHaveBeenCalled();
    viewer.remove();
    const ev = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true });
    ev.preventDefault();
    await act(async () => {
      window.dispatchEvent(ev);
    });
    expect(setFs).not.toHaveBeenCalled();
  });

  it('shows an exit button only in full screen, and it leaves full screen', async () => {
    render(<Harness />);
    const btn = screen.getByTestId('fullscreen-exit');
    expect(btn.getAttribute('aria-label')).toBe('Exit full screen');
    expect(btn.getAttribute('title')).toBe('Exit full screen (F11 or Esc)');
    await act(async () => {
      fireEvent.click(btn);
    });
    expect(useUi.getState().fullscreen).toBe(false);
    expect(screen.queryByTestId('fullscreen-exit')).toBeNull();
  });

  it('fades when idle and returns on mouse move', () => {
    vi.useFakeTimers();
    render(<Harness />);
    const btn = screen.getByTestId('fullscreen-exit');
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(btn.className).toContain('idle');
    act(() => {
      fireEvent.mouseMove(window);
    });
    expect(btn.className).not.toContain('idle');
    vi.useRealTimers();
  });
});
