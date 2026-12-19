/**
 * Minimal startup metadata for release announcements.
 * Kept separate from the full announcement history (`announcements.ts`) so
 * returning users who already dismissed the latest release never download the
 * historical changelog on startup.
 *
 * Keep `LATEST_ANNOUNCEMENT_VERSION` in sync with `ANNOUNCEMENTS[0].version`
 * in `./announcements.ts` (enforced by `useAnnouncement.test.ts`).
 */
export const LATEST_ANNOUNCEMENT_VERSION = "2026-12-02";
