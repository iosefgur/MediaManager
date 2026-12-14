/**
 * Keeps pictures decoded in memory, so showing one never waits for the decoder and a frame is
 * never blank. Bounded by the number of pixels, oldest first.
 */
const MAX_PIXELS = 160_000_000;

interface Entry {
  img: HTMLImageElement;
  pixels: number;
}

const decoded = new Map<string, Entry>();
const pending = new Map<string, Promise<void>>();
let total = 0;

export const isDecoded = (url: string): boolean => decoded.has(url);

function remember(url: string, img: HTMLImageElement): void {
  const pixels = Math.max(1, img.naturalWidth * img.naturalHeight);
  decoded.set(url, { img, pixels });
  total += pixels;
  // The newest stays; the oldest go until the total fits.
  for (const [key, e] of decoded) {
    if (total <= MAX_PIXELS || key === url) break;
    decoded.delete(key);
    total -= e.pixels;
  }
}

/** Forget a picture (its object URL was released). */
export function forgetDecoded(url: string): void {
  const e = decoded.get(url);
  if (e) {
    decoded.delete(url);
    total -= e.pixels;
  }
}

/** Decode off the main path. Resolves when the browser holds the decoded picture; rejects if it cannot be decoded. */
export function ensureDecoded(url: string): Promise<void> {
  const hit = decoded.get(url);
  if (hit) {
    decoded.delete(url);
    decoded.set(url, hit);
    return Promise.resolve();
  }
  const running = pending.get(url);
  if (running) return running;
  const img = new Image();
  img.decoding = 'async';
  img.src = url;
  const p = (typeof img.decode === 'function' ? img.decode() : Promise.resolve())
    .then(() => remember(url, img))
    .finally(() => pending.delete(url));
  pending.set(url, p);
  return p;
}

export function decodedStats(): { count: number; pixels: number } {
  return { count: decoded.size, pixels: total };
}
