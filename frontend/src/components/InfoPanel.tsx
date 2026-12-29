import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import { useState } from 'react';

import type { AssetDetail, AssetTag, Face, Person, Tag, VideoPerson } from '../api/types';
import { decideFaces } from '../data/people';
import { rejectNearbyPlace, setVideoPeople, type VideoPeopleAction } from '../data/videoPeople';
import { t, type StringKey } from '../i18n/strings';
import { baseName, formatBytes, formatTaken } from '../lib/format';
import { formatDuration, formatMoment } from '../lib/video';
import { sourceName, useNames } from '../state/names';
import { toastError } from '../state/toast';
import { FaceThumb, PersonPicker } from './FaceParts';
import { TagPicker } from './TagPicker';

/** Tags made by rules or metadata, and events, look different from tags people added. */
export function tagClass(tag: Pick<AssetTag, 'kind' | 'source' | 'status'>): string {
  const parts = ['tag', `kind-${tag.kind}`, `src-${tag.source}`];
  if (tag.status === 'auto') parts.push('unconfirmed');
  return parts.join(' ');
}

export function TagChip({ tag, onReject, onConfirm }: { tag: AssetTag; onReject: () => void; onConfirm: () => void }) {
  const source = t(`tagSource_${tag.source}` as StringKey);
  const kind = t(`tagKind_${tag.kind}` as StringKey);
  return (
    <li className={tagClass(tag)} title={`${kind}, ${source}${tag.status === 'auto' ? `, ${t('tagUnconfirmed')}` : ''}`}>
      <span className="tag-kind" aria-hidden="true">
        {kind}
      </span>
      <span dir="auto" className="tag-name">
        {tag.name}
      </span>
      <span className="sr-only">{`${kind}, ${source}`}</span>
      {tag.status === 'auto' && (
        <button type="button" className="chip-btn" aria-label={t('confirmTag', { name: tag.name })} onClick={onConfirm}>
          ✓
        </button>
      )}
      <button type="button" className="chip-btn" aria-label={t('rejectTag', { name: tag.name })} title={t('rejectTagHelp')} onClick={onReject}>
        ×
      </button>
    </li>
  );
}

/** The faces of a video, grouped by person: confirmed faces by person, the others by the worker's track number. */
export function groupVideoFaces(faces: Face[]): { key: string; faces: Face[] }[] {
  const groups = new Map<string, Face[]>();
  for (const f of faces) {
    const key = f.person_status === 'confirmed' && f.person_id !== null ? `p${f.person_id}` : `t${f.video_track ?? `f${f.id}`}`;
    const list = groups.get(key);
    if (list) list.push(f);
    else groups.set(key, [f]);
  }
  return [...groups.entries()].map(([key, list]) => ({ key, faces: [...list].sort((x, y) => (x.video_ms ?? 0) - (y.video_ms ?? 0) || x.id - y.id) }));
}

