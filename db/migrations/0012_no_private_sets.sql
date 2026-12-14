-- No private sets (decided 2026-12-13): every set is shared. Any member may create, rename, delete
-- and change the photos of any set, and undo those changes; owner_id only records who created it.
-- A set that was private simply becomes shared. Saved views keep their visibility.
-- docs/architecture.md "Other decisions", "Shared sets".
--
-- Nothing else reads sets.visibility: no index, view, function or trigger, and the undo journal
-- stores set_items rows only, never sets rows. This replaces the comment on sets in 0005.

ALTER TABLE sets DROP COLUMN visibility;

COMMENT ON COLUMN sets.owner_id IS 'Who created the set. Gives no extra rights: every set is shared.';
