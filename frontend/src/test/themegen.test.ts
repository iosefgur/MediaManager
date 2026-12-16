import { describe, expect, it } from 'vitest';

import {
  accentHue,
  contrastRatio,
  generateTheme,
  hexToLch,
  hueGap,
  lchToHex,
  MIN_ACCENT_GAP,
  normalizeHex,
  STATUS_HUE,
  THEME_VARS,
  type ThemeMode,
  type ThemeVars,
  type TintStrength,
} from '../lib/themeGen';
import { READY_THEMES } from '../lib/themes';

const MODES: ThemeMode[] = ['dark', 'light'];
const STRENGTHS: TintStrength[] = ['none', 'little', 'strong'];

/** Black, white, greys, the pure colours, and a sweep over hue, chroma and lightness. */
function bases(): string[] {
  const out = ['#000000', '#ffffff', '#808080', '#ffff00', '#0000ff', '#ff0000', '#00ff00', '#00ffff', '#ff00ff', '#0f0f10', '#fefefe', '#010101'];
  for (let h = 0; h < 360; h += 18) {
    for (const l of [0.2, 0.45, 0.7, 0.92]) for (const c of [0.02, 0.08, 0.16, 0.3]) out.push(lchToHex(l, c, h));
  }
  return out;
}

function check(v: ThemeVars, high: boolean, label: string) {
  const text = high ? 7 : 4.5;
  const surfaces = [v['--bg'], v['--panel'], v['--panel-2'], v['--sel']];
  const fail = (what: string, got: number, want: number) => expect(got, `${label}: ${what} ${got.toFixed(2)} < ${want}`).toBeGreaterThanOrEqual(want);
  for (const s of surfaces) {
    fail(`text on ${s}`, contrastRatio(v['--text'], s), text);
    fail(`muted on ${s}`, contrastRatio(v['--muted'], s), text);
    fail(`accent on ${s}`, contrastRatio(v['--accent'], s), text);
    for (const k of ['--danger', '--ok', '--event', '--rule'] as const) fail(`${k} on ${s}`, contrastRatio(v[k], s), text);
  }
  fail('accent-text on accent', contrastRatio(v['--accent-text'], v['--accent']), text);
  fail('warn-text on warn-bg', contrastRatio(v['--warn-text'], v['--warn-bg']), text);
  fail('on-danger on danger', contrastRatio(v['--on-danger'], v['--danger']), 4.5);
  for (const s of [v['--bg'], v['--panel'], v['--panel-2']]) {
    fail(`focus on ${s}`, contrastRatio(v['--focus'], s), high ? 4.5 : 3);
    fail(`control border on ${s}`, contrastRatio(v['--control-border'], s), high ? 4.5 : 3);
  }
  fail('scroll thumb on track', contrastRatio(v['--scroll-thumb'], v['--scroll-track']), 7);
  fail('scroll thumb on bg', contrastRatio(v['--scroll-thumb'], v['--bg']), 3);
  fail('scroll hover on track', contrastRatio(v['--scroll-thumb-hover'], v['--scroll-track']), 7);
  fail('sb hover on track', contrastRatio(v['--sb-hover'], v['--sb-track']), 4.5);
}

