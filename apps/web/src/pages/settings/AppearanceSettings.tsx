import { useState } from 'react';
import { useAuth } from '../../auth.tsx';
import { Card } from '../../components/ResourceView.tsx';
import { useSidebar, useWide, type SidebarMode } from '../../lib/sidebar.ts';
import { useAppearance } from '../../appearance/provider.tsx';
import { useVariant } from '../../hooks/useVariant.ts';
import { LAYOUTS, type Density, type PageLayout } from '../../appearance/builtins.ts';
import { DENSITIES, DENSITY_KEY, LAYOUT_KEY, InstanceAppearanceSettings, PaletteEditor } from '../InstanceAppearanceSettings.tsx';
import { describeHubError } from '../../lib/errors.ts';
import { useT, type MessageKey } from '../../i18n/index.ts';
import { themeText } from '../../i18n/labels.ts';
import { AnimationSettings } from '../AnimationSettings.tsx';
import { LanguageSetting } from './LanguageSettings.tsx';

const SIDEBAR_CHOICES: { mode: SidebarMode; labelKey: MessageKey; hintKey: MessageKey }[] = [
  { mode: 'expanded', labelKey: 'settings.sidebar.full', hintKey: 'settings.sidebar.fullHint' },
  { mode: 'rail', labelKey: 'settings.sidebar.iconsOnly', hintKey: 'settings.sidebar.iconsOnlyHint' },
  { mode: 'hidden', labelKey: 'settings.sidebar.hidden', hintKey: 'settings.sidebar.hiddenHint' },
];

