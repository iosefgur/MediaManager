import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../api/errors';
import { RETRY_AFTER_MS, useAutoRetry } from '../data/autoRetry';
import { usePager, type FetchPage } from '../data/pager';
import { useLive } from '../state/events';

const net = () => new ApiError('network', 0, 'down');

beforeEach(() => {
  vi.useFakeTimers();
  useLive.setState({ connection: 'live' });
});
afterEach(() => vi.useRealTimers());

describe('one automatic retry after a network error', () => {
  it('retries after 2 s when the connection is open, once, and not for other errors', () => {
    const retry = vi.fn();
    const { rerender } = renderHook(({ e }) => useAutoRetry(e, false, retry), { initialProps: { e: net() as unknown } });
    act(() => void vi.advanceTimersByTime(RETRY_AFTER_MS - 1));
    expect(retry).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(2));
    expect(retry).toHaveBeenCalledTimes(1);
    rerender({ e: net() }); // the retry failed again: no loop
    act(() => void vi.advanceTimersByTime(10000));
    expect(retry).toHaveBeenCalledTimes(1);
    rerender({ e: new ApiError('forbidden', 403, 'no') });
    act(() => void vi.advanceTimersByTime(10000));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it('waits for the live connection to come back, then retries at once; nothing without an error', () => {
    useLive.setState({ connection: 'waiting' });
    const retry = vi.fn();
    renderHook(() => useAutoRetry(net(), false, retry));
    act(() => void vi.advanceTimersByTime(10000));
    expect(retry).not.toHaveBeenCalled();
    act(() => useLive.setState({ connection: 'live' }));
    act(() => void vi.advanceTimersByTime(1));
    expect(retry).toHaveBeenCalledTimes(1);
    const quiet = vi.fn();
    renderHook(() => useAutoRetry(null, false, quiet));
    act(() => void vi.advanceTimersByTime(10000));
    expect(quiet).not.toHaveBeenCalled();
  });

  it('a list sends the same request again, and a real failure keeps its error for Try again', async () => {
    let calls = 0;
    const fetchPage: FetchPage = vi.fn(async () => {
      calls++;
      if (calls === 1) throw net();
      return { items: [], next: null, prev: null };
    });
    const { result } = renderHook(() => usePager('q', fetchPage, 0));
    await act(async () => void (await vi.advanceTimersByTimeAsync(10)));
    expect(result.current.error).toBeInstanceOf(ApiError);
    await act(async () => void (await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS + 10)));
    expect(calls).toBe(2);
    expect(result.current.error).toBeNull();

    calls = -100; // every call fails
    const failing: FetchPage = vi.fn(async () => {
      throw net();
    });
    const again = renderHook(() => usePager('q2', failing, 0));
    await act(async () => void (await vi.advanceTimersByTimeAsync(10)));
    await act(async () => void (await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS * 3)));
    expect(failing).toHaveBeenCalledTimes(2);
    expect(again.result.current.error).toBeInstanceOf(ApiError);
    await act(async () => again.result.current.reload());
    await act(async () => void (await vi.advanceTimersByTimeAsync(10)));
    expect(failing).toHaveBeenCalledTimes(3);
  });
});