function FacesSection({ faces, onChanged, onPlayFrom }: { faces: Face[]; onChanged: () => void; onPlayFrom?: (ms: number) => void }) {
  const [assigning, setAssigning] = useState<Face | null>(null);
  const fromVideo = faces.some((f) => f.video_ms !== null && f.video_ms !== undefined);

  async function run(face: Face, action: 'confirm' | 'reject' | 'clear' | 'ignore', personId?: number) {
    try {
      const out = await decideFaces([face], action, personId);
      if (out.applied === 0) toastError(t('faceOutdated'));
    } catch (e) {
      toastError(errorMessage(e));
    }
    onChanged();
  }

  function row(f: Face, i: number) {
    const name = f.person_name ?? null;
    const suggested = f.person_status === 'suggested' && f.person_id !== null && name;
    const label = t('faceCrop', { n: i + 1 });
    const moment = f.video_ms !== null && f.video_ms !== undefined ? formatMoment(f.video_ms) : null;
    return (
      <li key={f.id} className="face-row" data-testid="info-face" data-face-id={f.id} data-video-ms={f.video_ms ?? undefined}>
        <FaceThumb faceId={f.id} revision={f.revision} label={label} />
        <span className="face-main">
          <span dir="auto" className="face-name">
            {f.person_status === 'confirmed' && name ? name : f.person_status === 'ignored' ? t('faceIsUnknown') : suggested ? t('faceSuggestedAs', { name }) : t('faceUnnamed')}
          </span>
          {moment !== null && (
            <button type="button" className="link face-moment" data-testid="face-play-from" title={t('facePlayFromHint')} aria-label={t('facePlayFrom', { time: moment })} onClick={() => onPlayFrom?.(f.video_ms!)} disabled={!onPlayFrom}>
              ▶ {moment}
            </button>
          )}
          <span className="face-actions">
            {suggested && (
              <>
                <button type="button" className="chip-btn" aria-label={t('faceConfirm', { name })} title={t('faceConfirm', { name })} onClick={() => void run(f, 'confirm', f.person_id!)}>
                  ✓
                </button>
                <button type="button" className="chip-btn" aria-label={t('faceReject', { name })} title={t('faceReject', { name })} onClick={() => void run(f, 'reject', f.person_id!)}>
                  ×
                </button>
              </>
            )}
            {f.person_status === 'confirmed' ? (
              <button type="button" className="link" onClick={() => void run(f, 'clear')}>
                {t('faceClear')}
              </button>
            ) : null}
            {f.person_status === 'ignored' && (
              <button type="button" className="link" data-testid="face-bring-back" aria-label={`${t('faceBringBack')} (${label})`} onClick={() => void run(f, 'clear')}>
                {t('faceBringBack')}
              </button>
            )}
            {(f.person_status === 'none' || f.person_status === 'suggested') && (
              <button type="button" className="link" data-testid="face-unknown" title={t('faceUnknownHint')} aria-label={`${t('faceUnknown')} (${label})`} onClick={() => void run(f, 'ignore')}>
                {t('faceUnknown')}
              </button>
            )}
            <button type="button" className="link" aria-label={`${t('faceAssign')} (${label})`} onClick={() => setAssigning(f)}>
              {t('faceAssign')}
            </button>
          </span>
        </span>
      </li>
    );
  }

  let n = 0;
  return (
    <section data-testid="info-faces">
      <h3>{fromVideo ? t('infoFacesVideoTitle') : t('infoFacesTitle')}</h3>
      {fromVideo ? (
        <div data-testid="info-face-groups">
          {groupVideoFaces(faces).map((g) => (
            <ul key={g.key} className="plain face-list face-group" data-testid="info-face-group" data-group={g.key}>
              {g.faces.map((f) => row(f, n++))}
            </ul>
          ))}
        </div>
      ) : (
        <ul className="plain face-list">{faces.map((f, i) => row(f, i))}</ul>
      )}
      {assigning && <PersonPicker title={t('pickPerson')} onPick={(p: Person) => run(assigning, 'confirm', p.id)} onClose={() => setAssigning(null)} />}
    </section>
  );
}

