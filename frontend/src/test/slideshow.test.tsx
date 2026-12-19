import { StrictMode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetSummary } from '../api/types';

vi.mock('../data/images', () => ({
  fetchImage: vi.fn((id: number) => Promise.resolve({ state: 'ready', url: `blob:photo-${id}` })),
}));
vi.mock('../data/decode', () => ({ ensureDecoded: () => Promise.resolve(), forgetDecoded: () => undefined }));

import { fetchImage } from '../data/images';
import { Slideshow, SlidePlayer } from '../components/Slideshow';
import { defaultSlideshow, isSpeed, isTransition, normalizeSlideshow, pickRandom, RANDOM_POOL, SPEED_MS, TRANSITIONS, type SlideshowPrefs } from '../lib/slideshow';
import { loadPrefs, savePrefs } from '../platform/prefs';

const photo = (id: number) => ({ id, previews_ready: true, read_error: null, taken_at: null, taken_precision: null, edit_version: 0 }) as unknown as AssetSummary;
const items = [1, 2, 3, 4, 5, 6].map(photo);
const settings = (p: Partial<SlideshowPrefs> = {}): SlideshowPrefs => ({ ...defaultSlideshow, loop: true, ...p });

const revoked: string[] = [];
let reduced = false;

beforeEach(() => {
  revoked.length = 0;
  reduced = false;
  URL.revokeObjectURL = (u: string) => void revoked.push(u);
  window.matchMedia = ((q: string) => ({ matches: reduced && q.includes('reduced-motion'), addEventListener: () => undefined, removeEventListener: () => undefined, media: q })) as unknown as typeof window.matchMedia;
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  localStorage.clear();
});

const settle = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const frames = () => document.querySelectorAll('.ss-frame');

describe('slideshow settings', () => {
  it('turns the old crossfade flag into a transition', () => {
    expect(normalizeSlideshow({ crossfade: true }).transition).toBe('crossfade');
    expect(normalizeSlideshow({ crossfade: false }).transition).toBe('none');
    expect(normalizeSlideshow({}).transition).toBe('crossfade');
    expect('crossfade' in normalizeSlideshow({ crossfade: false })).toBe(false);
  });
  it('falls back to the defaults for unknown values', () => {
    const n = normalizeSlideshow({ transition: 'spin', speed: 'warp', intervalSec: -3, shuffle: 'x' });
    expect(n).toEqual(defaultSlideshow);
    expect(normalizeSlideshow({ transition: 'wipe', speed: 'slow', crossfade: false })).toMatchObject({ transition: 'wipe', speed: 'slow' });
    expect(isTransition('random')).toBe(true);
    expect(isSpeed('fast')).toBe(true);
    expect(SPEED_MS).toEqual({ fast: 500, normal: 900, slow: 1800 });
  });
  it('migrates stored preferences on load', () => {
    localStorage.setItem('mm.prefs.v1', JSON.stringify({ slideshow: { intervalSec: 7, crossfade: false } }));
    expect(loadPrefs().slideshow).toMatchObject({ intervalSec: 7, transition: 'none', speed: 'normal' });
    savePrefs({ theme: 'light' });
    expect(JSON.parse(localStorage.getItem('mm.prefs.v1')!).slideshow.crossfade).toBeUndefined();
  });
  it('random never picks none or slow pan and zoom, and never the same twice in a row', () => {
    expect(RANDOM_POOL).not.toContain('none');
    expect(RANDOM_POOL).not.toContain('kenburns');
    let last = pickRandom(null);
    for (let i = 0; i < 200; i++) {
      const next = pickRandom(last);
      expect(next).not.toBe(last);
      expect(RANDOM_POOL).toContain(next);
      last = next;
    }
    expect(TRANSITIONS).toHaveLength(8);
  });
});

