import { api, call } from '../api/client';
import { ApiError } from '../api/errors';
import type { AssetSummary } from '../api/types';
import { t } from '../i18n/strings';
import { useBrowse } from './browse';
import { scopeIsPlain, scopeShown, showScope, type RevealRequest, type RevealScope } from './listNav';
import { toast } from './toast';

/** What the reveal needs from the main window. The library provides it. */
export interface RevealHost {
  /** A newer request replaced this one, or the window is gone. */
  cancelled: () => boolean;
  /** Resolves true once `pred` holds (checked after every render), false after `ms` or when cancelled. */
  until: (pred: () => boolean, ms?: number) => Promise<boolean>;
  /** The window has drawn the latest browse state, so the pager serves it. */
  inSync: () => boolean;
  pagerKey: () => string;
  pagerItems: () => AssetSummary[];
  showAt: (key: string, assetId: number) => Promise<AssetSummary[] | null>;
  /** Select the photo in the grid, open it in the viewer when asked or when the viewer is open. False if the photo is not in the grid. Scrolling to it by id goes on in the background until the cell is drawn and in view. */
  select: (assetId: number, open: boolean) => boolean;
  /** Open the photo alone in the viewer. */
  single: (assetId: number) => void;
}

interface Plan {
  matches: () => boolean;
  apply: () => void;
}

const browsing = () => {
  const b = useBrowse.getState();
  return b.mode === 'browse' && !b.search && b.similarTo === null;
};

/** The lists to try, in order: the one on screen if it already is the scope, the scope alone, all photos alone. */
export function revealPlans(scope: RevealScope, isVideo = false): Plan[] {
  const plans: Plan[] = [];
  const everything: RevealScope = { all: true };
  if (browsing() && scopeShown(useBrowse.getState().filter, scope, isVideo)) plans.push({ matches: () => browsing() && scopeShown(useBrowse.getState().filter, scope, isVideo), apply: () => undefined });
  const onScreenIsPlain = plans.length > 0 && scopeIsPlain(useBrowse.getState().filter, scope, isVideo);
  if (!('all' in scope) && !onScreenIsPlain) plans.push({ matches: () => browsing() && scopeIsPlain(useBrowse.getState().filter, scope, isVideo), apply: () => showScope(scope, isVideo) });
  if (!('all' in scope) || plans.length === 0) plans.push({ matches: () => browsing() && scopeIsPlain(useBrowse.getState().filter, everything, isVideo), apply: () => showScope(everything, isVideo) });
  return plans;
}

type Outcome = 'shown' | 'missing' | 'error' | 'cancelled';

async function tryPlan(plan: Plan, req: RevealRequest, host: RevealHost): Promise<Outcome> {
  if (!plan.matches()) plan.apply();
  // The list the plan names is on screen and the pager serves it.
  if (!(await host.until(() => plan.matches() && host.inSync(), 5000))) return host.cancelled() ? 'cancelled' : 'error';
  for (let attempt = 0; attempt < 4; attempt++) {
    if (host.cancelled()) return 'cancelled';
    // The list changed under us (a group was dropped, the user moved on): the next plan decides.
    if (!plan.matches() || !host.inSync()) return 'missing';
    let items: AssetSummary[] | null;
    try {
      items = await host.showAt(host.pagerKey(), req.assetId);
    } catch (e) {
      if (host.cancelled()) return 'cancelled';
      return e instanceof ApiError && (e.code === 'asset_not_in_list' || e.code === 'not_found' || e.status === 404) ? 'missing' : 'error';
    }
    if (items === null) continue; // replaced by a refresh or another query: ask again
    if (!items.some((i) => i.id === req.assetId)) return 'missing';
    // Wait for the grid to hold the page, then select by id.
    if (await host.until(() => host.pagerItems().some((i) => i.id === req.assetId), 3000)) {
      if (host.cancelled()) return 'cancelled';
      if (host.select(req.assetId, req.open)) return 'shown';
      continue; // the window was replaced meanwhile: read the page again
    }
  }
  return 'error';
}

/**
 * Show one photo of a face in the main window and select it, or open it in the viewer. Every photo chosen anywhere
 * ends up shown: its list is read from the photo itself (`start.asset_id`) for the scope's list, else all photos;
 * if no list has it, the photo opens alone. Only a photo the server does not know gets a message.
 */
export async function revealPhoto(req: RevealRequest, host: RevealHost): Promise<void> {
  for (const plan of revealPlans(req.scope, req.isVideo === true)) {
    const out = await tryPlan(plan, req, host);
    if (out === 'shown' || out === 'cancelled') return;
  }
  if (host.cancelled()) return;
  try {
    await call(api.GET('/assets/{id}', { params: { path: { id: req.assetId } } }));
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.code === 'not_found')) {
      toast(t('photoNotShown'));
      return;
    }
    // Any other trouble: the viewer shows its own state for the photo.
  }
  if (!host.cancelled()) host.single(req.assetId);
}
