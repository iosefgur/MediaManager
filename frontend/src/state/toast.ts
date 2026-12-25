import { create } from 'zustand';

interface Toast {
  id: number;
  text: string;
  kind: 'info' | 'error';
}
interface ToastState {
  toasts: Toast[];
  show: (text: string, kind?: Toast['kind']) => void;
  dismiss: (id: number) => void;
}

let next = 1;
const timers = new Map<number, ReturnType<typeof setTimeout>>();
export const useToasts = create<ToastState>((set, get) => ({
  toasts: [],
  show: (text, kind = 'info') => {
    // An identical toast already shown is not added again; its timer starts over.
    const same = get().toasts.find((x) => x.text === text && x.kind === kind);
    const id = same ? same.id : next++;
    const old = timers.get(id);
    if (old) clearTimeout(old);
    if (!same) set((s) => ({ toasts: [...s.toasts.slice(-3), { id, text, kind }] }));
    timers.set(
      id,
      setTimeout(() => {
        timers.delete(id);
        set((s) => ({ toasts: s.toasts.filter((x) => x.id !== id) }));
      }, kind === 'error' ? 8000 : 4000),
    );
  },
  dismiss: (id) => {
    const old = timers.get(id);
    if (old) clearTimeout(old);
    timers.delete(id);
    set((s) => ({ toasts: s.toasts.filter((x) => x.id !== id) }));
  },
}));

export const toast = (text: string): void => useToasts.getState().show(text);
export const toastError = (text: string): void => useToasts.getState().show(text, 'error');
