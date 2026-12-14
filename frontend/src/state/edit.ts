import { create } from 'zustand';

import { api, call } from '../api/client';
import { ApiError, errorMessage } from '../api/errors';
import { t, type StringKey } from '../i18n/strings';
import { dismiss, snapshot, START, stepWatch, type Baseline, type WatchState, type WorkFile } from '../lib/editWatch';
import { defaultEditor } from '../lib/editors';
import { canChangeFiles } from '../lib/permissions';
import {
  discardEdit,
  editingAvailable,
  endEdit,
  launchEditor,
  type Launched,
  prepareEdit,
  scanEdits,
  stashEdit,
  toEditError,
  uploadEdit,
} from '../platform/editors';
import { useEditors } from './editors';
import { newPendingId, usePending, type PendingEdit } from './pendingEdits';
import { useSession } from './session';
import { toast, toastError } from './toast';
import { useUi } from './ui';

export type EditStatus = 'starting' | 'editing' | 'ready' | 'saving' | 'saved' | 'pending' | 'error';

export interface EditSession {
  assetId: number;
  photoName: string;
  editorId: string;
  editorName: string;
  baseline: Baseline;
  watch: WatchState;
  status: EditStatus;
  /** The edited file offered for saving. */
  ready: WorkFile | null;
  /** The new version, once saved. */
  savedId: number | null;
  error: string | null;
  /** How the editor was started, and where its files are. */
  launched: Launched | null;
}

interface EditState {
  sessions: Record<number, EditSession>;
}

export const useEdit = create<EditState>(() => ({ sessions: {} }));

function patch(assetId: number, change: Partial<EditSession>): void {
  useEdit.setState((s) => {
    const old = s.sessions[assetId];
    return old ? { sessions: { ...s.sessions, [assetId]: { ...old, ...change } } } : s;
  });
}

function drop(assetId: number): void {
  useEdit.setState((s) => {
    const next = { ...s.sessions };
    delete next[assetId];
    return { sessions: next };
  });
}

/** What went wrong in words a person can act on. */
export function editErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    const map: Partial<Record<ApiError['code'], StringKey>> = {
      payload_too_large: 'editErr_tooLarge',
      already_exists: 'editErr_exists',
      file_missing: 'editErr_missing',
      library_unavailable: 'editErr_unavailable',
    };
    const key = map[error.code];
    if (key) return t(key);
    return errorMessage(error);
  }
  return error instanceof Error && error.message ? error.message : t('err_unknown');
}

// ---- watching the work folder ----------------------------------------------------------------
let timer: ReturnType<typeof setInterval> | undefined;
let looking = false;
export const POLL_MS = 1500;

async function look(): Promise<void> {
  if (looking) return;
  looking = true;
  try {
    for (const s of Object.values(useEdit.getState().sessions)) {
      if (s.status !== 'editing' && s.status !== 'ready') continue;
      let files: WorkFile[];
      try {
        files = await scanEdits(s.assetId);
      } catch {
        continue;
      }
      const now = useEdit.getState().sessions[s.assetId];
      if (!now || (now.status !== 'editing' && now.status !== 'ready')) continue;
      const step = stepWatch(now.watch, now.baseline, files);
      patch(s.assetId, { watch: step.state, ready: step.ready, status: step.ready ? 'ready' : 'editing' });
    }
  } finally {
    looking = false;
  }
}

function ensureWatching(): void {
  if (timer) return;
  timer = setInterval(() => {
    const active = Object.values(useEdit.getState().sessions).some((s) => s.status === 'editing' || s.status === 'ready');
    if (!active) {
      clearInterval(timer);
      timer = undefined;
      return;
    }
    void look();
  }, POLL_MS);
}

// ---- the flow ----------------------------------------------------------------------------------