/** The people of a video: guesses from nearby photos with Yes / No per name, confirmed people, and adding one by hand. */
export function VideoPeopleSection({ assetId, people, onChanged }: { assetId: number; people: VideoPerson[]; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
  const probable = people.filter((p) => p.status === 'probable');
  const confirmed = people.filter((p) => p.status === 'confirmed');

  async function run(personId: number, action: VideoPeopleAction) {
    try {
      await setVideoPeople([assetId], [personId], action);
    } catch (e) {
      toastError(errorMessage(e));
    }
    onChanged();
  }

  return (
    <section data-testid="info-video-people">
      <h3>{t('infoPeople')}</h3>
      {probable.length > 0 && (
        <div data-testid="info-probably">
          <p className="meta">{t('infoProbably')}</p>
          <ul className="chips probable-list">
            {probable.map((p) => (
              <li key={p.person_id} className="tag unconfirmed" data-testid="info-probable-person" data-person-id={p.person_id}>
                <span dir="auto" className="tag-name">
                  {p.person_name}
                </span>
                <button type="button" className="chip-btn" data-testid="probable-yes" aria-label={t('videoPersonConfirm', { name: p.person_name })} title={t('videoPersonConfirm', { name: p.person_name })} onClick={() => void run(p.person_id, 'confirm')}>
                  ✓
                </button>
                <button type="button" className="chip-btn" data-testid="probable-no" aria-label={t('videoPersonRemove', { name: p.person_name })} title={t('videoPersonRemove', { name: p.person_name })} onClick={() => void run(p.person_id, 'remove')}>
                  ×
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {confirmed.length > 0 && (
        <ul className="chips tags">
          {confirmed.map((p) => (
            <li key={p.person_id} className="tag" data-testid="info-confirmed-person" data-person-id={p.person_id}>
              <span dir="auto" className="tag-name">
                {p.person_name}
              </span>
              <button type="button" className="chip-btn" data-testid="confirmed-remove" aria-label={t('videoPersonRemoveConfirmed', { name: p.person_name })} title={t('videoPersonRemoveConfirmed', { name: p.person_name })} onClick={() => void run(p.person_id, 'remove')}>
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <button type="button" className="link" data-testid="video-person-add" onClick={() => setAdding(true)}>
        {t('videoPersonAdd')}
      </button>
      {adding && <PersonPicker title={t('videoPersonPick')} allowCreate={false} onPick={(p: Person) => run(p.id, 'confirm')} onClose={() => setAdding(false)} />}
    </section>
  );
}

interface Props {
  asset: AssetDetail;
  onChanged: () => void;
  tagInput: React.Ref<HTMLInputElement>;
  /** Play the video from this moment (a video's face was clicked). */
  onPlayFrom?: (ms: number) => void;
}

export function InfoPanel({ asset, onChanged, tagInput, onPlayFrom }: Props) {
  async function change(add: number[], remove: number[]) {
    try {
      await call(api.POST('/assets/bulk-tags', { body: { selection: { asset_ids: [asset.id] }, add_tag_ids: add, remove_tag_ids: remove } }));
      onChanged();
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  async function rejectPlace() {
    try {
      await rejectNearbyPlace(asset.id);
    } catch (e) {
      toastError(errorMessage(e));
    }
    onChanged();
  }

  const folders = useNames((s) => s.folders);
  const sourceCount = useNames((s) => s.sourceCount);
  const loc = asset.location;
  const human = asset.descriptions[0];
  return (
    <aside className="info" aria-label={t('info')}>
      <section>
        <h3>{t('infoFile')}</h3>
        <ul className="plain files">
          {asset.files.map((f) => (
            <li key={f.id} dir="auto" title={f.relative_path}>
              <span className="fname">{baseName(f.relative_path)}</span>
              <span className="fpath" dir="auto">
                {sourceCount > 1 && sourceName(folders, f.source_id) ? `${sourceName(folders, f.source_id)} › ` : ''}
                {f.relative_path.slice(0, Math.max(0, f.relative_path.length - f.file_name.length))}
              </span>
              {f.status === 'missing' && <span className="warn"> ({t('copyMissing')})</span>}
            </li>
          ))}
        </ul>
        <p className="meta">
          {asset.width && asset.height ? `${asset.width} × ${asset.height}, ` : ''}
          {formatBytes(asset.byte_size)}, {asset.mime_type}
        </p>
        {asset.read_error && <p className="warn">{asset.read_error === 'corrupt_video' ? t('videoPictureFailed') : t('unreadable')}</p>}
        {asset.video && (
          <p className="meta" data-testid="info-video" dir="auto">
            {[
              formatDuration(asset.video.duration_ms) ? `${t('infoDuration')} ${formatDuration(asset.video.duration_ms)}` : null,
              asset.video.video_codec ? `${t('infoVideoCodec')} ${asset.video.video_codec}` : null,
              `${t('infoAudioCodec')} ${asset.video.audio_codec ?? t('infoNoSound')}`,
              asset.video.rotation ? t('infoTurned', { degrees: asset.video.rotation }) : null,
            ].filter(Boolean).join(', ')}
          </p>
        )}
      </section>

      <section>
        <h3>{t('infoDate')}</h3>
        <p>
          {formatTaken(asset.taken_at, asset.taken_precision)}
          {asset.taken_precision && asset.taken_precision !== 'minute' && asset.taken_precision !== 'second' && (
            <span className="meta"> ({t(`precision_${asset.taken_precision}` as StringKey)})</span>
          )}
        </p>
        {asset.taken_source && <p className="meta">{t(`taken_${asset.taken_source}` as StringKey)}</p>}
      </section>

      <section>
        <h3>{t('infoLocation')}</h3>
        {loc ? (
          <>
            <p dir="auto">{loc.place ? `${loc.place.name_he ? `${loc.place.name} · ${loc.place.name_he}` : loc.place.name}` : `${loc.lat.toFixed(4)}, ${loc.lon.toFixed(4)}`}</p>
            {loc.place?.context && (
              <p className="meta" dir="auto">
                {loc.place.context}
              </p>
            )}
            <p className="meta">
              {t(`loc_${loc.source}` as StringKey)}
              {loc.is_approximate ? `, ${t('infoApproximate')}` : ''}
            </p>
            {loc.source === 'same_folder_photos' && (
              <button type="button" className="link" data-testid="reject-nearby-place" title={t('locNotThisPlaceHelp')} onClick={() => void rejectPlace()}>
                {t('locNotThisPlace')}
              </button>
            )}
          </>
        ) : (
          <p className="meta">{t('infoLocationUnknown')}</p>
        )}
      </section>

      {(asset.camera.make || asset.camera.model) && (
        <section>
          <h3>{t('infoCamera')}</h3>
          <p dir="auto">{[asset.camera.make, asset.camera.model].filter(Boolean).join(' ')}</p>
          <p className="meta">
            {[
              asset.camera.lens,
              asset.camera.focal_length_mm ? `${asset.camera.focal_length_mm} mm` : null,
              asset.camera.f_number ? `f/${asset.camera.f_number}` : null,
              asset.camera.exposure_seconds ? (asset.camera.exposure_seconds < 1 ? `1/${Math.round(1 / asset.camera.exposure_seconds)} s` : `${asset.camera.exposure_seconds} s`) : null,
              asset.camera.iso ? `ISO ${asset.camera.iso}` : null,
            ]
              .filter(Boolean)
              .join(' · ')}
          </p>
        </section>
      )}

      <section>
        <h3>{t('infoTags')}</h3>
        <ul className="chips tags">
          {asset.tags.map((tag) => (
            <TagChip key={tag.tag_id} tag={tag} onReject={() => void change([], [tag.tag_id])} onConfirm={() => void change([tag.tag_id], [])} />
          ))}
        </ul>
        <TagPicker
          label={t('addTag')}
          placeholder={t('addTagPlaceholder')}
          allowCreate
          inputRef={tagInput}
          skipIds={asset.tags.map((x) => x.tag_id)}
          onPick={(tag: Tag) => void change([tag.id], [])}
        />
      </section>

      {human && (
        <section>
          <h3>{t('infoDescription')}</h3>
          <p dir="auto">{human.body}</p>
          <p className="meta">{human.source === 'ai' ? t('tagSource_ai') : t('tagSource_human')}</p>
        </section>
      )}

      {asset.files.length > 1 && (
        <section>
          <h3>{t('infoCopies')}</h3>
          <p className="meta">{t('duplicateFiles', { count: asset.files.length })}</p>
        </section>
      )}

      {asset.asset_type === 'video' && <VideoPeopleSection assetId={asset.id} people={asset.video_people ?? []} onChanged={onChanged} />}

      {asset.faces.length > 0 && <FacesSection faces={asset.faces} onChanged={onChanged} onPlayFrom={asset.asset_type === 'video' ? onPlayFrom : undefined} />}
    </aside>
  );
}
