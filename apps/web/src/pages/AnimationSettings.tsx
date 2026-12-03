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

const CATEGORY_LABEL: Record<MotionCategory, string> = {
  brand: 'Logo eye',
  recording: 'Recording indicator and control',
  interface: 'Panel transitions',
};
const ACTION_LABEL: Record<BrandAction, string> = { glance: 'Glances', blink: 'Blinks', pupil: 'Pupil changes' };
const PLAY_LABEL: Record<EyeAction, string> = { glance: 'Glance', blink: 'Blink', 'double-blink': 'Double blink', pupil: 'Pupil' };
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
  const { instance, saveInstance } = useMotion();
  const { busy, error, run } = useSave(saveInstance);
  const t = useT();
  const set = (change: Partial<Motion>) => void run({ ...instance, ...change });
  return (
    <Card title="Animations for everyone">
      <fieldset className="space-y-2" disabled={busy}>
        <legend className="sr-only">Animations for everyone</legend>
        <Check label="Animations" checked={instance.enabled} onChange={(v) => set({ enabled: v })} hint="Off turns every animation off for every user." />
        <div className="space-y-2 pl-6">
          {CATEGORIES.map((c) => (
            <Check key={c} label={CATEGORY_LABEL[c]} checked={instance.categories[c]} onChange={(v) => set({ categories: { ...instance.categories, [c]: v } })} />
          ))}
          <div className="space-y-2 pl-6">
            {BRAND_ACTIONS.map((a) => (
              <Check key={a} label={ACTION_LABEL[a]} checked={instance.brand[a]} onChange={(v) => set({ brand: { ...instance.brand, [a]: v } })} />
            ))}
          </div>
          <div className="space-y-1 pl-6">
            <label className="flex max-w-md items-center justify-between gap-3">
              <span>{t('animations.pace.label')}</span>
              <select
                className="rounded border border-line bg-panel px-2 py-1"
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
        <fieldset className="space-y-2">
          <legend className="text-xs text-muted">Follow the system&apos;s reduced-motion setting when a user chose nothing</legend>
          {CATEGORIES.map((c) => (
            <Check
              key={c}
              label={CATEGORY_LABEL[c]}
              checked={instance.follow_system?.[c] ?? false}
              onChange={(v) => set({ follow_system: { ...FOLLOW_NONE, ...instance.follow_system, [c]: v } })}
            />
          ))}
        </fieldset>
        <Check
          label="Users may change their own animations"
          checked={instance.users_may_change}
          onChange={(v) => set({ users_may_change: v })}
          hint="A user can then turn off, or back on, what is on here. What is off here stays off."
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
  return (
    <label className="flex items-center justify-between gap-3">
      <span>{label}</span>
      <select className="rounded border border-line bg-panel px-2 py-1" value={toChoice(value)} onChange={(e) => onChange(fromChoice(e.target.value))}>
        <option value="follow">Default ({inherited ? 'on' : 'off'})</option>
        <option value="on">On</option>
        <option value="off">Off</option>
      </select>
    </label>
  );
}

