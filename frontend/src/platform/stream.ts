import { getOrigin, isTauri } from '../api/transport';
import { isStreamPath } from '../lib/video';

/**
 * The address a `<video>` reads a stream link from. In the desktop app the web view cannot reach
 * the network, so it goes through the shell's `mmstream` scheme (`src-tauri/src/stream.rs`):
 * `http://mmstream.localhost/<token>/<name>` on Windows, `mmstream://localhost/...` elsewhere.
 * A browser build reads the server directly. The link is a password for some hours: it is never
 * logged or kept. Null when `urlPath` is not a stream link.
 */
export function playbackSrc(urlPath: string): string | null {
  if (!isStreamPath(urlPath)) return null;
  const rest = urlPath.slice('/api/v1/stream/'.length);
  if (!isTauri()) return `${getOrigin()}${urlPath}`;
  const windows = typeof navigator !== 'undefined' && /Windows/i.test(navigator.userAgent);
  return windows ? `http://mmstream.localhost/${rest}` : `mmstream://localhost/${rest}`;
}
