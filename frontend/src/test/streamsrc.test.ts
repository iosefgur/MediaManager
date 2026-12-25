import { describe, expect, it, vi } from 'vitest';

const tauri = vi.hoisted(() => ({ on: false }));
vi.mock('../api/transport', async (orig) => ({ ...(await orig<object>()), isTauri: () => tauri.on, getOrigin: () => 'http://srv.invalid' }));

import { playbackSrc } from '../platform/stream';

const TOKEN = 'a'.repeat(43);
const LINK = `/api/v1/stream/${TOKEN}/clip%20one.mp4`;

describe('playback address', () => {
  it('refuses what is not a stream link', () => {
    for (const bad of ['/api/v1/assets/1/image', `/api/v1/stream/${'a'.repeat(42)}/x.mp4`, `/api/v1/stream/${TOKEN}/a/b`]) expect(playbackSrc(bad)).toBeNull();
  });
  it('a browser reads straight from the server', () => {
    tauri.on = false;
    expect(playbackSrc(LINK)).toBe(`http://srv.invalid${LINK}`);
  });
  it('the desktop app reads through the shell scheme, with the token and name only', () => {
    tauri.on = true;
    expect(playbackSrc(LINK)).toMatch(/^(http:\/\/mmstream\.localhost|mmstream:\/\/localhost)\/a{43}\/clip%20one\.mp4$/);
  });
});
