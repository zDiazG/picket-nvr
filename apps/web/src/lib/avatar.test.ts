import { describe, expect, it } from 'vitest';
import { STYLES, avatarValue, defaultDesign, designSvg, designUrl, parseAvatar, pickerOptions, randomSeed, validSeed } from './avatar.ts';

// The hub accepts exactly these values (contracts/openapi: UserSettings.avatar).
const HUB_PATTERN = /^(image|generated:(mosaic|shapes|rings|orb):[a-z0-9]{1,12})$/;

describe('generated designs', () => {
  it('draws the same markup for the same style and seed', () => {
    for (const style of STYLES) {
      expect(designSvg(style, 'k7q2')).toBe(designSvg(style, 'k7q2'));
    }
  });

  it('draws a different design for a different seed', () => {
    for (const style of STYLES) {
      expect(designSvg(style, 'k7q2')).not.toBe(designSvg(style, 'zz91a'));
    }
  });

  it('draws the mosaic on whole cells, so it stays crisp at any size', () => {
    const svg = designSvg('mosaic', 'k7q2');
    const coords = [...svg.matchAll(/ (x|y|width|height)="([^"]+)"/g)].map((m) => Number(m[2]));
    expect(coords.length).toBeGreaterThan(0);
    for (const v of coords) expect(Number.isInteger(v)).toBe(true);
  });

  it('is a self-contained SVG image URL', () => {
    const url = designUrl('orb', 'k7q2');
    expect(url.startsWith('data:image/svg+xml;charset=utf-8,')).toBe(true);
    expect(decodeURIComponent(url.slice('data:image/svg+xml;charset=utf-8,'.length))).toBe(designSvg('orb', 'k7q2'));
  });
});

describe('default design', () => {
  it('is the same for the same user on every device', () => {
    expect(defaultDesign('user-7f3a')).toEqual(defaultDesign('user-7f3a'));
  });

  it('is different for different users', () => {
    const a = defaultDesign('user-7f3a');
    const b = defaultDesign('user-b20c');
    expect(a.seed).not.toBe(b.seed);
    expect(designSvg(a.style, a.seed)).not.toBe(designSvg(b.style, b.seed));
  });

  it('gives a seed the hub accepts', () => {
    for (const id of ['a', 'user-7f3a', 'a-much-longer-identifier-for-a-user']) {
      expect(validSeed(defaultDesign(id).seed)).toBe(true);
    }
  });
});

describe('stored value', () => {
  it('reads each value the hub can store', () => {
    expect(parseAvatar(null)).toEqual({ kind: 'default' });
    expect(parseAvatar('image')).toEqual({ kind: 'image' });
    expect(parseAvatar('generated:orb:k7q2')).toEqual({ kind: 'generated', style: 'orb', seed: 'k7q2' });
  });

  it('reads anything else as the default', () => {
    for (const bad of ['', 'generated:cube:k7q2', 'generated:orb:', 'generated:orb:K7Q2', 'initials', 'generated:orb:abcdefghijklm']) {
      expect(parseAvatar(bad)).toEqual({ kind: 'default' });
    }
  });

  it('writes values the hub accepts', () => {
    for (const style of STYLES) {
      expect(avatarValue(style, 'k7q2')).toMatch(HUB_PATTERN);
    }
    expect('image').toMatch(HUB_PATTERN);
  });

  it('round-trips a chosen design', () => {
    expect(parseAvatar(avatarValue('rings', 'p0x9'))).toEqual({ kind: 'generated', style: 'rings', seed: 'p0x9' });
  });
});

describe('picker', () => {
  it('offers twelve designs, the four styles in turn', () => {
    const seeds = Array.from({ length: 12 }, (_, i) => `s${i}`);
    const options = pickerOptions(seeds);
    expect(options).toHaveLength(12);
    expect(options.map((o) => o.style)).toEqual(['mosaic', 'shapes', 'rings', 'orb', 'mosaic', 'shapes', 'rings', 'orb', 'mosaic', 'shapes', 'rings', 'orb']);
  });

  it('shuffles to seeds the hub accepts', () => {
    for (let i = 0; i < 20; i++) expect(validSeed(randomSeed())).toBe(true);
  });
});
