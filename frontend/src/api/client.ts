import createClient, { type Middleware } from 'openapi-fetch';

import { ApiError, type ErrorBody } from './errors';
import type { components, paths } from './schema';
import { NetworkError, transportFetch } from './transport';

export type Schemas = components['schemas'];

let token: string | null = null;
let onUnauthenticated: (() => void) | null = null;

export function setToken(value: string | null): void {
  token = value;
}
export function getToken(): string | null {
  return token;
}
export function setUnauthenticatedHandler(handler: (() => void) | null): void {
  onUnauthenticated = handler;
}

const auth: Middleware = {
  onRequest({ request }) {
    if (token) request.headers.set('Authorization', `Bearer ${token}`);
    return request;
  },
  onResponse({ response, request }) {
    if (response.status === 401 && token && !request.url.endsWith('/auth/login') && !request.url.endsWith('/me/password')) {
      onUnauthenticated?.();
    }
    return undefined;
  },
};

// The host in baseUrl is ignored: the transport always uses the configured server.
export const api = createClient<paths>({
  baseUrl: 'http://server.invalid/api/v1',
  fetch: async (request) => {
    try {
      return await transportFetch(request);
    } catch (error) {
      if (error instanceof NetworkError) throw new ApiError('network', 0, error.message);
      throw error;
    }
  },
});
api.use(auth);

interface AnyResult {
  data?: unknown;
  error?: unknown;
  response: Response;
}

/** Unwrap an openapi-fetch result: return data or throw an ApiError. */
export async function call<R extends AnyResult>(promise: Promise<R>): Promise<Exclude<R['data'], undefined>> {
  const { data, error, response } = await promise;
  if (response.ok) return data as Exclude<R['data'], undefined>;
  const body = (typeof error === 'object' && error !== null ? error : {}) as Partial<ErrorBody>;
  const retry = Number(response.headers.get('Retry-After'));
  throw new ApiError(
    (body.code ?? 'unknown') as ApiError['code'],
    response.status,
    body.message ?? response.statusText,
    body.details,
    Number.isFinite(retry) && retry > 0 ? retry : undefined,
  );
}
