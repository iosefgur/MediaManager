import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { t } from '../i18n/strings';
import { clampPan, clampScale, fitScale, logicalSize, toggleActual, zoomAbout, type FitMode, type Size, type View } from '../lib/fit';

export interface ZoomApi {
  zoomBy: (factor: number) => void;
  /** Go back to the fit mode. */
  fit: () => void;
  /** Enter: 100% in the middle, or back to fit. */
  toggleActual: () => void;
}

export interface ViewInfo {
  scale: number;
  /** Longest side of the photo on screen, in device pixels. */
  shownPx: number;
}

interface Props {
  src: string;
  mode: FitMode;
  upscale: boolean;
  /** Turn the picture for viewing only (clockwise degrees). Nothing is saved. */
  rotation?: 0 | 90 | 180 | 270;
  /** Size the server knows for the photo; keeps the zoom steady when a bigger picture replaces the preview. */
  declared?: Size | null;
  onView: (info: ViewInfo) => void;
  apiRef: React.MutableRefObject<ZoomApi | null>;
}

const FITTED: View = { scale: 1, x: 0, y: 0, fitted: true };

/** An image fitted to its box, with zoom (Ctrl+wheel, keys, double-click) and pan (drag). */
export function ZoomImage({ src, mode, upscale, rotation = 0, declared, onView, apiRef }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [boxSize, setBoxSize] = useState<Size>({ w: 0, h: 0 });
  const [logical, setLogical] = useState<Size | null>(null);
  const [view, setView] = useState<View>(FITTED);
  const drag = useRef<{ x: number; y: number; px: number; py: number; moved: boolean } | null>(null);
  const [dragging, setDragging] = useState(false);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const read = () => setBoxSize({ w: el.clientWidth, h: el.clientHeight });
    read();
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const natural: Size = logical ?? { w: 0, h: 0 };
  // Sideways, the picture's width and height swap places as far as fitting is concerned.
  const img: Size = rotation === 90 || rotation === 270 ? { w: natural.h, h: natural.w } : natural;

  // Turning the picture starts again from the fit mode.
  useEffect(() => setView(FITTED), [rotation]);
  const ready = logical !== null && boxSize.w > 0 && boxSize.h > 0;
  const fit = fitScale(mode, img, boxSize, upscale);
  const scale = view.fitted ? fit : clampScale(view.scale, img, boxSize);
  const pos = view.fitted ? { x: 0, y: 0 } : clampPan(view, scale, img, boxSize);
  const canPan = ready && (img.w * scale > boxSize.w + 0.5 || img.h * scale > boxSize.h + 0.5);

  const shownPx = Math.max(img.w, img.h) * scale * (typeof window === 'undefined' ? 1 : window.devicePixelRatio || 1);
  useEffect(() => {
    if (ready) onView({ scale, shownPx });
  }, [ready, scale, shownPx, onView]);

  // Always read the latest values from the API object.
  const latest = useRef({ view, scale, fit, img, boxSize, pos });
  latest.current = { view, scale, fit, img, boxSize, pos };

  useEffect(() => {
    apiRef.current = {
      zoomBy: (factor) => {
        const l = latest.current;
        setView(zoomAbout({ scale: l.scale, ...l.pos }, l.scale * factor, { x: 0, y: 0 }, l.img, l.boxSize));
      },
      fit: () => setView(FITTED),
      toggleActual: () => {
        const l = latest.current;
        setView(toggleActual({ ...l.view, scale: l.scale, ...l.pos }, l.fit, { x: 0, y: 0 }, l.img, l.boxSize));
      },
    };
  });

  function focusOf(e: { clientX: number; clientY: number }) {
    const b = box.current!.getBoundingClientRect();
    return { x: e.clientX - (b.left + b.width / 2), y: e.clientY - (b.top + b.height / 2) };
  }

  function onWheel(e: React.WheelEvent) {
    // Plain wheel is left alone; Ctrl+wheel (also a trackpad pinch) zooms around the pointer.
    if (!e.ctrlKey || !ready) return;
    const factor = Math.exp(-e.deltaY * 0.0015);
    setView(zoomAbout({ scale, ...pos }, scale * factor, focusOf(e), img, boxSize));
  }

  function onDoubleClick(e: React.MouseEvent) {
    if (!ready) return;
    setView(toggleActual({ ...view, scale, ...pos }, fit, focusOf(e), img, boxSize));
  }

  function onPointerDown(e: React.PointerEvent) {
    if (!canPan || e.button !== 0) return;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, px: pos.x, py: pos.y, moved: false };
    setDragging(true);
  }
  function onPointerMove(e: React.PointerEvent) {
    const d = drag.current;
    if (!d) return;
    d.moved = true;
    const next = clampPan({ x: d.px + e.clientX - d.x, y: d.py + e.clientY - d.y }, scale, img, boxSize);
    setView({ scale, ...next, fitted: false });
  }
  function onPointerUp() {
    drag.current = null;
    setDragging(false);
  }

  return (
    // The viewer handles keys for the whole overlay; this surface only reacts to the pointer.
    <div
      ref={box}
      className={`zoom-box${dragging ? ' dragging' : ''}${canPan ? ' zoomed' : ''}`}
      data-testid="viewer-stage"
      onWheel={onWheel}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onDoubleClick={onDoubleClick}
    >
      <img
        src={src}
        alt={t('viewerLabel')}
        data-testid="viewer-image"
        draggable={false}
        onLoad={(e) => {
          const el = e.currentTarget;
          // The first picture decides the size; the full-size one then replaces the preview without a jump.
          setLogical((old) => old ?? logicalSize({ w: el.naturalWidth, h: el.naturalHeight }, declared));
        }}
        style={{
          width: ready ? natural.w * scale : undefined,
          height: ready ? natural.h * scale : undefined,
          transform: `translate(-50%, -50%) translate(${pos.x}px, ${pos.y}px) rotate(${rotation}deg)`,
          visibility: ready ? 'visible' : 'hidden',
        }}
      />
    </div>
  );
}
