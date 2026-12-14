/**
 * The web view zooms the whole page on Ctrl+wheel and Ctrl +/−/0. This app has its own zoom
 * (the viewer and the thumbnail size), so the page zoom is switched off everywhere.
 */
export function isPageZoomKey(e: Pick<KeyboardEvent, 'key' | 'code' | 'ctrlKey' | 'metaKey' | 'altKey'>): boolean {
  if (!(e.ctrlKey || e.metaKey) || e.altKey) return false;
  return ['+', '=', '-', '_', '0'].includes(e.key) || ['NumpadAdd', 'NumpadSubtract', 'Numpad0'].includes(e.code);
}

export function installZoomGuards(): () => void {
  const onWheel = (e: WheelEvent) => {
    if (e.ctrlKey || e.metaKey) e.preventDefault();
  };
  const onKey = (e: KeyboardEvent) => {
    if (isPageZoomKey(e)) e.preventDefault();
  };
  // Not passive, or the browser would ignore preventDefault on a wheel event.
  window.addEventListener('wheel', onWheel, { passive: false, capture: true });
  window.addEventListener('keydown', onKey, { capture: true });
  return () => {
    window.removeEventListener('wheel', onWheel, { capture: true });
    window.removeEventListener('keydown', onKey, { capture: true });
  };
}
