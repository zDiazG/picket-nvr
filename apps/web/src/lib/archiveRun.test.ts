import { describe, expect, it } from 'vitest';
import { audioComplete, parseNextTag } from './archiveRun.ts';

const at = (iso: string) => Date.parse(iso);

describe('parseNextTag', () => {
  it('reads the next run start from the playlist text', () => {
    const text = '#EXTM3U\n#EXT-X-ENDLIST\n#EXT-X-PICKET-NEXT:2026-12-13T05:46:33Z\n';
    expect(parseNextTag(text)).toBe(at('2026-12-13T05:46:33Z'));
  });

  it('accepts fractions of a second and an explicit UTC offset', () => {
    expect(parseNextTag('#EXT-X-PICKET-NEXT:2026-12-13T05:46:33.250Z')).toBe(at('2026-12-13T05:46:33.25Z'));
    expect(parseNextTag('#EXT-X-PICKET-NEXT:2026-12-13T02:46:33-03:00')).toBe(at('2026-12-13T05:46:33Z'));
    expect(parseNextTag('#EXT-X-PICKET-NEXT:2026-12-13T02:46:33-0300')).toBe(at('2026-12-13T05:46:33Z'));
  });

  it('returns null when the tag is absent', () => {
    expect(parseNextTag('#EXTM3U\n#EXT-X-ENDLIST\n')).toBeNull();
    expect(parseNextTag('')).toBeNull();
    expect(parseNextTag(null)).toBeNull();
    expect(parseNextTag(undefined)).toBeNull();
  });

  it('returns null for a value without a zone, which would be read as local time', () => {
    expect(parseNextTag('#EXT-X-PICKET-NEXT:2026-12-13T05:46:33')).toBeNull();
  });

  it('returns null for a value that is not an instant', () => {
    expect(parseNextTag('#EXT-X-PICKET-NEXT:tomorrow')).toBeNull();
    expect(parseNextTag('#EXT-X-PICKET-NEXT:2026-13-45T99:00Z')).toBeNull();
    expect(parseNextTag('#EXT-X-PICKET-NEXT:')).toBeNull();
  });

  it('tolerates surrounding spaces and a carriage return', () => {
    expect(parseNextTag('  #EXT-X-PICKET-NEXT:2026-12-13T05:46:33Z \r\n')).toBe(at('2026-12-13T05:46:33Z'));
  });

  it('uses the first tag when there are several', () => {
    const text = '#EXT-X-PICKET-NEXT:2026-12-13T05:46:33Z\n#EXT-X-PICKET-NEXT:2026-12-14T00:00:00Z';
    expect(parseNextTag(text)).toBe(at('2026-12-13T05:46:33Z'));
  });
});

describe('audioComplete', () => {
  it('treats a missing flag as complete audio', () => {
    expect(audioComplete({})).toBe(true);
    expect(audioComplete({ audio_complete: true })).toBe(true);
  });

  it('treats null (no audio track, played video-only) as not complete', () => {
    expect(audioComplete({ audio_complete: null })).toBe(false);
  });

  it('reports a stretch whose audio is incomplete', () => {
    expect(audioComplete({ audio_complete: false })).toBe(false);
  });
});