function UserAnimations() {
  const { instance, user, saveUser, systemReduced } = useMotion();
  const { busy, error, run } = useSave(saveUser);
  if (!instance.users_may_change || !instance.enabled) {
    return (
      <Card title="Your animations">
        <p className="text-muted">
          {instance.enabled ? 'An admin sets the animations for everyone on this hub.' : 'An admin turned animations off for everyone on this hub.'}
        </p>
      </Card>
    );
  }
  const own = user ?? EMPTY_OVERRIDE;
  const follows = CATEGORIES.some((c) => followsSystem(instance, own, c));
  const set = (change: Partial<MotionOverride>) => void run({ ...own, ...change });
  const on = (c: MotionCategory) => instance.enabled && instance.categories[c];
  return (
    <Card title="Your animations">
      <fieldset className="max-w-md space-y-2" disabled={busy}>
        <legend className="sr-only">Your animations</legend>
        <Tri label="All animations" value={own.enabled} inherited onChange={(v) => set({ enabled: v })} />
        {CATEGORIES.filter(on).map((c) => (
          <Tri key={c} label={CATEGORY_LABEL[c]} value={own.categories[c]} inherited onChange={(v) => set({ categories: { ...own.categories, [c]: v } })} />
        ))}
        {on('brand') &&
          BRAND_ACTIONS.filter((a) => instance.brand[a]).map((a) => (
            <Tri key={a} label={`Logo eye: ${ACTION_LABEL[a].toLowerCase()}`} value={own.brand[a]} inherited onChange={(v) => set({ brand: { ...own.brand, [a]: v } })} />
          ))}
      </fieldset>
      <label className="mt-3 flex max-w-md items-center justify-between gap-3">
        <span>Follow my system&apos;s reduced-motion setting</span>
        <select
          className="rounded border border-line bg-panel px-2 py-1"
          disabled={busy}
          value={toChoice(own.follow_system ?? null)}
          onChange={(e) => set({ follow_system: fromChoice(e.target.value) })}
        >
          <option value="follow">Default ({CATEGORIES.some((c) => instance.follow_system?.[c]) ? 'as the hub sets it' : 'no'})</option>
          <option value="on">Yes</option>
          <option value="off">No</option>
        </select>
      </label>
      <p className="mt-2 text-xs text-muted">
        Default follows the hub. A setting you chose here always applies. With Yes, a system request for reduced motion
        turns off the animations you left on Default.
      </p>
      {systemReduced && (
        <p className="mt-1 text-xs text-muted" role="status">
          This browser reports a reduced-motion request from the system.
          {follows ? ' Animations you left on Default are off here.' : ' The animations on this page ignore it.'}
        </p>
      )}
      {user !== null && (
        <button type="button" className="btn mt-2" disabled={busy} onClick={() => void run(null)}>
          Use the defaults
        </button>
      )}
      {error && <p role="alert" className="mt-2 text-danger">{error}</p>}
    </Card>
  );
}

function AnimationTest() {
  const { test, setTest } = useMotion();
  const force = test.force;
  return (
    <Card title="Animation test">
      <div className="space-y-3">
        <Check
          label="Test mode in this browser"
          checked={test.active}
          onChange={(v) => setTest({ ...test, active: v })}
          hint="Only this browser, until you turn it off or sign out. Nothing is saved on the hub."
        />
        <fieldset className="space-y-2" disabled={!test.active}>
          <legend className="text-xs text-muted">Force on</legend>
          {CATEGORIES.map((c) => (
            <Check key={c} label={CATEGORY_LABEL[c]} checked={force.categories[c]} onChange={(v) => setTest({ ...test, force: { ...force, categories: { ...force.categories, [c]: v } } })} />
          ))}
          <div className="space-y-2 pl-6">
            {BRAND_ACTIONS.map((a) => (
              <Check key={a} label={ACTION_LABEL[a]} checked={force.brand[a]} onChange={(v) => setTest({ ...test, force: { ...force, brand: { ...force.brand, [a]: v } } })} />
            ))}
          </div>
          <label className="block">
            <span className="block">Pause between eye actions: {Math.round(test.pauseScale * 100)}%</span>
            <input
              type="range"
              min={MIN_PAUSE_SCALE}
              max={1}
              step={0.01}
              value={test.pauseScale}
              onChange={(e) => setTest({ ...test, pauseScale: Number(e.target.value) })}
              className="w-full max-w-xs"
            />
            <span className="block text-xs text-muted">Shortens the pauses only; each action keeps its speed.</span>
          </label>
        </fieldset>
        <div className="flex flex-wrap gap-2">
          {EYE_ACTIONS.map((a) => (
            <button key={a} type="button" className="btn" onClick={() => playEye(a)}>
              Play {PLAY_LABEL[a].toLowerCase()}
            </button>
          ))}
        </div>
      </div>
    </Card>
  );
}
