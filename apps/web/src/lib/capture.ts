/**
 * Manual capture (ADR-0033): the length menu, the custom length check, the time left and the
 * message for each code the hub can answer. The hub and the storage node enforce the bounds too.
 */
import { useSyncExternalStore } from 'react';
import type { CaptureSession } from '../api/types.ts';
import { HubError } from '../api/client.ts';
import { t, type MessageKey } from '../i18n/index.ts';

export const MIN_SECONDS = 5;
export const MAX_SECONDS = 28_800;
export const DEFAULT_SECONDS = 30 * 60;

export type LengthChoice = '5m' | '15m' | '30m' | '1h' | '90m' | '3h' | 'custom';
export const DEFAULT_CHOICE: LengthChoice = '30m';

/** In ascending order; the menu starts on the default. */
export const LENGTH_CHOICES: ReadonlyArray<{ id: LengthChoice; label: string; seconds: number | null }> = [
  { id: '5m', label: '5min', seconds: 300 },
  { id: '15m', label: '15min', seconds: 900 },
  { id: '30m', label: '30min', seconds: DEFAULT_SECONDS },
  { id: '1h', label: '1h', seconds: 3600 },
  { id: '90m', label: '1h 30min', seconds: 5400 },
  { id: '3h', label: '3h', seconds: 10800 },
  { id: 'custom', label: 'Custom', seconds: null },
];

/**
 * Where the length menu sits next to the Record button. `button-first` keeps the button on the
 * left and the menu on its right, and the menu gives way to the countdown in place. `select-first`
 * puts the menu on the left and the two swap sides when a recording starts. This is the project
 * default; one browser can try the other with
 * `localStorage.setItem('picket.record.layout', 'select-first')` (remove the key to go back).
 */
export type RecordLayout = 'button-first' | 'select-first';
export const RECORD_LAYOUT: RecordLayout = 'button-first';
const LAYOUT_KEY = 'picket.record.layout';

export function recordLayout(): RecordLayout {
  try {
    const chosen = window.localStorage.getItem(LAYOUT_KEY);
    if (chosen === 'button-first' || chosen === 'select-first') return chosen;
  } catch {
    // Storage may be blocked; the project default applies.
  }
  return RECORD_LAYOUT;
}

export type CustomUnit = 'seconds' | 'minutes';

/** The length in seconds of a custom entry, or null when it is not a whole number in range. */
export function customSeconds(value: string, unit: CustomUnit): number | null {
  if (!/^\d+$/.test(value.trim())) return null;
  const amount = Number(value.trim());
  const seconds = unit === 'minutes' ? amount * 60 : amount;
  return seconds >= MIN_SECONDS && seconds <= MAX_SECONDS ? seconds : null;
}

/** The length to send for a menu choice, or null when a custom entry is not valid. */
export function lengthFor(choice: LengthChoice, custom: string, unit: CustomUnit): number | null {
  if (choice === 'custom') return customSeconds(custom, unit);
  return LENGTH_CHOICES.find((c) => c.id === choice)?.seconds ?? null;
}

/** Bounds of the instance part length; the storage node takes parts of 5 to 60 minutes. */
export const MIN_PART_SECONDS = 300;
export const MAX_PART_SECONDS = 3600;
export const DEFAULT_PART_SECONDS = 900;

/** A part length typed in whole minutes (5 to 60) as seconds, or null. */
export function partSeconds(text: string): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  const seconds = Number(text.trim()) * 60;
  return seconds >= MIN_PART_SECONDS && seconds <= MAX_PART_SECONDS ? seconds : null;
}

export interface LengthStart {
  choice: LengthChoice;
  custom: string;
  unit: CustomUnit;
}

/**
 * Where the length menu starts for a default length: the menu entry with that length, or a
 * custom entry in minutes (whole minutes) or seconds. A length out of range starts on the
 * project default.
 */
export function startFor(seconds: number): LengthStart {
  if (!Number.isInteger(seconds) || seconds < MIN_SECONDS || seconds > MAX_SECONDS) {
    return { choice: DEFAULT_CHOICE, custom: '30', unit: 'minutes' };
  }
  const entry = LENGTH_CHOICES.find((c) => c.seconds === seconds);
  if (entry) return { choice: entry.id, custom: '30', unit: 'minutes' };
  return seconds % 60 === 0
    ? { choice: 'custom', custom: String(seconds / 60), unit: 'minutes' }
    : { choice: 'custom', custom: String(seconds), unit: 'seconds' };
}

// The instance default length the hub serves (Appearance.capture). The project default applies
// until it is loaded.
let instanceDefault = DEFAULT_SECONDS;
const defaultListeners = new Set<() => void>();

export function setCaptureDefault(seconds: number | null | undefined): void {
  const next = typeof seconds === 'number' && Number.isInteger(seconds) && seconds >= MIN_SECONDS && seconds <= MAX_SECONDS
    ? seconds
    : DEFAULT_SECONDS;
  if (next === instanceDefault) return;
  instanceDefault = next;
  for (const l of defaultListeners) l();
}

export function captureDefault(): number {
  return instanceDefault;
}

function subscribeDefault(l: () => void): () => void {
  defaultListeners.add(l);
  return () => defaultListeners.delete(l);
}

/** The default length in seconds, for a component that renders again when it changes. */
export function useCaptureDefault(): number {
  return useSyncExternalStore(subscribeDefault, captureDefault, captureDefault);
}

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

/** Time left until the server deadline, as the text the status shows. */
/** The time left as a countdown: -1:30:00, -9:30, -0:02. */
export function remainingText(session: CaptureSession, nowMs: number): string {
  const left = Math.max(0, Math.ceil((Date.parse(session.deadline) - nowMs) / 1000));
  const hours = Math.floor(left / 3600);
  const minutes = Math.floor((left % 3600) / 60);
  const seconds = left % 60;
  return hours > 0 ? `-${hours}:${pad(minutes)}:${pad(seconds)}` : `-${minutes}:${pad(seconds)}`;
}

const MESSAGES: Record<string, MessageKey> = {
  capture_grant_required: 'capture.err.grant',
  capture_duration_out_of_range: 'capture.err.range',
  capture_source_unavailable: 'capture.err.source',
  capture_not_active: 'capture.err.notActive',
  node_unreachable: 'capture.err.node',
};

/** The sentence shown for a failed capture request. */
export function captureError(error: unknown): string {
  if (error instanceof HubError) return t(MESSAGES[error.code] ?? 'capture.err.failed');
  return t('capture.err.failed');
}
