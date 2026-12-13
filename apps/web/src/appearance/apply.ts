import { TOKEN_NAMES, type Base, type Density, type TokenSet } from './builtins.ts';

const HEX = /^#[0-9a-f]{6}$/i;

/** The CSS custom property for a token: `accent_text` becomes `--tok-accent-text`. */
export const tokenVar = (name: string) => `--tok-${name.replace(/_/g, '-')}`;

/**
 * Writes the tokens, base, scale, density and color scheme on the root element. index.css maps the
 * --tok-* names onto the names the components use, reads data-theme-base for the state colors and
 * data-density for the spacing tokens.
 * public/appearance-boot.js does the same before the bundle loads; keep the two in step.
 */
export function applyAppearance(r: { base: Base; tokens: TokenSet; scale: number; density: Density }, root: HTMLElement = document.documentElement): void {
  root.dataset.themeBase = r.base;
  root.dataset.density = r.density;
  for (const name of TOKEN_NAMES) {
    const value = r.tokens[name];
    if (HEX.test(value)) root.style.setProperty(tokenVar(name), value);
  }
  root.style.setProperty('font-size', `${r.scale}%`);
  root.style.setProperty('color-scheme', r.base === 'light' ? 'light' : 'dark');
}
