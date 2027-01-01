import type { ClipKind } from '../lib/clips.ts';
import { Icon, type IconSize } from './Icon.tsx';

type Glyph = 'person' | 'vehicle' | 'animal' | 'package' | 'motion' | 'manual' | 'scheduled' | 'continuous';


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
export function ClipIcon({ kind, label, size = 16 }: { kind: ClipKind; label: string; size?: IconSize }) {
  const glyph = glyphFor(kind, label);
  return <Icon name={`clip-${glyph}`} size={size} glyph={glyph} />;
}
