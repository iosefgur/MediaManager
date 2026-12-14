import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { EditBanner } from '../components/EditBanner';
import { useEdit, type EditSession } from '../state/edit';

function session(over: Partial<EditSession>): EditSession {
  return {
    assetId: 1,
    photoName: 'a.jpg',
    editorId: 'e',
    editorName: 'Editor',
    baseline: {} as EditSession['baseline'],
    watch: {} as EditSession['watch'],
    status: 'ready',
    ready: null,
    savedId: null,
    error: null,
    launched: null,
    ...over,
  };
}

describe('EditBanner', () => {
  it('renders nothing for an empty store without looping', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    useEdit.setState({ sessions: {} });
    render(<EditBanner />);
    expect(screen.queryByTestId('edit-banners')).toBeNull();
    expect(err).not.toHaveBeenCalled();
    err.mockRestore();
  });

  it('renders sessions without looping', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    useEdit.setState({ sessions: { 1: session({}), 2: session({ assetId: 2, status: 'starting' }) } });
    render(<EditBanner />);
    expect(screen.getAllByTestId('edit-banner')).toHaveLength(1);
    expect(err).not.toHaveBeenCalled();
    err.mockRestore();
    useEdit.setState({ sessions: {} });
  });
});
