import { ApiError, errorMessage } from '../api/errors';
import { t, type StringKey } from '../i18n/strings';

/** A readable message for a failed source or server-folder request, using the details the server sends. */
export function sourceErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return errorMessage(error);
  const d = error.details ?? {};
  let key: StringKey | null = null;
  switch (error.code) {
    case 'path_unavailable': {
      const reason = typeof d['reason'] === 'string' ? d['reason'] : '';
      key = (['not_found', 'not_a_folder', 'access_denied', 'timeout'].includes(reason) ? `pathErr_${reason}` : 'pathErr_other') as StringKey;
      break;
    }
    case 'source_overlap':
      key = d['reserved'] === true ? 'sourceErr_reserved' : 'sourceErr_overlap';
      break;
    case 'already_exists':
      key = d['field'] === 'name' ? 'sourceErr_nameTaken' : 'sourceErr_exists';
      break;
    case 'already_running':
      key = 'sourceErr_running';
      break;
    case 'conflict':
      key = 'sourceErr_conflict';
      break;
    case 'validation_failed':
      key = 'sourceErr_invalid';
      break;
    case 'library_unavailable':
      key = 'scanLibraryUnavailable';
      break;
    case 'other_source':
      key = 'err_other_source';
      break;
    default:
      break;
  }
  return key ? t(key) : errorMessage(error);
}

/** Why a folder in the browser cannot be added. */
export function reasonText(reason: string | null | undefined): string {
  switch (reason) {
    case 'is_source':
      return t('reason_is_source');
    case 'inside_source':
      return t('reason_inside_source');
    case 'contains_source':
      return t('reason_contains_source');
    case 'reserved':
      return t('sourceErr_reserved');
    default:
      return '';
  }
}
