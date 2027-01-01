import { HubError } from '../api/client.ts';
import { t, type MessageKey } from '../i18n/index.ts';

/**
 * Every error code the hub sends that has wording of its own. A code missing here shows the
 * hub's message, which is English. Add a code here and in both catalogs when the hub gains one.
 */
const CODE_KEYS = {
  appearance_locked: 'err.code.appearance_locked',
  camera_configured: 'err.code.camera_configured',
  camera_exists: 'err.code.camera_exists',
  camera_offline: 'err.code.camera_offline',
  capture_duration_out_of_range: 'err.code.capture_duration_out_of_range',
  capture_grant_required: 'err.code.capture_grant_required',
  capture_not_active: 'err.code.capture_not_active',
  capture_source_unavailable: 'err.code.capture_source_unavailable',
  channel_unavailable: 'err.code.channel_unavailable',
  codec_unsupported: 'err.code.codec_unsupported',
  contrast_too_low: 'err.code.contrast_too_low',
  csrf_failed: 'err.code.csrf_failed',
  email_taken: 'err.code.email_taken',
  error: 'err.code.error',
  event_exists: 'err.code.event_exists',
  export_exists: 'err.code.export_exists',
  export_no_space: 'err.code.export_no_space',
  export_not_ready: 'err.code.export_not_ready',
  export_quota_exceeded: 'err.code.export_quota_exceeded',
  footage_removal_unsupported: 'err.code.footage_removal_unsupported',
  forbidden: 'err.code.forbidden',
  gone: 'err.code.gone',
  internal_error: 'err.code.internal_error',
  invalid_credentials: 'err.code.invalid_credentials',
  invalid_cursor: 'err.code.invalid_cursor',
  invalid_field: 'err.code.invalid_field',
  invalid_range: 'err.code.invalid_range',
  invalid_request: 'err.code.invalid_request',
  invalid_settings: 'err.code.invalid_settings',
  invalid_timestamp: 'err.code.invalid_timestamp',
  invalid_window: 'err.code.invalid_window',
  journal_unavailable: 'err.code.journal_unavailable',
  last_admin: 'err.code.last_admin',
  length_required: 'err.code.length_required',
  logs_unavailable: 'err.code.logs_unavailable',
  method_not_allowed: 'err.code.method_not_allowed',
  missing_parameter: 'err.code.missing_parameter',
  no_footage: 'err.code.no_footage',
  no_movement: 'err.code.no_movement',
  node_conflict: 'err.code.node_conflict',
  node_error: 'err.code.node_error',
  node_in_use: 'err.code.node_in_use',
  node_timeout: 'err.code.node_timeout',
  node_unreachable: 'err.code.node_unreachable',
  node_untrusted: 'err.code.node_untrusted',
  not_acceptable: 'err.code.not_acceptable',
  not_found: 'err.code.not_found',
  not_implemented: 'err.code.not_implemented',
  not_pending: 'err.code.not_pending',
  password_change_required: 'err.code.password_change_required',
  password_too_common: 'err.code.password_too_common',
  password_too_short: 'err.code.password_too_short',
  payload_too_large: 'err.code.payload_too_large',
  preset_not_found: 'err.code.preset_not_found',
  presets_full: 'err.code.presets_full',
  presets_unsupported: 'err.code.presets_unsupported',
  probe_in_progress: 'err.code.probe_in_progress',
  ptz_busy: 'err.code.ptz_busy',
  ptz_control_expired: 'err.code.ptz_control_expired',
  ptz_control_held: 'err.code.ptz_control_held',
  ptz_control_superseded: 'err.code.ptz_control_superseded',
  ptz_unavailable: 'err.code.ptz_unavailable',
  ptz_unsupported: 'err.code.ptz_unsupported',
  range_not_satisfiable: 'err.code.range_not_satisfiable',
  recent_sign_in_required: 'err.code.recent_sign_in_required',
  registration_disabled: 'err.code.registration_disabled',
  session_exists: 'err.code.session_exists',
  settings_unavailable: 'err.code.settings_unavailable',
  setup_complete: 'err.code.setup_complete',
  setup_token_invalid: 'err.code.setup_token_invalid',
  stale_generation: 'err.code.stale_generation',
  stale_ptz_command: 'err.code.stale_ptz_command',
  too_many_live_sessions: 'err.code.too_many_live_sessions',
  too_many_requests: 'err.code.too_many_requests',
  unauthorized: 'err.code.unauthorized',
  unknown_camera: 'err.code.unknown_camera',
  unknown_group: 'err.code.unknown_group',
  unknown_node: 'err.code.unknown_node',
  unknown_palette: 'err.code.unknown_palette',
  unsupported_action: 'err.code.unsupported_action',
  unsupported_role: 'err.code.unsupported_role',
  user_name_taken: 'err.code.user_name_taken',
  user_pending: 'err.code.user_pending',
  web_not_built: 'err.code.web_not_built',
  window_too_large: 'err.code.window_too_large',
  zoom_unsupported: 'err.code.zoom_unsupported',
} as const satisfies Record<string, MessageKey>;

/** Translated wording for a hub code, or undefined when the code has none of its own. */
export function describeHubCode(code: string | undefined): string | undefined {
  if (code === undefined || !Object.hasOwn(CODE_KEYS, code)) return undefined;
  return t(CODE_KEYS[code as keyof typeof CODE_KEYS]);
}

/**
 * The text to show for a failed hub call. A known code gets its translated wording; an unknown
 * code shows the hub's message, because only the hub knows what happened. A call that never
 * reached the hub gets the unreachable text.
 */
export function describeHubError(err: unknown): string {
  if (!(err instanceof HubError)) return t('err.unreachable');
  if (err.code === 'too_many_requests' && err.retryAfter) {
    return t('auth.err.rateLimitedFor', { seconds: err.retryAfter });
  }
  const known = describeHubCode(err.code);
  if (known !== undefined) return known;
  // The response had no body, so the client made up the code; the message is English and not from the hub.
  if (err.code.startsWith('http_')) return t('err.unexpected');
  return err.message || t('err.unexpected');
}
