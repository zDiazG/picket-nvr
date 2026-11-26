import type { ClipKind } from '../lib/clips.ts';

type Glyph = 'person' | 'vehicle' | 'animal' | 'package' | 'motion' | 'manual' | 'scheduled' | 'continuous';

const PATHS: Record<Glyph, string> = {
  person: 'M12 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M5 20c.5-4 3.500-6 7-6s6.500 2 7 6',
  vehicle: 'M4 17v-5l2-5h12l2 5v5 M4 17h16 M7 20v-3 M17 20v-3 M8 13h.01 M16 13h.01',
  animal: 'M7.500 11a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z M16.500 11a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z M10.500 8a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z M13.500 8a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z M12 12c-3 0-5 3-5 5 0 1.500 1.500 2 3 1.500 1-.3 1.500-.5 2-.5s1 .2 2 .5c1.500.5 3 0 3-1.500 0-2-2-5-5-5z',
  package: 'M4 8l8-4 8 4v8l-8 4-8-4z M4 8l8 4 8-4 M12 12v8',
  motion: 'M3 9c2-2 4-2 6 0s4 2 6 0 4-2 6 0 M3 15c2-2 4-2 6 0s4 2 6 0 4-2 6 0',
  manual: 'M6 3h12v18l-6-4-6 4z',
  continuous: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  scheduled: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M12 7v5l3 2',
};

const BY_LABEL: [RegExp, Glyph][] = [
  [/^(person|people|face|pedestrian)/, 'person'],
  [/^(car|truck|bus|van|motorcycle|bicycle|bike|vehicle|boat)/, 'vehicle'],
  [/^(dog|cat|bird|horse|bear|animal|cow|sheep|deer|fox)/, 'animal'],
  [/^(package|parcel|box)/, 'package'],
];

/** The glyph of a detection category. Unknown labels and plain motion share the motion glyph. */
export function glyphFor(kind: ClipKind, label: string): Glyph {
  if (kind === 'manual') return 'manual';
  if (kind === 'scheduled') return 'scheduled';
  if (kind === 'continuous') return 'continuous';
  return BY_LABEL.find(([re]) => re.test(label.toLowerCase()))?.[1] ?? 'motion';
}

/** Decorative: the text next to it or the control's name says what it is. */
export function ClipIcon({ kind, label, size = 16 }: { kind: ClipKind; label: string; size?: number }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      className="shrink-0"
      data-glyph={glyphFor(kind, label)}
    >
      <path d={PATHS[glyphFor(kind, label)]} />
    </svg>
  );
}
