import { invoke } from '@tauri-apps/api/core';

import { getToken } from '../api/client';
import { ApiError } from '../api/errors';
import { isTauri } from '../api/transport';
import type { AssetDetail } from '../api/types';
import { parseEditorList, type EditorList, type LaunchStyle } from '../lib/editors';
import type { WorkFile } from '../lib/editWatch';

/** External editors work only in the desktop app: the browser build has no work folder to give them. */
export const editingAvailable = (): boolean => isTauri();

export async function listEditors(): Promise<EditorList> {
  return isTauri() ? parseEditorList(await invoke('editors_list')) : { editors: [], default: null };
}
export async function detectEditors(): Promise<EditorList> {
  if (!isTauri()) throw new Error('Editors are only available in the desktop app.');
  return parseEditorList(await invoke('editors_detect'));
}
export async function addEditor(id: string, name: string, path: string, launch: LaunchStyle): Promise<EditorList> {
  return parseEditorList(await invoke('editors_add', { id, name, path, launch }));
}
export async function removeEditor(id: string): Promise<EditorList> {
  return parseEditorList(await invoke('editors_remove', { id }));
}
export async function setDefaultEditor(id: string | null): Promise<EditorList> {
  return parseEditorList(await invoke('editors_set_default', { id }));
}

export interface PreparedFile {
  path: string;
  name: string;
  reused: boolean;
}
export const prepareEdit = (assetId: number, fileName: string): Promise<PreparedFile> =>
  invoke('edit_prepare', { assetId, fileName, token: getToken() ?? '' });
export interface Launched {
  style: LaunchStyle;
  folder: string;
  /** A local web tool's page (always 127.0.0.1), already opened in the browser. */
  url: string | null;
}
export const launchEditor = (editorId: string, path: string): Promise<Launched> => invoke('edit_launch', { editorId, path });
export const openWorkFolder = (assetId: number): Promise<void> => invoke('edit_open_folder', { assetId });
export const scanEdits = (assetId: number): Promise<WorkFile[]> => invoke('edit_scan', { assetId });
export const stashEdit = (assetId: number, path: string): Promise<string> => invoke('edit_stash', { assetId, path });
export const discardEdit = (path: string): Promise<void> => invoke('edit_discard', { path });
export const endEdit = (assetId: number): Promise<void> => invoke('edit_end', { assetId });

export interface WorkInfo {
  folder: string;
  files: number;
  bytes: number;
}
export const workInfo = (): Promise<WorkInfo> => invoke('edit_work_info');
export const clearWork = (): Promise<void> => invoke('edit_clear_work');

/** Turn what an `edit_*` command rejected with into an ApiError when it came from the server. */
export function toEditError(error: unknown): Error {
  const text = typeof error === 'string' ? error : error instanceof Error ? error.message : '';
  const m = /^http (\d{3}) ?([a-z_]*)$/.exec(text);
  if (m) return new ApiError((m[2] || 'unknown') as ApiError['code'], Number(m[1]), text);
  if (text.startsWith('network')) return new ApiError('network', 0, text);
  return new Error(text || 'edit failed');
}

/** Send an edited file as a new version; the server names and links it. */
export async function uploadEdit(assetId: number, path: string, tool: string): Promise<AssetDetail> {
  let result: { status: number; body: string };
  try {
    result = await invoke('edit_upload', { assetId, path, tool, token: getToken() ?? '' });
  } catch (e) {
    throw toEditError(e);
  }
  let body: unknown = null;
  try {
    body = JSON.parse(result.body);
  } catch {
    // Not JSON (a proxy's error page, for example).
  }
  if (result.status >= 200 && result.status < 300 && body && typeof body === 'object') return body as AssetDetail;
  const err = (body && typeof body === 'object' ? body : {}) as { code?: string; message?: string };
  throw new ApiError((err.code ?? 'unknown') as ApiError['code'], result.status, err.message ?? `status ${result.status}`);
}
