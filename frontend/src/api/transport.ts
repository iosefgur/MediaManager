import { invoke } from '@tauri-apps/api/core';

/**
 * Sends an HTTP request to the photo server. Inside the desktop app this goes through the Rust
 * shell, which only reaches the configured server below /api/v1/. In a plain browser (tests and
 * development) it uses fetch against the configured origin.
 */
export const isTauri = (): boolean => typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;

let origin = '';
let nextId = 1;

export function getOrigin(): string {
  return origin;
}

export class AddressError extends Error {}

/** Validate and remember the server address. Returns the cleaned origin. */
export async function configureServer(raw: string): Promise<string> {
  const text = raw.trim();
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    throw new AddressError('bad address');
  }
  if ((url.protocol !== 'http:' && url.protocol !== 'https:') || (url.pathname !== '/' && url.pathname !== '') || url.search || url.hash || url.username) {
    throw new AddressError('bad address');
  }
  if (isTauri()) {
    try {
      origin = await invoke<string>('set_server', { origin: text });
    } catch {
      throw new AddressError('bad address');
    }
  } else {
    origin = url.origin;
  }
  return origin;
}

export class NetworkError extends Error {}

function abortError(): DOMException {
  return new DOMException('The request was cancelled.', 'AbortError');
}

/** Decode `4-byte length, JSON head, body` made by the Rust side. */
export function decodeTauriResponse(buffer: ArrayBuffer): Response {
  const view = new DataView(buffer);
  const headLength = view.getUint32(0);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, headLength))) as {
    status: number;
    headers: [string, string][];
  };
  const body = buffer.slice(4 + headLength);
  const noBody = head.status === 204 || head.status === 304 || head.status === 205;
  return new Response(noBody ? null : body, { status: head.status, headers: head.headers });
}

export async function transportFetch(request: Request): Promise<Response> {
  if (request.signal.aborted) throw abortError();
  if (!isTauri()) {
    const url = new URL(request.url);
    try {
      const hasBody = request.method !== 'GET' && request.method !== 'HEAD';
      return await fetch(origin + url.pathname + url.search, {
        method: request.method,
        headers: request.headers,
        body: hasBody ? await request.arrayBuffer() : undefined,
        signal: request.signal,
        redirect: 'manual',
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      throw new NetworkError('network');
    }
  }
  const url = new URL(request.url);
  const id = nextId++;
  const headers: [string, string][] = [];
  request.headers.forEach((value, key) => headers.push([key, value]));
  const body = request.method === 'GET' || request.method === 'HEAD' ? null : await request.text();
  const onAbort = () => void invoke('api_cancel', { id });
  request.signal.addEventListener('abort', onAbort, { once: true });
  try {
    const buffer = await invoke<ArrayBuffer>('api_request', {
      req: { id, method: request.method, path: url.pathname + url.search, headers, body: body || null },
    });
    return decodeTauriResponse(buffer);
  } catch (error) {
    if (request.signal.aborted) throw abortError();
    throw new NetworkError(String(error));
  } finally {
    request.signal.removeEventListener('abort', onAbort);
  }
}
