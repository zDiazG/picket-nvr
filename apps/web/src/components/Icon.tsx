import type { CSSProperties } from 'react';

/** One icon set for the interface: outline glyphs on a 24-unit grid, drawn with currentColor. */
const PATHS = {
  live: 'M3 5h18v14H3z M10 9l5 3-5 3z',
  media: 'M4 5h16v14H4z M9 9.500l6 3-6 3z M4 9h16',
  events: 'M4 6h16 M4 12h16 M4 18h10',
  exports: 'M12 3v12 M7 10l5 5 5-5 M4 20h16',
  cameras: 'M4 8h3l2-3h6l2 3h3v11H4z M12 10a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z',
  users: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M2.5 20c.5-3.5 3-5.5 6.5-5.5s6 2 6.5 5.5 M17 5a3 3 0 0 1 0 6 M18 14.5c2 .5 3.200 2.300 3.500 5.500',
  settings: 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z M12 3v3 M12 18v3 M3 12h3 M18 12h3 M5.600 5.600l2.100 2.100 M16.300 16.300l2.100 2.100 M5.600 18.400l2.100-2.100 M16.300 7.700l2.100-2.100',
  menu: 'M3 5h18v14H3z M9 5v14',
  theme: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  moon: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  sun: ['M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z', 'M12 2v2', 'M12 20v2', 'M4.9 4.9l1.4 1.4', 'M17.7 17.7l1.4 1.4', 'M2 12h2', 'M20 12h2', 'M4.9 19.1l1.4-1.4', 'M17.7 6.3l1.4-1.4'],
  user: ['M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z', 'M4 21c.8-4 4-6 8-6s7.2 2 8 6'],
  'log-out': ['M15 4h4v16h-4', 'M10 8l-4 4 4 4', 'M6 12h9'],
  palette: ['M12 3a9 9 0 1 0 0 18 1.8 1.8 0 0 0 1.5-2.8 1.5 1.5 0 0 1 1.2-2.4H17a4 4 0 0 0 4-4 9 9 0 0 0-9-8.8z', 'M7.5 11h.01', 'M10 7.5h.01', 'M14.5 7.5h.01'],
  shuffle: ['M4 7h3c2 0 3 1 4.5 3.5L14 13c1.5 2.5 2.5 3 4.5 3h2', 'M4 17h3c2 0 3-1 4.5-3.5', 'M16 4l4 3-4 3', 'M16 14l4 3-4 3'],
  upload: ['M12 15V4', 'M7 9l5-5 5 5', 'M4 15v4h16v-4'],
  system: 'M3 12h4l3-8 4 16 3-8h4',
  bell: 'M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.500a2 2 0 0 0 4 0',
  'bell-off': 'M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.500a2 2 0 0 0 4 0 M4 4l16 16',
  play: 'M7 4v16l13-8z',
  pause: 'M7 4h3.500v16H7z M13.500 4H17v16h-3.500z',
  'step-back': ['M19 5v14L9 12z', 'M6 5v14'],
  'step-forward': ['M5 5v14l10-7z', 'M18 5v14'],
  'chevron-up': 'M6 15l6-6 6 6',
  'chevron-down': 'M6 9l6 6 6-6',
  'chevron-left': 'M15 6l-6 6 6 6',
  'chevron-right': 'M9 6l6 6-6 6',
  'arrow-up': 'M6 15l6-6 6 6',
  'arrow-down': 'M6 9l6 6 6-6',
  'arrow-left': 'M15 6l-6 6 6 6',
  'arrow-right': 'M9 6l6 6-6 6',
  'zoom-in': ['M12 5v14', 'M5 12h14'],
  'zoom-out': 'M5 12h14',
  minus: 'M6 12h12',
  pin: 'M9 4h6l-1 6 3 3H7l3-3z M12 16v5',
  help: 'M9.500 9a2.500 2.500 0 1 1 3.500 2.300c-.700.300-1 .900-1 1.700 M12 17.500v.5',
  speaker: 'M4 9h4l5-4v14l-5-4H4z',
  'speaker-off': ['M4 9h4l5-4v14l-5-4H4z', 'M16.500 9.500l5 5 M21.500 9.500l-5 5'],
  'speaker-on': ['M4 9h4l5-4v14l-5-4H4z', 'M16 9a4 4 0 0 1 0 6 M18.500 6.500a8 8 0 0 1 0 11'],
  dot: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  'thumb-placeholder': ['M3 6h18v12H3z', 'M3 10h18 M7 6l2 4 M12 6l2 4 M17 6l2 4'],
  'clip-person': ['M12 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z', 'M5 20c.5-4 3.500-6 7-6s6.500 2 7 6'],
  'clip-vehicle': ['M4 17v-5l2-5h12l2 5v5', 'M4 17h16', 'M7 20v-3', 'M17 20v-3', 'M8 13h.01', 'M16 13h.01'],
  'clip-animal': [
    'M7.500 11a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z',
    'M16.500 11a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z',
    'M10.500 8a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z',
    'M13.500 8a1.500 1.500 0 1 0 0-3 1.500 1.500 0 0 0 0 3z',
    'M12 12c-3 0-5 3-5 5 0 1.500 1.500 2 3 1.500 1-.3 1.500-.5 2-.5s1 .2 2 .5c1.500.5 3 0 3-1.500 0-2-2-5-5-5z',
  ],
  'clip-package': ['M4 8l8-4 8 4v8l-8 4-8-4z', 'M4 8l8 4 8-4', 'M12 12v8'],
  'clip-motion': ['M3 9c2-2 4-2 6 0s4 2 6 0 4-2 6 0', 'M3 15c2-2 4-2 6 0s4 2 6 0 4-2 6 0'],
  'clip-manual': 'M6 3h12v18l-6-4-6 4z',
  'clip-continuous': ['M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16z', 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z'],
  'clip-scheduled': ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z', 'M12 7v5l3 2'],
} as const;

export type IconName = keyof typeof PATHS;
export type IconSize = 16 | 20 | 24;

/**
 * An icon of the set. `size` is 16, 20 or 24 px. `fill` paints the glyph (the record dot, the
 * clip marks); other glyphs are outlines. Decorative by default: give a button an aria-label
 * and a title, and the text beside it carries the meaning.
 */
export function Icon({ name, size = 20, fill = false, className = '', glyph, style }: { name: IconName; size?: IconSize; fill?: boolean; className?: string; glyph?: string; style?: CSSProperties }) {
  const d = PATHS[name];
  const paths = typeof d === 'string' ? [d] : d;
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      aria-hidden="true"
      fill={fill ? 'currentColor' : 'none'}
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`shrink-0 ${className}`}
      data-glyph={glyph}
      style={style}
    >
      {paths.map((p) => (
        <path key={p} d={p} />
      ))}
    </svg>
  );
}
