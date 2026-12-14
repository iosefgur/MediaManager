import { describe, expect, it } from 'vitest';

import { changedFiles, dismiss, newest, snapshot, START, stepWatch, type WorkFile } from '../lib/editWatch';
import { checkNewEditor, defaultEditor, isToolId, looksLikeExePath, parseEditorList, suggestToolId } from '../lib/editors';
import { parsePending } from '../state/pendingEdits';

const file = (name: string, size: number, modified_ms: number): WorkFile => ({ path: `C:\\w\\1\\${name}`, name, size, modified_ms });

describe('tool ids', () => {
  it('follow the server pattern', () => {
    expect(isToolId('gimp')).toBe(true);
    expect(isToolId('paint-net')).toBe(true);
    expect(isToolId('GIMP')).toBe(false);
    expect(isToolId('')).toBe(false);
    expect(isToolId('a'.repeat(21))).toBe(false);
    expect(isToolId('a_b')).toBe(false);
  });
  it('are suggested from names', () => {
    expect(suggestToolId('Paint.NET')).toBe('paint-net');
    expect(suggestToolId('My Editor 2')).toBe('my-editor-2');
    expect(suggestToolId('עורך')).toBe('editor');
    expect(suggestToolId('x'.repeat(40))).toHaveLength(20);
    expect(isToolId(suggestToolId('A very long editor name indeed'))).toBe(true);
  });
});

describe('adding an editor', () => {
  it('needs a full path to an exe', () => {
    expect(looksLikeExePath('C:\\Program Files\\GIMP 2\\bin\\gimp-2.10.exe')).toBe(true);
    expect(looksLikeExePath('"C:\\Tools\\a.exe"')).toBe(true);
    expect(looksLikeExePath('\\\\nas\\share\\a.exe')).toBe(true);
    expect(looksLikeExePath('a.exe')).toBe(false);
    expect(looksLikeExePath('C:\\Tools\\a.txt')).toBe(false);
    expect(looksLikeExePath('C:\\Tools\\..\\a.exe')).toBe(false);
  });
  it('names the first problem', () => {
    const ok = { id: 'x', name: 'X', path: 'C:\\x.exe' };
    expect(checkNewEditor(ok)).toBeNull();
    expect(checkNewEditor({ ...ok, name: ' ' })).toBe('name');
    expect(checkNewEditor({ ...ok, id: 'X Y' })).toBe('toolId');
    expect(checkNewEditor({ ...ok, path: 'x' })).toBe('path');
  });
});

describe('the editor list', () => {
  it('keeps what is valid and starts with launch style "file"', () => {
    const list = parseEditorList({
      editors: [{ id: 'gimp', name: 'GIMP', path: 'C:\\g.exe', detected: true }, { id: 'BAD ID', name: 'x', path: 'y' }, { id: 'iopaint', name: 'IOPaint', path: 'C:\\i.exe', launch: 'web' }, 5],
      default: 'gimp',
    });
    expect(list.editors.map((e) => [e.id, e.launch])).toEqual([['gimp', 'file'], ['iopaint', 'web']]);
    expect(list.default).toBe('gimp');
    expect(parseEditorList({ editors: [], default: 'nope' }).default).toBeNull();
    expect(parseEditorList(null)).toEqual({ editors: [], default: null });
  });
  it('uses the default, or the only editor', () => {
    const e = (id: string) => ({ id, name: id, path: 'C:\\a.exe', detected: false, launch: 'file' as const });
    expect(defaultEditor({ editors: [e('a'), e('b')], default: 'b' })?.id).toBe('b');
    expect(defaultEditor({ editors: [e('a')], default: null })?.id).toBe('a');
    expect(defaultEditor({ editors: [e('a'), e('b')], default: null })).toBeNull();
  });
});

describe('watching the work folder', () => {
  const base = snapshot([file('IMG.jpg', 100, 1000)]);
  it('sees new and changed files only', () => {
    expect(changedFiles(base, [file('IMG.jpg', 100, 1000)])).toEqual([]);
    expect(changedFiles(base, [file('IMG.jpg', 120, 1000)])).toHaveLength(1);
    expect(changedFiles(base, [file('IMG.jpg', 100, 2000)])).toHaveLength(1);
    expect(changedFiles(base, [file('IMG.jpg', 100, 1000), file('IMG.png', 5, 1500)]).map((f) => f.name)).toEqual(['IMG.png']);
  });
  it('offers the newest', () => {
    expect(newest([file('a.png', 1, 5), file('b.png', 1, 9)])?.name).toBe('b.png');
    expect(newest([])).toBeNull();
  });
  it('offers a file once it has stopped changing', () => {
    let state = START;
    const first = stepWatch(state, base, [file('IMG.png', 10, 3000)]);
    expect(first.ready).toBeNull();
    state = first.state;
    // Still being written.
    const second = stepWatch(state, base, [file('IMG.png', 20, 3100)]);
    expect(second.ready).toBeNull();
    const third = stepWatch(second.state, base, [file('IMG.png', 20, 3100)]);
    expect(third.ready?.name).toBe('IMG.png');
  });
  it('does not offer a version again after "keep editing", but does offer a newer one', () => {
    const f = file('IMG.png', 20, 3100);
    let r = stepWatch(stepWatch(START, base, [f]).state, base, [f]);
    expect(r.ready).not.toBeNull();
    const kept = dismiss(r.state, r.ready!);
    r = stepWatch(kept, base, [f]);
    expect(r.ready).toBeNull();
    const newer = file('IMG.png', 30, 4000);
    r = stepWatch(stepWatch(r.state, base, [newer]).state, base, [newer]);
    expect(r.ready?.size).toBe(30);
  });
  it('offers nothing when there is no change', () => {
    expect(stepWatch(START, base, [file('IMG.jpg', 100, 1000)]).ready).toBeNull();
  });
});

describe('pending edits', () => {
  const item = { id: 'a1', userId: 3, assetId: 7, photoName: 'x.jpg', tool: 'gimp', toolName: 'GIMP', path: 'C:\\p\\x.png', fileName: 'x.png', size: 5, createdAt: '2026-01-01T00:00:00Z' };
  it('reads a stored list back', () => {
    expect(parsePending(JSON.stringify([item]))).toEqual([item]);
  });
  it('drops broken entries, repeated ids and bad tool ids, and survives garbage', () => {
    const text = JSON.stringify([item, { ...item }, { ...item, id: 'b', tool: 'Bad Tool' }, { ...item, id: 'c', assetId: 'x' }, { id: 'd' }, null, 4]);
    expect(parsePending(text).map((p) => p.id)).toEqual(['a1']);
    expect(parsePending('not json')).toEqual([]);
    expect(parsePending('{"a":1}')).toEqual([]);
    expect(parsePending(null)).toEqual([]);
  });
  it('fills missing optional fields', () => {
    const [p] = parsePending(JSON.stringify([{ id: 'z', userId: 1, assetId: 2, path: 'C:\\p\\z.png', tool: 'krita' }]));
    expect(p).toMatchObject({ photoName: '', toolName: 'krita', size: 0, fileName: '' });
  });
});