describe('theme generator', () => {
  it('parses and normalises hex colours', () => {
    expect(normalizeHex('#ABC')).toBe('#aabbcc');
    expect(normalizeHex(' 3a6df0 ')).toBe('#3a6df0');
    expect(normalizeHex('#12345')).toBeNull();
    expect(normalizeHex('red')).toBeNull();
    expect(normalizeHex('')).toBeNull();
  });

  it('converts through OKLCH and back, and clips to the gamut', () => {
    for (const hex of ['#3a6df0', '#ff0000', '#00ff00', '#123456', '#ffffff', '#000000']) {
      const { l, c, h } = hexToLch(hex);
      expect(lchToHex(l, c, h)).toBe(hex);
    }
    // Far outside the gamut: still a valid colour with the asked lightness and hue (about).
    const clipped = lchToHex(0.5, 0.9, 140);
    expect(clipped).toMatch(/^#[0-9a-f]{6}$/);
    expect(Math.abs(hexToLch(clipped).l - 0.5)).toBeLessThan(0.03);
    expect(hueGap(hexToLch(clipped).h, 140)).toBeLessThan(6);
  });

  it('gives every variable for every input, and ignores a broken base', () => {
    for (const spec of [{ base: '#3a6df0', mode: 'dark', strength: 'little' }, { base: 'nonsense', mode: 'light', strength: 'none' }] as const) {
      const v = generateTheme(spec);
      for (const name of THEME_VARS) expect(v[name], name).toMatch(/^(#[0-9a-f]{6}|rgba\(.*\))$/);
    }
  });

  it('meets the contrast targets for bases over the whole range, both modes and all strengths', () => {
    const list = bases();
    expect(list.length).toBeGreaterThan(300);
    for (const base of list) {
      for (const mode of MODES) {
        for (const strength of STRENGTHS) {
          for (const contrast of ['normal', 'high'] as const) {
            check(generateTheme({ base, mode, strength, contrast }), contrast === 'high', `${base} ${mode} ${strength} ${contrast}`);
          }
        }
      }
    }
  }, 120_000);

  it('keeps danger, warning and ok in their hues and apart from each other and from the accent, also for red, yellow and green bases', () => {
    const hueOf = (hex: string) => hexToLch(hex).h;
    for (const base of ['#ff0000', '#ffff00', '#00ff00', '#ffa500', '#80ff00', '#ff4040', '#e6e600', '#008000', ...bases()]) {
      for (const mode of MODES) {
        const v = generateTheme({ base, mode, strength: 'strong' });
        const label = `${base} ${mode}`;
        expect(hueGap(hueOf(v['--danger']), STATUS_HUE.danger), `${label} danger`).toBeLessThan(12);
        expect(hueGap(hueOf(v['--ok']), STATUS_HUE.ok), `${label} ok`).toBeLessThan(12);
        expect(hueGap(hueOf(v['--warn-text']), STATUS_HUE.warn), `${label} warn`).toBeLessThan(14);
        expect(hueGap(hueOf(v['--danger']), hueOf(v['--ok'])), `${label} danger/ok`).toBeGreaterThan(80);
        const acc = hexToLch(v['--accent']);
        // Quantising to 8 bits moves a hue a few degrees at most; a neutral accent is distinct by having no colour.
        if (acc.c > 0.04) for (const s of Object.values(STATUS_HUE)) expect(hueGap(acc.h, s), `${label} accent vs ${s}`).toBeGreaterThanOrEqual(MIN_ACCENT_GAP - 4);
      }
    }
  }, 60_000);

  it('moves an accent hue only when it is too close to a status colour', () => {
    expect(accentHue(260)).toBe(260);
    expect(hueGap(accentHue(27), 27)).toBeGreaterThanOrEqual(MIN_ACCENT_GAP);
    expect(hueGap(accentHue(150), 150)).toBeGreaterThanOrEqual(MIN_ACCENT_GAP);
  });

  it('makes dark themes dark and light themes light, and a tint changes the surface', () => {
    const dark = generateTheme({ base: '#2a4fd0', mode: 'dark', strength: 'strong' });
    const light = generateTheme({ base: '#2a4fd0', mode: 'light', strength: 'strong' });
    expect(hexToLch(dark['--bg']).l).toBeLessThan(0.3);
    expect(hexToLch(light['--bg']).l).toBeGreaterThan(0.85);
    const none = generateTheme({ base: '#2a4fd0', mode: 'dark', strength: 'none' });
    expect(hexToLch(none['--bg']).c).toBeLessThan(0.01);
    expect(hexToLch(dark['--bg']).c).toBeGreaterThan(hexToLch(generateTheme({ base: '#2a4fd0', mode: 'dark', strength: 'little' })['--bg']).c);
  });

  it('is deterministic, and the ready-made themes pass the same checks', () => {
    expect(generateTheme({ base: '#8a3fa0', mode: 'dark', strength: 'strong' })).toEqual(generateTheme({ base: '#8A3FA0', mode: 'dark', strength: 'strong' }));
    for (const r of READY_THEMES) check(generateTheme(r.spec), r.spec.contrast === 'high', r.id);
  });
});
