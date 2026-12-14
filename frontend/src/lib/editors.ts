/** Pure helpers for the list of external editors (the list itself is kept by the Rust shell). */

/** How the program is started: with the file, on its own (the person opens the file), or as a local web tool. */
export type LaunchStyle = 'file' | 'app' | 'web';
export const LAUNCH_STYLES: LaunchStyle[] = ['file', 'app', 'web'];
export const isLaunchStyle = (x: unknown): x is LaunchStyle => x === 'file' || x === 'app' || x === 'web';

export interface Editor {
  id: string;
  name: string;
  path: string;
  /** Found by the app, as opposed to added by the person. */
  detected: boolean;
  launch: LaunchStyle;
}

export interface EditorList {
  editors: Editor[];
  default: string | null;
}

/** The server's rule for the `tool` field of a new version. */
export const TOOL_ID = /^[a-z0-9-]{1,20}$/;

export const isToolId = (text: string): boolean => TOOL_ID.test(text);

/** A short id from a display name: "Paint.NET" gives "paint-net". Non-Latin names give "editor". */
export function suggestToolId(name: string): string {
  const id = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 20)
    .replace(/-+$/g, '');
  return id || 'editor';
}

/** An absolute Windows path to an .exe file, without `..`. The Rust side checks again and that the file exists. */
export function looksLikeExePath(path: string): boolean {
  const p = path.trim().replace(/^"(.*)"$/, '$1');
  if (!/^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+\\).+\.exe$/i.test(p)) return false;
  return !p.split('\\').some((part) => part === '..');
}

export type NewEditorProblem = 'name' | 'toolId' | 'path' | null;

export function checkNewEditor(input: { id: string; name: string; path: string }): NewEditorProblem {
  if (!input.name.trim() || input.name.trim().length > 60) return 'name';
  if (!isToolId(input.id)) return 'toolId';
  if (!looksLikeExePath(input.path)) return 'path';
  return null;
}

/** The editor the E key uses: the chosen default, or the only one there is. */
export function defaultEditor(list: EditorList): Editor | null {
  const chosen = list.editors.find((e) => e.id === list.default);
  if (chosen) return chosen;
  return list.editors.length === 1 ? list.editors[0]! : null;
}

/** Parse what the Rust shell sent, tolerating anything. */
export function parseEditorList(raw: unknown): EditorList {
  const empty: EditorList = { editors: [], default: null };
  if (typeof raw !== 'object' || raw === null) return empty;
  const r = raw as Record<string, unknown>;
  const editors = Array.isArray(r['editors'])
    ? (r['editors'] as unknown[]).flatMap((e): Editor[] => {
        if (typeof e !== 'object' || e === null) return [];
        const o = e as Record<string, unknown>;
        return typeof o['id'] === 'string' && typeof o['name'] === 'string' && typeof o['path'] === 'string' && isToolId(o['id'])
          ? [{ id: o['id'], name: o['name'], path: o['path'], detected: o['detected'] === true, launch: isLaunchStyle(o['launch']) ? o['launch'] : 'file' }]
          : [];
      })
    : [];
  const def = typeof r['default'] === 'string' && editors.some((e) => e.id === r['default']) ? (r['default'] as string) : null;
  return { editors, default: def };
}