/** Download the photo's own file, open it in the editor, and start watching for the result. */
export async function startEdit(assetId: number, editorId?: string): Promise<void> {
  if (!canChangeFiles(useSession.getState().user)) return;
  if (!editingAvailable()) {
    toastError(t('editNeedsDesktop'));
    return;
  }
  const list = useEditors.getState().list;
  const editor = editorId ? list.editors.find((e) => e.id === editorId) : defaultEditor(list);
  if (!editor) {
    toast(t('editNoEditor'));
    useUi.getState().openSettings('editors');
    return;
  }
  const existing = useEdit.getState().sessions[assetId];
  if (existing && (existing.status === 'saving' || existing.status === 'starting')) return;

  useEdit.setState((s) => ({
    sessions: {
      ...s.sessions,
      [assetId]: { assetId, photoName: '', editorId: editor.id, editorName: editor.name, baseline: {}, watch: START, status: 'starting', ready: null, savedId: null, error: null, launched: null },
    },
  }));
  toast(t('editOpening', { editor: editor.name }));
  try {
    const detail = await call(api.GET('/assets/{id}', { params: { path: { id: assetId } } }));
    const file = detail.files.find((f) => f.status !== 'missing') ?? detail.files[0];
    if (!file) throw new ApiError('file_missing', 404, 'no file');
    patch(assetId, { photoName: file.file_name });
    const prepared = await prepareEdit(assetId, file.file_name);
    const baseline = snapshot(await scanEdits(assetId));
    const launched = await launchEditor(editor.id, prepared.path);
    patch(assetId, { baseline, status: 'editing', launched });
    ensureWatching();
  } catch (e) {
    const err = e instanceof ApiError ? e : toEditError(e);
    drop(assetId);
    void endEdit(assetId).catch(() => undefined);
    toastError(editErrorText(err));
  }
}

/** The person said "Keep editing": do not offer this version again, but a newer one. */
export function keepEditing(assetId: number): void {
  const s = useEdit.getState().sessions[assetId];
  if (!s?.ready) return;
  patch(assetId, { watch: dismiss(s.watch, s.ready), ready: null, status: 'editing', error: null });
}

/** Throw the work copies away. */
export async function discardSession(assetId: number): Promise<void> {
  drop(assetId);
  try {
    await endEdit(assetId);
  } catch (e) {
    toastError(editErrorText(toEditError(e)));
  }
}

export function closeBanner(assetId: number): void {
  drop(assetId);
}

async function keepForLater(s: EditSession, file: WorkFile): Promise<void> {
  const user = useSession.getState().user;
  if (!user) throw new Error(t('err_unauthenticated'));
  const path = await stashEdit(s.assetId, file.path);
  const item: PendingEdit = {
    id: newPendingId(),
    userId: user.id,
    assetId: s.assetId,
    photoName: s.photoName,
    tool: s.editorId,
    toolName: s.editorName,
    path,
    fileName: file.name,
    size: file.size,
    createdAt: new Date().toISOString(),
  };
  usePending.getState().add(item);
  await endEdit(s.assetId).catch(() => undefined);
  patch(s.assetId, { status: 'pending', ready: null, error: null });
}

/** The server could not be reached (or is down): the edit is kept on this PC to send later. */
function serverUnreachable(e: unknown): boolean {
  return e instanceof ApiError && (e.code === 'network' || e.code === 'unavailable' || e.status === 0 || e.status === 502 || e.status === 503 || e.status === 504);
}

/** "Save as new version": the server stores it on this PC; if it cannot be reached, keep it for later. */
export async function saveEdit(assetId: number): Promise<void> {
  const s = useEdit.getState().sessions[assetId];
  const file = s?.ready;
  if (!s || !file || s.status === 'saving') return;
  patch(assetId, { status: 'saving', error: null });
  try {
    const detail = await uploadEdit(assetId, file.path, s.editorId);
    await endEdit(assetId).catch(() => undefined);
    patch(assetId, { status: 'saved', savedId: detail.id, ready: null });
  } catch (e) {
    let failure: unknown = e;
    if (serverUnreachable(e)) {
      try {
        await keepForLater(s, file);
        return;
      } catch (inner) {
        failure = inner;
      }
    }
    const text = editErrorText(failure);
    patch(assetId, { status: 'ready', error: text });
    toastError(text);
  }
}

/** Upload an edit that was kept for later. Returns true when it is now in the library. */
export async function uploadPending(item: PendingEdit): Promise<boolean> {
  try {
    await uploadEdit(item.assetId, item.path, item.tool);
    await discardEdit(item.path).catch(() => undefined);
    usePending.getState().remove(item.id);
    return true;
  } catch (e) {
    toastError(editErrorText(e));
    return false;
  }
}

export async function discardPending(item: PendingEdit): Promise<void> {
  await discardEdit(item.path).catch(() => undefined);
  usePending.getState().remove(item.id);
}
