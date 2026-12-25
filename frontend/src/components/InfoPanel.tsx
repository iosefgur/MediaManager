import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import { useState } from 'react';

import type { AssetDetail, AssetTag, Face, Person, Tag } from '../api/types';
import { decideFaces } from '../data/people';
import { t, type StringKey } from '../i18n/strings';
import { baseName, formatBytes, formatTaken } from '../lib/format';
import { formatDuration } from '../lib/video';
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

function FacesSection({ faces, onChanged }: { faces: Face[]; onChanged: () => void }) {
  const [assigning, setAssigning] = useState<Face | null>(null);

  async function run(face: Face, action: 'confirm' | 'reject' | 'clear' | 'ignore', personId?: number) {
    try {
      const out = await decideFaces([face], action, personId);
      if (out.applied === 0) toastError(t('faceOutdated'));
    } catch (e) {
      toastError(errorMessage(e));
    }
    onChanged();
  }

  return (
    <section data-testid="info-faces">
      <h3>{t('infoFacesTitle')}</h3>
      <ul className="plain face-list">
        {faces.map((f, i) => {
          const name = f.person_name ?? null;
          const suggested = f.person_status === 'suggested' && f.person_id !== null && name;
          const label = t('faceCrop', { n: i + 1 });
          return (
            <li key={f.id} className="face-row" data-testid="info-face" data-face-id={f.id}>
              <FaceThumb faceId={f.id} revision={f.revision} label={label} />
              <span className="face-main">
                <span dir="auto" className="face-name">
                  {f.person_status === 'confirmed' && name ? name : f.person_status === 'ignored' ? t('faceIsUnknown') : suggested ? t('faceSuggestedAs', { name }) : t('faceUnnamed')}
                </span>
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
        })}
      </ul>
      {assigning && <PersonPicker title={t('pickPerson')} onPick={(p: Person) => run(assigning, 'confirm', p.id)} onClose={() => setAssigning(null)} />}
    </section>
  );
}

interface Props {
  asset: AssetDetail;
  onChanged: () => void;
  tagInput: React.Ref<HTMLInputElement>;
}

export function InfoPanel({ asset, onChanged, tagInput }: Props) {
  async function change(add: number[], remove: number[]) {
    try {
      await call(api.POST('/assets/bulk-tags', { body: { selection: { asset_ids: [asset.id] }, add_tag_ids: add, remove_tag_ids: remove } }));
      onChanged();
    } catch (e) {
      toastError(errorMessage(e));
    }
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

      {asset.faces.length > 0 && <FacesSection faces={asset.faces} onChanged={onChanged} />}
    </aside>
  );
}
