import { describe, expect, it } from 'vitest';

import { isHiddenFolder } from '../components/FolderTree';
import { launchModeFromQuery, parseSaverSettings } from '../platform/screensaver';
import { isPageZoomKey } from '../platform/zoomGuard';
import { movedFar } from '../saver/useExitOnInput';

describe('screensaver settings and launch', () => {
  it('reads stored settings and repairs bad values', () => {
    expect(parseSaverSettings(null)).toBeNull();
    expect(parseSaverSettings('nope')).toBeNull();
    expect(parseSaverSettings('[1]')).toBeNull();
    const s = parseSaverSettings('{"server":"http://nas:8080","set_id":3,"set_name":"קיץ","interval_sec":9999,"shuffle":"x"}')!;
    expect(s).toMatchObject({ server: 'http://nas:8080', set_id: 3, set_name: 'קיץ', interval_sec: 300, shuffle: true, all_monitors: true });
  });
  it('chooses the mode in a plain browser from the query', () => {
    expect(launchModeFromQuery('?mode=saver')).toBe('saver');
    expect(launchModeFromQuery('?mode=config')).toBe('config');
    expect(launchModeFromQuery('')).toBe('normal');
  });
  it('only a big mouse move ends the screensaver', () => {
    expect(movedFar({ x: 0, y: 0 }, { x: 5, y: 5 })).toBe(false);
    expect(movedFar({ x: 0, y: 0 }, { x: 40, y: 10 })).toBe(true);
  });
});

describe('page zoom guard', () => {
  const key = (k: string, extra: object = {}) => ({ key: k, code: '', ctrlKey: true, metaKey: false, altKey: false, ...extra });
  it('blocks Ctrl plus, minus and zero only', () => {
    for (const k of ['+', '=', '-', '0']) expect(isPageZoomKey(key(k))).toBe(true);
    expect(isPageZoomKey(key('a'))).toBe(false);
    expect(isPageZoomKey(key('+', { ctrlKey: false }))).toBe(false);
  });
});

describe('hidden folders', () => {
  it('hides [Originals] folders whatever the case', () => {
    expect(isHiddenFolder('[Originals]')).toBe(true);
    expect(isHiddenFolder(' [originals] ')).toBe(true);
    expect(isHiddenFolder('Originals')).toBe(false);
    expect(isHiddenFolder('2024')).toBe(false);
  });
});
