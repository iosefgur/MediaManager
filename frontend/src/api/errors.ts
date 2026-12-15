import { t, type StringKey } from '../i18n/strings';
import type { components } from './schema';

export type ErrorBody = components['schemas']['Error'];

export class ApiError extends Error {
  constructor(
    readonly code: ErrorBody['code'] | 'network' | 'unknown',
    readonly status: number,
    message: string,
    readonly details?: Record<string, unknown>,
    readonly retryAfter?: number,
  ) {
    super(message);
  }

  get currentRevision(): number | undefined {
    const v = this.details?.['current_revision'];
    return typeof v === 'number' ? v : undefined;
  }
}

/** The server answered a list request without `prev_cursor`: it predates paging in both directions. */
export class ServerTooOldError extends Error {
  constructor() {
    super('The server does not support paging in both directions.');
  }
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

/** A readable, translated message for any error. */
export function errorMessage(error: unknown): string {
  if (error instanceof ServerTooOldError) return t('err_server_too_old');
  if (error instanceof ApiError) {
    if (error.code === 'account_locked') {
      return t('err_account_locked', { minutes: Math.max(1, Math.ceil((error.retryAfter ?? 900) / 60)) });
    }
    const key = `err_${error.code}` as StringKey;
    // An unknown code has no string; the lookup then gives undefined.
    return (t(key) as string | undefined) || t('err_unknown');
  }
  return t('err_unknown');
}
