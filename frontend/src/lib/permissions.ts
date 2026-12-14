import type { User } from '../api/types';

type Who = Pick<User, 'id' | 'role'> | null | undefined;

/** Only an admin changes folders and media files, including image edits and editor results. */
export function canChangeFiles(user: Who): boolean {
  return user?.role === 'admin';
}

/** Every set is shared: any signed-in member may rename, delete and change any set. */
export function canChangeSet(user: Who): boolean {
  return !!user;
}

/** Merging two people cannot be undone, so only the admin may do it. Everything else about people is for any member. */
export function canMergePeople(user: Who): boolean {
  return user?.role === 'admin';
}
