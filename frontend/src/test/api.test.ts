import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, call, setToken } from '../api/client';
import { ApiError, errorMessage } from '../api/errors';
import { configureServer, decodeTauriResponse } from '../api/transport';

function reply(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(body === null ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
}

describe('API client', () => {
  const fetchMock = vi.fn();
  beforeEach(async () => {
    vi.stubGlobal('fetch', fetchMock);
    fetchMock.mockReset();
    await configureServer('http://nas.local:8080/');
    setToken('tok');
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    setToken(null);
  });

  it('sends the token only in the Authorization header, to the configured server', async () => {
    fetchMock.mockResolvedValue(reply(200, { id: 1, username: 'a', display_name: 'A', role: 'admin', is_active: true }));
    await call(api.GET('/me'));
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe('http://nas.local:8080/api/v1/me');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer tok');
  });

  it('turns an error body into an ApiError with details', async () => {
    fetchMock.mockResolvedValue(reply(409, { code: 'revision_conflict', message: 'x', details: { current_revision: 7 } }));
    const error = await call(api.PUT('/me/password', { body: { current_password: 'a', new_password: 'bbbbbbbbbbbb' } })).catch((e) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('revision_conflict');
    expect((error as ApiError).currentRevision).toBe(7);
  });

  it('reads Retry-After for a locked account', async () => {
    fetchMock.mockResolvedValue(reply(429, { code: 'account_locked', message: 'x' }, { 'Retry-After': '900' }));
    const error = (await call(api.POST('/auth/login', { body: { username: 'a', password: 'b', client_name: 'c' } })).catch((e) => e)) as ApiError;
    expect(errorMessage(error)).toContain('15 minutes');
  });

  it('knows the new error codes', () => {
    expect(errorMessage(new ApiError('payload_too_large', 413, ''))).toMatch(/too large/);
    expect(errorMessage(new ApiError('image_unreadable', 404, ''))).toMatch(/decoded/);
    expect(errorMessage(new ApiError('network', 0, ''))).toMatch(/Cannot reach/);
  });

  it('cancels a request through an AbortSignal', async () => {
    fetchMock.mockImplementation((_u: string, init: RequestInit) => new Promise((_, reject) => init.signal!.addEventListener('abort', () => reject(new DOMException('a', 'AbortError')))));
    const controller = new AbortController();
    const pending = call(api.GET('/status', { signal: controller.signal })).catch((e) => e);
    controller.abort();
    expect(((await pending) as DOMException).name).toBe('AbortError');
  });

  it('refuses addresses with a path or credentials', async () => {
    await expect(configureServer('http://x/api')).rejects.toThrow();
    await expect(configureServer('ftp://x')).rejects.toThrow();
    await expect(configureServer('http://u:p@x')).rejects.toThrow();
  });
});

describe('Tauri response decoding', () => {
  it('splits head and body', async () => {
    const head = new TextEncoder().encode(JSON.stringify({ status: 404, headers: [['content-type', 'application/json']] }));
    const body = new TextEncoder().encode('{"code":"preview_not_ready","message":"m"}');
    const buffer = new Uint8Array(4 + head.length + body.length);
    new DataView(buffer.buffer).setUint32(0, head.length);
    buffer.set(head, 4);
    buffer.set(body, 4 + head.length);
    const response = decodeTauriResponse(buffer.buffer);
    expect(response.status).toBe(404);
    expect(await response.json()).toMatchObject({ code: 'preview_not_ready' });
  });
});
