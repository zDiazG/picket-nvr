import { useState } from 'react';
import type { Motion, MotionOverride } from '../api/types.ts';
import { Card } from '../components/ResourceView.tsx';
import { EYE_ACTIONS, type EyeAction } from '../lib/eye/actions.ts';
import { playEye, type Pace } from '../lib/eye/scheduler.ts';
import { BRAND_ACTIONS, CATEGORIES, EMPTY_OVERRIDE, MIN_PAUSE_SCALE, PACE_NAMES, followsSystem, paceOf, type BrandAction, type MotionCategory } from '../lib/motion.ts';
import { useT, type MessageKey } from '../i18n/index.ts';
import { useMotion } from '../motion.tsx';
import { describeAuthError } from './AuthForm.tsx';

const FOLLOW_NONE: Record<MotionCategory, boolean> = { brand: false, recording: false, interface: false };

const CATEGORY_LABEL: Record<MotionCategory, MessageKey> = {
  brand: 'anim.cat.brand',
  recording: 'anim.cat.recording',
  interface: 'anim.cat.interface',
};
const ACTION_LABEL: Record<BrandAction, MessageKey> = { glance: 'anim.action.glance', blink: 'anim.action.blink', pupil: 'anim.action.pupil' };
const PLAY_LABEL: Record<EyeAction, MessageKey> = { glance: 'anim.play.glance', blink: 'anim.play.blink', 'double-blink': 'anim.play.doubleBlink', pupil: 'anim.play.pupil' };
const PACE_LABEL: Record<Pace, MessageKey> = { calm: 'animations.pace.calm', normal: 'animations.pace.normal', lively: 'animations.pace.lively' };

/** Saves on each change, as the other settings do, and reports a refusal under the card. */
function useSave<T>(save: (v: T) => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (v: T) => {
    setBusy(true);
    setError(null);
    try {
      await save(v);
    } catch (err) {
      setError(describeAuthError(err));
    }
    setBusy(false);
  };
  return { busy, error, run };
}

function Check({ label, checked, onChange, hint }: { label: string; checked: boolean; onChange: (v: boolean) => void; hint?: string }) {
  return (
    <label className="flex items-start gap-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>
        {label}
        {hint && <span className="block text-xs text-muted">{hint}</span>}
      </span>
    </label>
  );
}

export function AnimationSettings() {
  const { isAdmin } = useMotion();
  return (
    <>
      {isAdmin && <InstanceAnimations />}
      <UserAnimations />
      {isAdmin && <AnimationTest />}
    </>
  );
}