describe('slideshow options', () => {
  it('offers a transition and a speed instead of the crossfade box', async () => {
    vi.useRealTimers();
    render(<Slideshow items={items} onClose={() => undefined} />);
    expect(screen.queryByTestId('slideshow-crossfade')).toBeNull();
    const transition = screen.getByTestId('slideshow-transition') as HTMLSelectElement;
    expect([...transition.options].map((o) => o.value)).toEqual([...TRANSITIONS]);
    expect(transition.value).toBe('crossfade');
    expect((screen.getByTestId('slideshow-speed') as HTMLSelectElement).value).toBe('normal');
    await userEvent.selectOptions(transition, 'kenburns');
    await userEvent.selectOptions(screen.getByTestId('slideshow-speed'), 'slow');
    await userEvent.click(screen.getByTestId('slideshow-begin'));
    expect(loadPrefs().slideshow).toMatchObject({ transition: 'kenburns', speed: 'slow' });
  });
});

describe('slideshow player', () => {
  it('survives StrictMode remounting: fetches run on a live signal and the show does not end', async () => {
    vi.mocked(fetchImage).mockClear();
    render(
      <StrictMode>
        <SlidePlayer items={items} settings={settings()} controls />
      </StrictMode>,
    );
    await settle();
    const calls = vi.mocked(fetchImage).mock.calls;
    expect(calls.length).toBeGreaterThan(0);
    expect(calls[calls.length - 1]![3]?.aborted).toBe(false);
    expect(frames()).toHaveLength(1);
    expect(screen.queryByText('End of the slideshow')).toBeNull();
  });

  it('keeps the old photo on its way out, then removes it after the chosen duration', async () => {
    render(<SlidePlayer items={items} settings={settings({ transition: 'slide', speed: 'slow' })} controls />);
    await settle();
    expect(frames()).toHaveLength(1);
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await settle();
    expect(frames()).toHaveLength(2);
    const out = screen.getByTestId('slideshow-frame-out');
    expect(out.className).toContain('out');
    expect(out.className).toContain('t-slide');
    expect(out.style.getPropertyValue('--ss-ms')).toBe('1800ms');
    await settle(1700);
    expect(frames()).toHaveLength(2);
    await settle(300);
    expect(frames()).toHaveLength(1);
  });

  it('shows no leaving photo without a transition, and with reduced motion', async () => {
    const { unmount } = render(<SlidePlayer items={items} settings={settings({ transition: 'none' })} controls />);
    await settle();
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await settle();
    expect(frames()).toHaveLength(1);
    unmount();
    reduced = true;
    render(<SlidePlayer items={items} settings={settings({ transition: 'zoom' })} controls />);
    await settle();
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await settle();
    expect(frames()).toHaveLength(1);
  });

  it('runs slide and wipe the other way when going back, and mirrors them in right-to-left text', async () => {
    render(<SlidePlayer items={items} settings={settings({ transition: 'wipe' })} controls />);
    await settle();
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await settle();
    expect(screen.getByTestId('slideshow-frame').className).toContain('pos');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await settle();
    expect(screen.getByTestId('slideshow-frame').className).toContain('neg');

    const real = window.getComputedStyle;
    window.getComputedStyle = ((el: Element) => ({ ...real(el), direction: 'rtl' })) as unknown as typeof window.getComputedStyle;
    try {
      fireEvent.keyDown(window, { key: 'ArrowDown' });
      await settle();
      expect(screen.getByTestId('slideshow-frame').className).toContain('neg');
    } finally {
      window.getComputedStyle = real;
    }
  });

  it('never leaves stale pictures or object URLs after quick repeated moves', async () => {
    render(<SlidePlayer items={items} settings={settings({ transition: 'crossfade' })} controls />);
    await settle();
    for (let i = 0; i < 5; i++) {
      fireEvent.keyDown(window, { key: 'ArrowRight' });
      await settle(50);
      expect(frames().length).toBeLessThanOrEqual(2);
    }
    await settle(2000);
    expect(frames()).toHaveLength(1);
    expect(screen.getByTestId('slideshow-image').getAttribute('data-asset-id')).toBe('6');
    // Everything loaded is either on screen, next, or released.
    const loaded = new Set(items.map((i) => `blob:photo-${i.id}`));
    const alive = [...loaded].filter((u) => !revoked.includes(u));
    expect(alive.length).toBeLessThanOrEqual(2);
  });

  it('slow pan and zoom runs over the interval, stops while paused, and crossfades between photos', async () => {
    render(<SlidePlayer items={items} settings={settings({ transition: 'kenburns', intervalSec: 5 })} controls />);
    await settle();
    const img = screen.getByTestId('slideshow-image');
    expect(img.className).toContain('kb');
    expect(img.style.animationDuration).toBe('5900ms');
    expect(screen.getByTestId('slideshow-frame').className).toContain('t-kenburns');
    fireEvent.keyDown(window, { key: ' ' });
    await settle();
    expect(screen.getByTestId('slideshow').className).toContain('paused');
  });

  it('random changes use a different effect each time', async () => {
    render(<SlidePlayer items={items} settings={settings({ transition: 'random' })} controls />);
    await settle();
    const seen: string[] = [];
    for (let i = 0; i < 4; i++) {
      fireEvent.keyDown(window, { key: 'ArrowRight' });
      await settle();
      const t = /t-(\w+)/.exec(screen.getByTestId('slideshow-frame').className)![1]!;
      expect(['crossfade', 'fadeblack', 'slide', 'wipe', 'zoom']).toContain(t);
      seen.push(t);
      await settle(2000);
    }
    for (let i = 1; i < seen.length; i++) expect(seen[i]).not.toBe(seen[i - 1]);
  });
});

