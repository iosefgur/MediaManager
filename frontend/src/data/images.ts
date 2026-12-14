import { api, call } from '../api/client';
import { ApiError } from '../api/errors';
import { ThumbLoader, UrlCache, type ThumbResult } from '../lib/thumbs';

export type Variant = 'thumb' | 'preview' | 'full';

export async function fetchImage(
  id: number,
  variant: Variant,
  version: number,
  signal: AbortSignal,
): Promise<ThumbResult> {
  try {
    const blob = await call(
      api.GET('/assets/{id}/image', {
        params: { path: { id }, query: { variant, edit_version: version } },
        parseAs: 'blob',
        signal,
      }),
    );
    return { state: 'ready', url: URL.createObjectURL(blob as unknown as Blob) };
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.code === 'preview_not_ready') return { state: 'not_ready' };
      if (error.code === 'image_unreadable') return { state: 'unreadable' };
      if (error.code === 'file_missing') return { state: 'missing' };
    }
    throw error;
  }
}

export const thumbs = new ThumbLoader(
  (id, version, signal) => fetchImage(id, 'thumb', version, signal),
  new UrlCache(700),
  6,
);
