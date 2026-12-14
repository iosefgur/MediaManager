import { describe, expect, it } from 'vitest';

import { canChangeFiles, canChangeSet } from '../lib/permissions';
import { editMenuItem } from '../components/editMenu';
import { useSession } from '../state/session';

const admin = { id: 1, role: 'admin' } as never;
const member = { id: 2, role: 'viewer' } as never;

import { render, screen } from '@testing-library/react';
import { createElement } from 'react';
import { ShortcutsDialog } from '../components/ShortcutsDialog';
import { useUi } from '../state/ui';

describe('permissions', () => {
  it('only an admin changes files', () => {
    expect(canChangeFiles(admin)).toBe(true);
    expect(canChangeFiles(member)).toBe(false);
    expect(canChangeFiles(null)).toBe(false);
  });
  it('any member changes any set', () => {
    expect(canChangeSet(member)).toBe(true);
    expect(canChangeSet(admin)).toBe(true);
    expect(canChangeSet(null)).toBe(false);
  });
  it('hides Edit in for members', () => {
    useSession.setState({ user: member });
    expect(editMenuItem(5)).toBeNull();
    useSession.setState({ user: admin });
    expect(editMenuItem(5)).not.toBeNull();
  });
  it('shows the edit shortcut rows to the admin only', () => {
    useUi.setState({ shortcutsOpen: true });
    useSession.setState({ user: member });
    const m = render(createElement(ShortcutsDialog));
    expect(screen.queryAllByText('E')).toHaveLength(0);
    m.unmount();
    useSession.setState({ user: admin });
    render(createElement(ShortcutsDialog));
    expect(screen.getAllByText('E').length).toBeGreaterThan(0);
  });
});
