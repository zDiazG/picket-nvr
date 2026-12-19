/**
 * Account avatars. A user has the default design (drawn from their id), a chosen generated design
 * (a style and a seed, stored as `generated:<style>:<seed>`), or an uploaded picture (`image`).
 * A generated design is drawn here from its style and seed: it needs no storage and no network.
 */

export const STYLES = ['mosaic', 'shapes', 'rings', 'orb'] as const;
export type Style = (typeof STYLES)[number];

/** The value the hub stores in user settings: null is the default design, `image` the uploaded picture. */
export type AvatarChoice =
  | { kind: 'default' }
  | { kind: 'image' }
  | { kind: 'generated'; style: Style; seed: string };

/** Two-tone colours that read on the light and the graphite surfaces alike. */
const PALETTE = ['#2f6fed', '#1f9d7a', '#e0a526', '#d9485f', '#7a5af8', '#0ea5b7', '#f0683a', '#4b5563'] as const;

/** A 32-bit FNV-1a hash of a string: the same text always gives the same number. */
export function hash32(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

/** A seed is 1 to 12 characters of a to z and 0 to 9, as the hub accepts. */
const SEED = /^[a-z0-9]{1,12}$/;

/** A deterministic stream of numbers in [0, 1) for one seed (xorshift32). */
function stream(seed: string): () => number {
  let state = hash32(seed) || 1;
  return () => {
    state ^= state << 13;
    state >>>= 0;
    state ^= state >>> 17;
    state ^= state << 5;
    state >>>= 0;
    return state / 0x100000000;
  };
}

/** Two different palette colours for a design, from its stream. */
function colours(rng: () => number): [string, string] {
  const a = Math.floor(rng() * PALETTE.length);
  const b = (a + 1 + Math.floor(rng() * (PALETTE.length - 1))) % PALETTE.length;
  return [PALETTE[a] ?? PALETTE[0], PALETTE[b] ?? PALETTE[1]];
}

/** 5 by 5 cells, mirrored left to right: the same grid every time for a seed. Integer coordinates keep it crisp. */
function mosaic(seed: string): string {
  const rng = stream(seed);
  const [fg, bg] = colours(rng);
  const rects: string[] = [];
  for (let y = 0; y < 5; y++) {
    for (let x = 0; x < 3; x++) {
      if (rng() < 0.5) continue;
      rects.push(`<rect x="${x}" y="${y}" width="1" height="1"/>`);
      if (x < 2) rects.push(`<rect x="${4 - x}" y="${y}" width="1" height="1"/>`);
    }
  }
  if (rects.length === 0) rects.push('<rect x="2" y="2" width="1" height="1"/>');
  return svg('0 0 5 5', `<rect width="5" height="5" fill="${bg}"/><g fill="${fg}" shape-rendering="crispEdges">${rects.join('')}</g>`);
}

/** Overlapping geometric shapes on a two-tone field: a circle, a half-disc and a rotated square. */
function shapes(seed: string): string {
  const rng = stream(seed);
  const [fg, bg] = colours(rng);
  const [third] = colours(rng);
  const n = (min: number, max: number) => Math.round(min + rng() * (max - min));
  const body = [
    `<rect width="32" height="32" fill="${bg}"/>`,
    `<circle cx="${n(9, 14)}" cy="${n(9, 14)}" r="${n(8, 11)}" fill="${fg}"/>`,
    `<path d="M${n(14, 18)} ${n(18, 24)} a${n(7, 9)} ${n(7, 9)} 0 0 1 ${n(12, 16)} 0z" fill="${third}" opacity=".92"/>`,
    `<rect x="${n(12, 16)}" y="${n(12, 16)}" width="${n(7, 10)}" height="${n(7, 10)}" fill="${fg}" opacity=".55" transform="rotate(${n(15, 40)} 16 16)"/>`,
  ];
  return svg('0 0 32 32', body.join(''));
}

/** Concentric rings, each drawn as a partial arc. */
function rings(seed: string): string {
  const rng = stream(seed);
  const [fg, bg] = colours(rng);
  const [accent] = colours(rng);
  const body = [`<rect width="32" height="32" fill="${bg}"/>`];
  [13, 9, 5].forEach((r, i) => {
    const circumference = 2 * Math.PI * r;
    const drawn = circumference * (0.45 + rng() * 0.4);
    const gap = circumference - drawn;
    const offset = rng() * circumference;
    body.push(
      `<circle cx="16" cy="16" r="${r}" fill="none" stroke="${i % 2 === 0 ? fg : accent}" stroke-width="3" stroke-linecap="round" stroke-dasharray="${drawn.toFixed(2)} ${gap.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"/>`,
    );
  });
  return svg('0 0 32 32', body.join(''));
}

/** A soft gradient orb with a diagonal band cut across it. */
function orb(seed: string): string {
  const rng = stream(seed);
  const [inner, outer] = colours(rng);
  const cutAt = 11 + Math.round(rng() * 10);
  const cx = 12 + Math.round(rng() * 8);
  const body = [
    `<defs><radialGradient id="o" cx="${cx}" cy="${cutAt}" r="24" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="${inner}"/><stop offset="1" stop-color="${outer}"/></radialGradient></defs>`,
    `<circle cx="16" cy="16" r="15" fill="url(#o)"/>`,
    `<rect x="-4" y="${cutAt}" width="40" height="3.5" fill="${outer}" opacity=".9" transform="rotate(-28 16 16)"/>`,
  ];
  return svg('0 0 32 32', body.join(''));
}

/** The style at a position, cycling through the four styles. */
function styleAt(i: number): Style {
  return STYLES[i % STYLES.length] ?? 'mosaic';
}

const DRAW: Record<Style, (seed: string) => string> = { mosaic, shapes, rings, orb };

function svg(viewBox: string, body: string): string {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}">${body}</svg>`;
}

