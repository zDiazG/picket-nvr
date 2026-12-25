import type { BuiltInTheme, CameraState, ExportJob, GrantAction, Role, UserStatus } from '../api/types.ts';
import type { MessageKey } from './index.ts';

/*
 * Shown text for the values the hub sends. The values themselves never change: a map only decides
 * what a reader sees. The maps typed against a contract union fail the type check until every member
 * has a key. A value a map does not know is shown as it arrives, so a new word still reads.
 */

/** Translates a key. Render code passes the `t` from `useT()`, so the text follows the language. */
export type Translate = (key: MessageKey) => string;

type LabelMap = Readonly<Record<string, MessageKey>>;

/** The shown text of a value: its catalog text when the map knows it, else the value itself. */
export function labelFor(tr: Translate, map: LabelMap, value: string): string {
  const key = Object.hasOwn(map, value) ? map[value] : undefined;
  return key ? tr(key) : value;
}

/** Live capture of a camera: the live badge and the camera tables. */
export const CAPTURE: Record<CameraState['capture'], MessageKey> = {
  capturing: 'status.capturing',
  stalled: 'status.stalled',
  unreachable: 'status.unreachable',
  stopped: 'status.stopped',
  unknown: 'status.unknown',
};

/** 24/7 recording of a camera. */
export const RECORDING: Record<CameraState['recording'], MessageKey> = {
  recording: 'status.recording',
  caching: 'status.caching',
  spooling: 'status.spooling',
  stopped: 'status.stopped',
  unknown: 'status.unknown',
};

/** Detection (object detection) of a camera. */
export const DETECTION: Record<CameraState['detection'], MessageKey> = {
  running: 'status.running',
  off: 'status.off',
  unavailable: 'status.unavailable',
  degraded: 'status.degraded',
  unknown: 'status.unknown',
};

/** Why detection is not running. */
export const DETECTION_REASON: Record<NonNullable<CameraState['detection_reason']>, MessageKey> = {
  disabled: 'detection.reason.disabled',
  no_accelerator: 'detection.reason.noAccelerator',
  over_budget: 'detection.reason.overBudget',
};

/** Account roles. */
export const ROLE: Record<Role, MessageKey> = {
  admin: 'role.admin',
  operator: 'role.operator',
  viewer: 'role.viewer',
};

/** Account status. The pending cell of the users table has its own longer text, so it does not use this map. */
export const USER_STATUS: Record<UserStatus, MessageKey> = {
  active: 'status.active',
  pending: 'status.pending',
  disabled: 'status.disabled',
};

/** What a user may do with a camera. */
export const GRANT_ACTION: Record<GrantAction, MessageKey> = {
  view_live: 'grant.view_live',
  view_archive: 'grant.view_archive',
  export: 'grant.export',
  ptz: 'grant.ptz',
  review: 'grant.review',
};

/** Node roles. The system page and the node list use the same words. */
export const NODE_ROLE: Record<'storage' | 'vision' | 'hub', MessageKey> = {
  storage: 'system.role.storage',
  vision: 'system.role.vision',
  hub: 'system.role.hub',
};

/** Export job states. */
export const EXPORT_STATE: Record<ExportJob['state'], MessageKey> = {
  queued: 'exports.state.queued',
  running: 'exports.state.running',
  ready: 'exports.state.ready',
  failed: 'exports.state.failed',
  expired: 'exports.state.expired',
  cancelled: 'exports.state.cancelled',
};

/** Failure codes of an export job. A code not listed here is shown as it arrives. */
export const EXPORT_FAILURE: LabelMap = {
  source_expired: 'exports.failure.sourceExpired',
  storage_unavailable: 'exports.failure.storageUnavailable',
  no_space: 'exports.failure.noSpace',
  interrupted: 'exports.failure.interrupted',
  export_failed: 'exports.failure.failed',
};

/**
 * Detector classes and the clip kinds that share the label field. The hub takes classes from the
 * vision node's configuration, so this list covers the common ones; any other class is shown as it arrives.
 */
export const DETECT_CLASS: LabelMap = {
  person: 'class.person',
  car: 'class.car',
  truck: 'class.truck',
  bus: 'class.bus',
  motorcycle: 'class.motorcycle',
  bicycle: 'class.bicycle',
  boat: 'class.boat',
  bird: 'class.bird',
  cat: 'class.cat',
  dog: 'class.dog',
  horse: 'class.horse',
  package: 'class.package',
  motion: 'clip.kind.motion',
  object: 'clip.kind.object',
};

/** The built-in themes. A custom palette is not here: its name is shown as the user gave it. */
export const BUILT_IN_THEME: Record<BuiltInTheme, MessageKey> = {
  graphite: 'theme.graphite',
  amoled: 'theme.amoled',
  light: 'theme.light',
};

/**
 * The text of a theme reference: a built-in theme's name, the name of a custom palette as given,
 * or the reference itself when no palette has that id.
 */
export function themeText(tr: Translate, ref: string, palettes: readonly { id: string; name: string }[]): string {
  if (Object.hasOwn(BUILT_IN_THEME, ref)) return labelFor(tr, BUILT_IN_THEME, ref);
  const id = ref.replace(/^palette:/, '');
  return palettes.find((p) => p.id === id)?.name ?? ref;
}
