import { UrlCache, type ThumbResult } from '../lib/thumbs';
import { fetchImage, type Variant } from './images';

import { forgetDecoded } from './decode';

const cache = new UrlCache(24, (url) => {
  forgetDecoded(url);
  URL.revokeObjectURL(url);
});

/** Load a preview or full image, keeping the last few so that stepping back and forth is instant. */
export async function loadViewerImage(id: number, version: number, variant: Variant, signal: AbortSignal): Promise<ThumbResult> {
  const key = `${variant}:${id}:${version}`;
  const hit = cache.get(key);
  if (hit) return { state: 'ready', url: hit };
  const result = await fetchImage(id, variant, version, signal);
  if (result.state === 'ready') cache.set(key, result.url);
  return result;
}

export function peekViewerImage(id: number, version: number, variant: Variant): string | undefined {
  return cache.get(`${variant}:${id}:${version}`);
}
