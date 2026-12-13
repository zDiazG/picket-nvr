/**
 * Archive playlists cover one audio run each: complete audio, or video only. A playlist that ends
 * with the run's last segment names where the next run starts, so the player can carry on there.
 *
 * The hub writes that instant as `#EXT-X-PICKET-NEXT:<ISO-8601 UTC>`. The form may still change,
 * so the reader lives in this one function. Anything it does not recognise means "no next run",
 * which keeps the playlist's own end as the end of playback.
 */
const NEXT_TAG = '#EXT-X-PICKET-NEXT:';
/** An ISO-8601 instant that says where it is in UTC: a trailing `Z` or an explicit offset. */
const UTC_INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:?\d{2})$/;

/** Wall clock (ms) of the next audio run named by the playlist text, or null when it names none. */
export function parseNextTag(playlist: string | null | undefined): number | null {
  if (!playlist) return null;
  for (const raw of playlist.split('\n')) {
    const line = raw.trim();
    if (!line.startsWith(NEXT_TAG)) continue;
    const value = line.slice(NEXT_TAG.length).trim();
    if (!UTC_INSTANT.test(value)) return null;
    const ms = Date.parse(value);
    return Number.isFinite(ms) ? ms : null;
  }
  return null;
}

/**
 * Whether a recorded interval's audio covers its picture. Missing means complete (an older node).
 * `false` (short audio) and `null` (no audio track, which the hub plays video-only) both mean not
 * complete, so the timeline hatches them.
 */
export function audioComplete(interval: { audio_complete?: boolean | null }): boolean {
  return interval.audio_complete === undefined || interval.audio_complete === true;
}
