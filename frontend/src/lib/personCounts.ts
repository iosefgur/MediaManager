import type { Person } from '../api/types';
import { t } from '../i18n/strings';

/** "120 photos", and when there are any "8 videos" and "5 probable videos" (guesses from nearby photos). */
export function personCountParts(p: Pick<Person, 'photo_count' | 'video_count' | 'probable_video_count'>): { photos: string; videos: string | null; probable: string | null } {
  const videos = p.video_count ?? 0;
  const probable = p.probable_video_count ?? 0;
  return {
    photos: p.photo_count === 1 ? t('photoCount_one') : t('peopleCount', { count: p.photo_count ?? 0 }),
    videos: videos > 0 ? (videos === 1 ? t('peopleVideo_one') : t('peopleVideos', { count: videos })) : null,
    probable: probable > 0 ? (probable === 1 ? t('peopleProbableVideo_one') : t('peopleProbableVideos', { count: probable })) : null,
  };
}

export function personCountsText(p: Pick<Person, 'photo_count' | 'video_count' | 'probable_video_count'>): string {
  const c = personCountParts(p);
  return [c.photos, c.videos, c.probable].filter(Boolean).join(', ');
}