export function SidebarSetting() {
  const t = useT();
  const { state } = useAuth();
  const sidebar = useSidebar(state.status === 'ready' ? state.me.id : null);
  // The setting shapes the labelled sidebar and the rail, which this screen draws only from 1024 px wide
  // and only in the classic layout. Phones and narrower screens draw the drawer, and the workspace
  // layout draws the top bar, so the setting is off there. The layout is the one this screen renders,
  // not the account's choice: a phone shows classic whatever the account picked.
  const shown = useVariant();
  const wide = useWide();
  const inWorkspace = shown === 'workspace';
  const off = inWorkspace || !wide;
  return (
    <Card title={t('settings.sidebar.title')}>
      <fieldset className="stack-2" disabled={off}>
        <legend className="sr-only">{t('settings.sidebar.title')}</legend>
        {SIDEBAR_CHOICES.map((c) => (
          <label key={c.mode} className="flex items-start gap-2">
            <input type="radio" name="sidebar" checked={sidebar.pref.mode === c.mode} onChange={() => sidebar.setMode(c.mode)} />
            <span>
              {t(c.labelKey)}
              <span className="block text-xs text-muted">{t(c.hintKey)}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {off && <p className="mt-2 text-xs text-muted">{t(inWorkspace ? 'settings.sidebar.workspaceHint' : 'settings.sidebar.narrowHint')}</p>}
      <p className="mt-2 text-xs text-muted">{t('settings.sidebar.note')}</p>
    </Card>
  );
}

/** Text sizes a user may pick, in percent of the default. The hub and the browser both clamp to 85-130. */
const TEXT_SCALES = [85, 90, 95, 100, 105, 110, 115, 120, 125, 130] as const;

export function AppearanceSettings() {
  const t = useT();
  const { resolved, appearance, settings, isAdmin, saveUserTheme, saveUserSettings, saveInstance } = useAppearance();
  const [error, setError] = useState<string | null>(null);
  const palettes = appearance?.palettes ?? [];
  const options = ['graphite', 'amoled', 'light', ...palettes.map((p) => `palette:${p.id}`)];
  const label = (ref: string) => themeText(t, ref, palettes);
  const run = (change: () => Promise<void>) => {
    setError(null);
    change().catch((err: unknown) => setError(describeHubError(err)));
  };
  const locked = resolved.locked;
  return (
    <div className="stack-3">
      <LanguageSetting />
      <Card title={t('settings.theme.userTitle')}>
        <fieldset className="flex flex-wrap gap-x-4 gap-y-2" disabled={locked}>
          <legend className="sr-only">{t('settings.theme.legend')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="theme"
              checked={settings?.theme == null}
              onChange={() => run(() => saveUserTheme(null))}
            />
            {t('settings.theme.followInstance')}
          </label>
          {options.map((ref) => (
            <label key={ref} className="flex items-center gap-2">
              <input
                type="radio"
                name="theme"
                checked={settings?.theme === ref}
                onChange={() => run(() => saveUserTheme(ref))}
              />
              {label(ref)}
            </label>
          ))}
        </fieldset>
        {locked ? (
          <p className="mt-2 text-xs text-muted" role="status">{t('err.code.appearance_locked')}</p>
        ) : (
          <p className="mt-2 text-xs text-muted">{t('settings.theme.accountHelp')}</p>
        )}
        {error ? <p className="mt-2 text-xs text-danger" role="alert">{error}</p> : null}
      </Card>
      <Card title={t('settings.density.userTitle')}>
        <fieldset className="flex flex-wrap gap-x-4 gap-y-2" disabled={locked}>
          <legend className="sr-only">{t('settings.density.legend')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="density"
              checked={settings?.density == null}
              onChange={() => run(() => saveUserSettings({ density: null }))}
            />
            {t('settings.theme.followInstance')}
          </label>
          {DENSITIES.map((d) => (
            <label key={d} className="flex items-center gap-2">
              <input
                type="radio"
                name="density"
                checked={settings?.density === d}
                onChange={() => run(() => saveUserSettings({ density: d as Density }))}
              />
              {t(DENSITY_KEY[d])}
            </label>
          ))}
        </fieldset>
        {locked ? <p className="mt-2 text-xs text-muted">{t('settings.density.locked')}</p> : <p className="mt-2 text-xs text-muted">{t('settings.density.accountHelp')}</p>}
      </Card>
      <Card title={t('settings.layout.userTitle')}>
        <fieldset className="flex flex-wrap gap-x-4 gap-y-2" disabled={locked}>
          <legend className="sr-only">{t('settings.layout.legend')}</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="layout"
              checked={settings?.layout == null}
              onChange={() => run(() => saveUserSettings({ layout: null }))}
            />
            {t('settings.theme.followInstance')}
          </label>
          {LAYOUTS.map((l) => (
            <label key={l} className="flex items-center gap-2">
              <input
                type="radio"
                name="layout"
                checked={settings?.layout === l}
                onChange={() => run(() => saveUserSettings({ layout: l as PageLayout }))}
              />
              {t(LAYOUT_KEY[l])}
            </label>
          ))}
        </fieldset>
        {locked ? <p className="mt-2 text-xs text-muted">{t('settings.layout.locked')}</p> : <p className="mt-2 text-xs text-muted">{t('settings.layout.accountHelp')}</p>}
      </Card>
      <Card title={t('settings.scale.userTitle')}>
        <label className="flex flex-wrap items-center gap-2">
          {t('settings.scale.label')}
          <select
            aria-label={t('settings.scale.label')}
            className="field"
            disabled={locked}
            value={settings?.scale == null ? 'default' : String(settings.scale)}
            onChange={(e) => run(() => saveUserSettings({ scale: e.target.value === 'default' ? null : Number(e.target.value) }))}
          >
            <option value="default">{t('settings.scale.instanceDefault', { scale: appearance?.default_scale ?? 100 })}</option>
            {TEXT_SCALES.map((v) => (
              <option key={v} value={v}>{v}%</option>
            ))}
          </select>
        </label>
        {locked ? <p className="mt-2 text-xs text-muted">{t('settings.scale.locked')}</p> : <p className="mt-2 text-xs text-muted">{t('settings.scale.accountHelp')}</p>}
      </Card>
      <SidebarSetting />
      <Card title={t('settings.instanceDefault')}>
        {appearance ? (
          <>
            <p>
              {t('settings.instanceLine', { theme: label(appearance.default_theme), scale: appearance.default_scale })}{' '}
              {appearance.locked ? t('settings.lockedByAdmin') : t('settings.chooseOwn')}
            </p>
            {isAdmin ? (
              <label className="mt-3 flex flex-wrap items-center gap-2">
                {t('settings.theme.instanceLabel')}
                <select
                  className="field"
                  value={appearance.default_theme}
                  onChange={(e) => run(() => saveInstance({ default_theme: e.target.value }))}
                >
                  {options.map((ref) => (
                    <option key={ref} value={ref}>{label(ref)}</option>
                  ))}
                </select>
              </label>
            ) : null}
            {isAdmin ? <InstanceAppearanceSettings /> : null}
          </>
        ) : (
          <p className="text-muted">{t('settings.instanceUnavailable')}</p>
        )}
      </Card>
      {isAdmin && appearance ? <PaletteEditor /> : null}
      <AnimationSettings />
    </div>
  );
}