function InstanceAnimations() {
  const t = useT();
  const { instance, saveInstance } = useMotion();
  const { busy, error, run } = useSave(saveInstance);
  const set = (change: Partial<Motion>) => void run({ ...instance, ...change });
  return (
    <Card title={t('anim.everyone')}>
      <fieldset className="stack-2" disabled={busy}>
        <legend className="sr-only">{t('anim.everyone')}</legend>
        <Check label={t('anim.animations')} checked={instance.enabled} onChange={(v) => set({ enabled: v })} hint={t('anim.offHint')} />
        <div className="stack-2 pl-6">
          {CATEGORIES.map((c) => (
            <Check key={c} label={t(CATEGORY_LABEL[c])} checked={instance.categories[c]} onChange={(v) => set({ categories: { ...instance.categories, [c]: v } })} />
          ))}
          <div className="stack-2 pl-6">
            {BRAND_ACTIONS.map((a) => (
              <Check key={a} label={t(ACTION_LABEL[a])} checked={instance.brand[a]} onChange={(v) => set({ brand: { ...instance.brand, [a]: v } })} />
            ))}
          </div>
          <div className="stack-1 pl-6">
            <label className="flex max-w-md items-center justify-between gap-3">
              <span>{t('animations.pace.label')}</span>
              <select
                className="rounded-control border border-line bg-panel px-2 py-1"
                value={paceOf(instance.brand_pace)}
                onChange={(e) => set({ brand_pace: paceOf(e.target.value) })}
              >
                {PACE_NAMES.map((p) => (
                  <option key={p} value={p}>
                    {t(PACE_LABEL[p])}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-xs text-muted">{t('animations.pace.help')}</p>
          </div>
        </div>
        <fieldset className="stack-2">
          <legend className="text-xs text-muted">{t('anim.followLegend')}</legend>
          {CATEGORIES.map((c) => (
            <Check
              key={c}
              label={t(CATEGORY_LABEL[c])}
              checked={instance.follow_system?.[c] ?? false}
              onChange={(v) => set({ follow_system: { ...FOLLOW_NONE, ...instance.follow_system, [c]: v } })}
            />
          ))}
        </fieldset>
        <Check
          label={t('anim.usersMayChange')}
          checked={instance.users_may_change}
          onChange={(v) => set({ users_may_change: v })}
          hint={t('anim.usersHint')}
        />
      </fieldset>
      {error && <p role="alert" className="mt-2 text-danger">{error}</p>}
    </Card>
  );
}

type Choice = 'follow' | 'on' | 'off';
const toChoice = (v: boolean | null): Choice => (v === null ? 'follow' : v ? 'on' : 'off');
const fromChoice = (c: string): boolean | null => (c === 'on' ? true : c === 'off' ? false : null);

function Tri({ label, value, inherited, onChange }: { label: string; value: boolean | null; inherited: boolean; onChange: (v: boolean | null) => void }) {
  const t = useT();
  return (
    <label className="flex items-center justify-between gap-3">
      <span>{label}</span>
      <select className="rounded-control border border-line bg-panel px-2 py-1" value={toChoice(value)} onChange={(e) => onChange(fromChoice(e.target.value))}>
        <option value="follow">{t('anim.default', { state: inherited ? t('common.on') : t('common.off') })}</option>
        <option value="on">{t('anim.on')}</option>
        <option value="off">{t('anim.off')}</option>
      </select>
    </label>
  );
}

function UserAnimations() {
  const t = useT();
  const { instance, user, saveUser, systemReduced } = useMotion();
  const { busy, error, run } = useSave(saveUser);
  if (!instance.users_may_change || !instance.enabled) {
    return (
      <Card title={t('anim.yourTitle')}>
        <p className="text-muted">
          {instance.enabled ? t('anim.adminSets') : t('anim.adminOff')}
        </p>
      </Card>
    );
  }
  const own = user ?? EMPTY_OVERRIDE;
  const follows = CATEGORIES.some((c) => followsSystem(instance, own, c));
  const set = (change: Partial<MotionOverride>) => void run({ ...own, ...change });
  const on = (c: MotionCategory) => instance.enabled && instance.categories[c];
  return (
    <Card title={t('anim.yourTitle')}>
      <fieldset className="max-w-md stack-2" disabled={busy}>
        <legend className="sr-only">{t('anim.yourTitle')}</legend>
        <Tri label={t('anim.allAnimations')} value={own.enabled} inherited onChange={(v) => set({ enabled: v })} />
        {CATEGORIES.filter(on).map((c) => (
          <Tri key={c} label={t(CATEGORY_LABEL[c])} value={own.categories[c]} inherited onChange={(v) => set({ categories: { ...own.categories, [c]: v } })} />
        ))}
        {on('brand') &&
          BRAND_ACTIONS.filter((a) => instance.brand[a]).map((a) => (
            <Tri key={a} label={t('anim.logoEyeAction', { action: t(ACTION_LABEL[a]).toLowerCase() })} value={own.brand[a]} inherited onChange={(v) => set({ brand: { ...own.brand, [a]: v } })} />
          ))}
      </fieldset>
      <label className="mt-3 flex max-w-md items-center justify-between gap-3">
        <span>{t('anim.followMySystem')}</span>
        <select
          className="rounded-control border border-line bg-panel px-2 py-1"
          disabled={busy}
          value={toChoice(own.follow_system ?? null)}
          onChange={(e) => set({ follow_system: fromChoice(e.target.value) })}
        >
          <option value="follow">{t('anim.default', { state: CATEGORIES.some((c) => instance.follow_system?.[c]) ? t('anim.asHub') : t('common.no') })}</option>
          <option value="on">{t('anim.yes')}</option>
          <option value="off">{t('anim.no')}</option>
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">
        {t('anim.followHelp')}
      </p>
      {systemReduced && (
        <p className="mt-1 text-xs text-muted" role="status">
          {t('anim.systemNote')}
          {follows ? t('anim.offHere') : t('anim.ignoreHere')}
        </p>
      )}
      {user !== null && (
        <button type="button" className="btn mt-2" disabled={busy} onClick={() => void run(null)}>
          {t('anim.useDefaults')}
        </button>
      )}
      {error && <p role="alert" className="mt-2 text-danger">{error}</p>}
    </Card>
  );
}

function AnimationTest() {
  const t = useT();
  const { test, setTest } = useMotion();
  const force = test.force;
  return (
    <Card title={t('anim.testTitle')}>
      <div className="stack-3">
        <Check
          label={t('anim.testMode')}
          checked={test.active}
          onChange={(v) => setTest({ ...test, active: v })}
          hint={t('anim.testHint')}
        />
        <fieldset className="stack-2" disabled={!test.active}>
          <legend className="text-xs text-muted">{t('anim.forceOn')}</legend>
          {CATEGORIES.map((c) => (
            <Check key={c} label={t(CATEGORY_LABEL[c])} checked={force.categories[c]} onChange={(v) => setTest({ ...test, force: { ...force, categories: { ...force.categories, [c]: v } } })} />
          ))}
          <div className="stack-2 pl-6">
            {BRAND_ACTIONS.map((a) => (
              <Check key={a} label={t(ACTION_LABEL[a])} checked={force.brand[a]} onChange={(v) => setTest({ ...test, force: { ...force, brand: { ...force.brand, [a]: v } } })} />
            ))}
          </div>
          <label className="block">
            <span className="block">{t('anim.pause', { percent: Math.round(test.pauseScale * 100) })}</span>
            <input
              type="range"
              min={MIN_PAUSE_SCALE}
              max={1}
              step={0.01}
              value={test.pauseScale}
              onChange={(e) => setTest({ ...test, pauseScale: Number(e.target.value) })}
              className="hit w-full max-w-xs"
            />
            <span className="block text-xs text-muted">{t('anim.pauseHint')}</span>
          </label>
        </fieldset>
        <div className="flex flex-wrap gap-2">
          {EYE_ACTIONS.map((a) => (
            <button key={a} type="button" className="btn" onClick={() => playEye(a)}>
              {t('anim.play', { action: t(PLAY_LABEL[a]).toLowerCase() })}
            </button>
          ))}
        </div>
      </div>
    </Card>
  );
}
