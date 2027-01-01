import { useState } from 'react';
import { HubError, type Violation } from '../api/client.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { BASES, BUILTIN_TOKENS, LAYOUTS, TOKEN_NAMES, type Base, type Density, type PageLayout, type TokenName, type TokenSet } from '../appearance/builtins.ts';
import { Card } from '../components/ResourceView.tsx';
import { describeHubError } from '../lib/errors.ts';
import { useT, type MessageKey } from '../i18n/index.ts';
import { BUILT_IN_THEME, labelFor } from '../i18n/labels.ts';

/** The hub accepts up to this many custom palettes. */
export const MAX_PALETTES = 8;
/** Text sizes the hub accepts (Scale: 85 to 130 in steps of 5). */
const SCALES = [85, 90, 95, 100, 105, 110, 115, 120, 125, 130];
/** A custom accent that reads on all three built-in pages (3:1 or better). */
const DEFAULT_ACCENT = '#0b63d1';
export const DENSITIES: Density[] = ['comfortable', 'compact'];
export const LAYOUT_KEY: Record<PageLayout, MessageKey> = {
  classic: 'settings.layout.classic',
  workspace: 'settings.layout.workspace',
  wall: 'settings.layout.wall',
};
export const DENSITY_KEY: Record<Density, MessageKey> = {
  comfortable: 'settings.density.comfortable',
  compact: 'settings.density.compact',
};

const TOKEN_KEY: Record<TokenName, MessageKey> = {
  bg: 'settings.palette.token.bg',
  surface: 'settings.palette.token.surface',
  raised: 'settings.palette.token.raised',
  border: 'settings.palette.token.border',
  text: 'settings.palette.token.text',
  muted: 'settings.palette.token.muted',
  accent: 'settings.palette.token.accent',
  accent_text: 'settings.palette.token.accentText',
  danger: 'settings.palette.token.danger',
  ok: 'settings.palette.token.ok',
};

export interface PaletteDraft {
  id: string;
  name: string;
  base: Base;
  tokens: TokenSet;
}

const PALETTE_PATH = /^palettes\[(\d+)\]\.tokens\.([a-z_]+)$/;

/** The violation for one token of one palette, from the hub's 422 body. */
function tokenViolation(violations: Violation[], index: number, token: TokenName): string | undefined {
  return violations.find((v) => v.path === `palettes[${index}].tokens.${token}`)?.message;
}

/** Violations that no field shows: they are listed under the form instead. */
function unplaced(violations: Violation[], paletteCount: number): Violation[] {
  return violations.filter((v) => {
    const match = PALETTE_PATH.exec(v.path);
    if (match) return Number(match[1]) >= paletteCount || !TOKEN_NAMES.includes(match[2] as TokenName);
    return v.path !== 'accent.color';
  });
}

/** The message for a failed save. A contrast refusal has wording of its own; the other codes use the shared table. */
function saveError(err: unknown, t: ReturnType<typeof useT>): string {
  if (err instanceof HubError && err.code === 'contrast_too_low') return t('settings.contrast.refused');
  return describeHubError(err);
}

function freshId(palettes: PaletteDraft[]): string {
  for (let n = 1; ; n += 1) {
    const id = `palette-${n}`;
    if (!palettes.some((p) => p.id === id)) return id;
  }
}