/** The markup of a generated design. The same style and seed always give the same markup. */
export function designSvg(style: Style, seed: string): string {
  return DRAW[style](seed);
}

/** The design as an image URL, so it is drawn by the browser's image pipeline, not inserted as markup. */
export function designUrl(style: Style, seed: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(designSvg(style, seed))}`;
}

/** The stored value of a chosen design. */
export function avatarValue(style: Style, seed: string): string {
  return `generated:${style}:${seed}`;
}

/** The design that a user without a choice has: from a hash of the user's id, so it is the same on every device. */
export function defaultDesign(userId: string): { style: Style; seed: string } {
  const h = hash32(userId);
  return { style: styleAt(h), seed: hash32(`${userId}:seed`).toString(36) };
}

/** Reads the stored avatar value. Anything the hub would not accept reads as the default. */
export function parseAvatar(value: string | null | undefined): AvatarChoice {
  if (value === 'image') return { kind: 'image' };
  const m = /^generated:(mosaic|shapes|rings|orb):([a-z0-9]{1,12})$/.exec(value ?? '');
  if (m?.[1] && m[2]) return { kind: 'generated', style: m[1] as Style, seed: m[2] };
  return { kind: 'default' };
}

/** A new random seed for the picker's Shuffle: six characters from a to z and 0 to 9. */
export function randomSeed(): string {
  let s = '';
  while (s.length < 6) {
    const c = Math.floor(Math.random() * 36).toString(36);
    s += c;
  }
  return s;
}

/** The picker's grid: twelve designs, the four styles in turn, each with its own seed. */
export function pickerOptions(seeds: readonly string[]): { style: Style; seed: string }[] {
  return seeds.slice(0, 12).map((seed, i) => ({ style: styleAt(i), seed }));
}

/** Whether a seed is one the hub accepts. */
export function validSeed(seed: string): boolean {
  return SEED.test(seed);
}