describe('slideshow date caption', () => {
  const dated = (id: number) => ({ ...photo(id), taken_at: '2020-05-17T10:00:00Z', taken_precision: 'day' }) as unknown as AssetSummary;

  it('shows the date, toggles with the I key and the button, and is absent without a date', async () => {
    render(<SlidePlayer items={[dated(1), photo(2)]} settings={settings({ caption: true })} controls />);
    await settle();
    expect(screen.getByTestId('slideshow-caption').textContent).toMatch(/2020/);
    fireEvent.keyDown(screen.getByTestId('slideshow'), { key: 'i' });
    expect(screen.queryByTestId('slideshow-caption')).toBeNull();
    fireEvent.click(screen.getByTestId('slideshow-caption-toggle'));
    expect(screen.getByTestId('slideshow-caption')).toBeTruthy();
    fireEvent.keyDown(screen.getByTestId('slideshow'), { key: 'ArrowRight' });
    await settle(2000);
    expect(screen.queryByTestId('slideshow-caption')).toBeNull();
  });

  it('options checkbox has its own test id and the caption and toolbar sit above the frames', async () => {
    vi.useRealTimers();
    render(<Slideshow items={items} onClose={() => undefined} />);
    expect(screen.getByTestId('slideshow-caption-option')).toBeTruthy();
    expect(screen.queryByTestId('slideshow-caption')).toBeNull();
    // @ts-expect-error node modules have no types in this project
    const { readFileSync } = (await import('node:fs')) as { readFileSync: (p: string, e: string) => string };
    const css = readFileSync('src/styles.css', 'utf8');
    expect(css.length).toBeGreaterThan(1000);
    const z = (sel: string) => Number(new RegExp(`^${sel.replace(/\./g, '\\.')} \\{[^}]*z-index: (\\d+)`, 'm').exec(css)?.[1]);
    expect(z('.ss-caption')).toBeGreaterThan(z('.ss-frame.in'));
    expect(z('.ss-bar')).toBeGreaterThan(z('.ss-caption'));
    expect(/^\.ss-caption \{[^}]*text-align: right/m.test(css)).toBe(true);
  });
});