/** Instance settings an admin changes outside the theme: text size, density, accent and the lock. */
export function InstanceAppearanceSettings() {
  const t = useT();
  const { appearance, saveInstance } = useAppearance();
  const [violations, setViolations] = useState<Violation[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [accentDraft, setAccentDraft] = useState<string>(appearance?.accent?.color ?? DEFAULT_ACCENT);
  if (!appearance) return null;

  const accent = appearance.accent?.color ?? null;

  async function save(change: Parameters<typeof saveInstance>[0]) {
    setError(null);
    setViolations([]);
    try {
      await saveInstance(change);
    } catch (err) {
      if (err instanceof HubError) setViolations(err.violations);
      setError(saveError(err, t));
    }
  }

  // Palette violations belong to the palette editor; this form lists whatever no accent field shows.
  const loose = unplaced(violations, 0);

  return (
    <div className="mt-4 stack-3 border-t border-line pt-3">
      <label className="flex flex-wrap items-center gap-2">
        <span className="w-40 text-muted">{t('settings.scale.instanceLabel')}</span>
        <select
          className="field !w-auto"
          value={appearance.default_scale}
          onChange={(e) => void save({ default_scale: Number(e.target.value) })}
        >
          {SCALES.map((s) => (
            <option key={s} value={s}>{s}%</option>
          ))}
        </select>
      </label>
      <label className="flex flex-wrap items-center gap-2">
        <span className="w-40 text-muted">{t('settings.density.instanceLabel')}</span>
        <select
          className="field !w-auto"
          value={appearance.default_density ?? 'comfortable'}
          onChange={(e) => void save({ default_density: e.target.value as Density })}
        >
          {DENSITIES.map((d) => (
            <option key={d} value={d}>{t(DENSITY_KEY[d])}</option>
          ))}
        </select>
      </label>
      <label className="flex flex-wrap items-center gap-2">
        <span className="w-40 text-muted">{t('settings.layout.instanceLabel')}</span>
        <select
          className="field !w-auto"
          value={appearance.default_layout ?? 'classic'}
          onChange={(e) => void save({ default_layout: e.target.value as PageLayout })}
        >
          {LAYOUTS.map((l) => (
            <option key={l} value={l}>{t(LAYOUT_KEY[l])}</option>
          ))}
        </select>
      </label>
      <div className="stack-2">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={accent !== null}
            onChange={(e) => void save({ accent: e.target.checked ? { color: DEFAULT_ACCENT } : null })}
          />
          {t('settings.accent.use')}
        </label>
        {accent !== null && (
          <div className="pl-5">
            <label className="flex items-center gap-2">
              <input
                type="color"
                value={accentDraft}
                onChange={(e) => setAccentDraft(e.target.value)}
                onBlur={() => {
                  if (accentDraft !== accent) void save({ accent: { color: accentDraft } });
                }}
                aria-label={t('settings.accent.label')}
                aria-invalid={violations.some((v) => v.path === 'accent.color') || undefined}
              />
              <span className="font-mono text-xs text-muted">{accentDraft}</span>
            </label>
            {violations
              .filter((v) => v.path === 'accent.color')
              .map((v) => (
                <p key={v.message} role="alert" className="mt-1 text-xs text-danger">{v.message}</p>
              ))}
          </div>
        )}
        <p className="pl-5 text-xs text-muted">{t('settings.accent.hint')}</p>
      </div>
      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          className="mt-1"
          checked={appearance.locked}
          onChange={(e) => void save({ locked: e.target.checked })}
        />
        <span>
          {t('settings.lock.label')}
          <span className="block text-xs text-muted">{t('settings.lock.hint')}</span>
        </span>
      </label>
      {error && <p role="alert" className="text-xs text-danger">{error}</p>}
      {loose.map((v) => (
        <p key={`${v.path}${v.message}`} role="alert" className="text-xs text-danger">{v.message}</p>
      ))}
    </div>
  );
}

/** Custom palettes: up to 8, each with 10 token colors and a base. The hub checks the contrast on save. */
export function PaletteEditor() {
  const t = useT();
  const { appearance, saveInstance } = useAppearance();
  const stored = appearance?.palettes ?? null;
  const [draft, setDraft] = useState<PaletteDraft[]>(() => toDraft(stored));
  const [violations, setViolations] = useState<Violation[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<'idle' | 'saving' | 'saved'>('idle');

  // A palette list the hub stored (after a save, or changed elsewhere) replaces the draft; a local edit keeps it.
  const [seen, setSeen] = useState(stored);
  if (stored !== seen) {
    setSeen(stored);
    setDraft(toDraft(stored));
  }

  if (!appearance) return null;

  function edit(next: PaletteDraft[]) {
    setDraft(next);
    setViolations([]);
    setError(null);
    setState('idle');
  }

  function update(index: number, change: Partial<PaletteDraft>) {
    edit(draft.map((p, i) => (i === index ? { ...p, ...change } : p)));
  }

  async function save() {
    setState('saving');
    setError(null);
    setViolations([]);
    try {
      await saveInstance({ palettes: draft.map(({ id, name, base, tokens }) => ({ id, name, base, tokens })) });
      setState('saved');
    } catch (err) {
      if (err instanceof HubError) setViolations(err.violations);
      setError(saveError(err, t));
      setState('idle');
    }
  }

  const loose = unplaced(violations, draft.length);

  return (
    <Card title={t('settings.palette.title')}>
      <p className="text-xs text-muted">{t('settings.palette.hint')}</p>
      {draft.length === 0 && <p className="mt-2 text-muted">{t('settings.palette.empty')}</p>}
      {draft.map((p, index) => (
        <fieldset key={index} className="mt-3 stack-2 rounded-control border border-line p-2">
          <legend className="px-1 text-xs font-semibold">{p.name || p.id}</legend>
          <div className="flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1 text-xs text-muted">
              {t('settings.palette.id')}
              <input
                className="field !w-auto font-mono"
                value={p.id}
                pattern="[a-z0-9][a-z0-9-]{0,31}"
                onChange={(e) => update(index, { id: e.target.value })}
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              {t('settings.palette.name')}
              <input className="field !w-auto" maxLength={60} value={p.name} onChange={(e) => update(index, { name: e.target.value })} />
            </label>
            <label className="flex flex-col gap-1 text-xs text-muted">
              {t('settings.palette.base')}
              <select
                className="field !w-auto"
                value={p.base}
                onChange={(e) => update(index, { base: e.target.value as Base })}
              >
                {BASES.map((b) => (
                  <option key={b} value={b}>{labelFor(t, BUILT_IN_THEME, b)}</option>
                ))}
              </select>
            </label>
            <button type="button" className="btn" onClick={() => edit(draft.filter((_, i) => i !== index))}>
              {t('settings.palette.delete')}
            </button>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            {TOKEN_NAMES.map((token) => {
              const message = tokenViolation(violations, index, token);
              return (
                <div key={token}>
                  <label className="flex items-center gap-2">
                    <input
                      type="color"
                      value={p.tokens[token]}
                      aria-label={t(TOKEN_KEY[token])}
                      aria-invalid={message ? true : undefined}
                      onChange={(e) => update(index, { tokens: { ...p.tokens, [token]: e.target.value } })}
                    />
                    <span>{t(TOKEN_KEY[token])}</span>
                    <span className="font-mono text-xs text-muted">{p.tokens[token]}</span>
                  </label>
                  {message && <p role="alert" className="mt-1 text-xs text-danger">{message}</p>}
                </div>
              );
            })}
          </div>
        </fieldset>
      ))}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="btn"
          disabled={draft.length >= MAX_PALETTES}
          title={draft.length >= MAX_PALETTES ? t('settings.palette.full') : undefined}
          onClick={() => edit([...draft, { id: freshId(draft), name: t('settings.palette.newName'), base: 'graphite', tokens: { ...BUILTIN_TOKENS.graphite } }])}
        >
          {t('settings.palette.add')}
        </button>
        <button type="button" className="btn btn-primary" disabled={state === 'saving'} onClick={() => void save()}>
          {t('settings.palette.save')}
        </button>
        {state === 'saved' && <span role="status" className="text-xs text-muted">{t('settings.palette.saved')}</span>}
      </div>
      {error && <p role="alert" className="mt-2 text-xs text-danger">{error}</p>}
      {loose.map((v) => (
        <p key={`${v.path}${v.message}`} role="alert" className="mt-1 text-xs text-danger">{v.message}</p>
      ))}
    </Card>
  );
}

function toDraft(palettes: { id: string; name: string; base: Base; tokens: TokenSet }[] | null): PaletteDraft[] {
  return (palettes ?? []).map((p) => ({ id: p.id, name: p.name, base: p.base, tokens: { ...p.tokens } }));
}
