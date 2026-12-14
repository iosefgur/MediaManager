/** Fit and zoom arithmetic for the viewer. All scales are screen pixels per image pixel (1 = 100%). */

export type FitMode = 'window' | 'width' | 'height' | 'fill' | 'actual';
export const FIT_MODES: readonly FitMode[] = ['window', 'width', 'height', 'fill', 'actual'];

export interface Size {
  w: number;
  h: number;
}
export interface Point {
  x: number;
  y: number;
}
/** `x` and `y` are the offset of the image centre from the centre of the box. */
export interface View extends Point {
  scale: number;
  /** True while the scale follows the fit mode (so it changes with the window and the photo). */
  fitted: boolean;
}

export const MAX_SCALE = 16;
export const ZOOM_STEP = 1.25;

export function isFitMode(value: unknown): value is FitMode {
  return typeof value === 'string' && (FIT_MODES as readonly string[]).includes(value);
}

/**
 * The scale for a fit mode. Without `upscale` a small image is never enlarged beyond 100%.
 * `fill` covers the whole box, so part of the image may be outside it.
 */
export function fitScale(mode: FitMode, img: Size, box: Size, upscale: boolean): number {
  if (img.w <= 0 || img.h <= 0 || box.w <= 0 || box.h <= 0) return 1;
  if (mode === 'actual') return 1;
  const sw = box.w / img.w;
  const sh = box.h / img.h;
  const s = mode === 'window' ? Math.min(sw, sh) : mode === 'width' ? sw : mode === 'height' ? sh : Math.max(sw, sh);
  return upscale ? s : Math.min(s, 1);
}

/** The smallest zoom: a quarter of the whole-picture fit, and never above 25%. */
export function minScale(img: Size, box: Size): number {
  const whole = Math.min(1, fitScale('window', img, box, true));
  return Math.max(0.01, Math.min(whole * 0.25, 0.25));
}

export function clampScale(scale: number, img: Size, box: Size): number {
  const min = minScale(img, box);
  return Math.max(min, Math.min(Math.max(MAX_SCALE, min), scale));
}

/** Keep the image from leaving the box: smaller than the box means centred. */
export function clampPan(pos: Point, scale: number, img: Size, box: Size): Point {
  const axis = (value: number, image: number, space: number) => {
    const shown = image * scale;
    if (shown <= space) return 0;
    const limit = (shown - space) / 2;
    return Math.max(-limit, Math.min(limit, value));
  };
  return { x: axis(pos.x, img.w, box.w), y: axis(pos.y, img.h, box.h) };
}

/** Zoom so that the image point under `focus` (relative to the box centre) stays where it is. */
export function zoomAbout(view: Pick<View, 'scale' | 'x' | 'y'>, next: number, focus: Point, img: Size, box: Size): View {
  const scale = clampScale(next, img, box);
  const ratio = scale / view.scale;
  const pos = clampPan({ x: focus.x - (focus.x - view.x) * ratio, y: focus.y - (focus.y - view.y) * ratio }, scale, img, box);
  return { scale, ...pos, fitted: false };
}

/** Double-click: from a fitted view to 100% at the point, from anything else back to fit. */
export function toggleActual(view: View, fit: number, focus: Point, img: Size, box: Size): View {
  if (view.fitted && Math.abs(fit - 1) > 0.005) return zoomAbout({ scale: fit, x: 0, y: 0 }, 1, focus, img, box);
  return { scale: fit, x: 0, y: 0, fitted: true };
}

/**
 * The size the picture has on screen at 100%. The browser shows a photo upright, so the loaded
 * picture's own size is right except that a small preview must not change the zoom when the
 * full-size picture replaces it: use the size the server knows if it has the same shape (or the
 * turned shape, for an EXIF-rotated photo), else the loaded size.
 */
export function logicalSize(natural: Size, declared: Size | null | undefined): Size {
  if (!declared || declared.w <= 0 || declared.h <= 0 || natural.w <= 0 || natural.h <= 0) return natural;
  const shape = natural.w / natural.h;
  const near = (a: number, b: number) => Math.abs(a / b - 1) < 0.02;
  if (near(shape, declared.w / declared.h)) return declared;
  if (near(shape, declared.h / declared.w)) return { w: declared.h, h: declared.w };
  return natural;
}
