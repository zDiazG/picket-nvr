import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../api/client.ts';
import { en } from '../i18n/en.ts';
import { setLocale, type MessageKey } from '../i18n/index.ts';
import { ptBR } from '../i18n/pt-BR.ts';
import { describeNodeResult } from './camera-admin.ts';
import { describeHubCode, describeHubError } from './errors.ts';

/** Every error code the hub sends (apps/hub/src). Each must have wording in both catalogs. */
const HUB_CODES = [
  'appearance_locked', 'camera_configured', 'camera_exists', 'camera_offline', 'capture_duration_out_of_range',
  'capture_grant_required', 'capture_not_active', 'capture_source_unavailable', 'channel_unavailable',
  'codec_unsupported', 'contrast_too_low', 'csrf_failed', 'email_taken', 'error', 'export_quota_exceeded',
  'footage_removal_unsupported', 'forbidden', 'gone', 'internal_error', 'invalid_credentials', 'invalid_cursor',
  'invalid_field', 'invalid_range', 'invalid_request', 'invalid_settings', 'invalid_timestamp', 'invalid_window',
  'journal_unavailable', 'last_admin', 'length_required', 'logs_unavailable', 'method_not_allowed',
  'missing_parameter', 'no_footage', 'no_movement', 'node_conflict', 'node_error', 'node_in_use', 'node_timeout',
  'node_unreachable', 'node_untrusted', 'not_acceptable', 'not_found', 'not_implemented', 'not_pending',
  'password_change_required', 'password_too_common', 'password_too_short', 'payload_too_large', 'preset_not_found',
  'presets_full', 'presets_unsupported', 'probe_in_progress', 'ptz_busy', 'ptz_control_expired', 'ptz_control_held',
  'ptz_control_superseded', 'ptz_unavailable', 'ptz_unsupported', 'range_not_satisfiable', 'recent_sign_in_required',
  'registration_disabled', 'session_exists', 'settings_unavailable', 'setup_complete', 'setup_token_invalid',
  'stale_generation', 'stale_ptz_command', 'too_many_live_sessions', 'too_many_requests', 'unauthorized',
  'unknown_camera', 'unknown_group', 'unknown_node', 'unknown_palette', 'unsupported_action', 'unsupported_role',
  'user_name_taken', 'user_pending', 'web_not_built', 'window_too_large', 'zoom_unsupported',
];

const hubError = (status: number, code: string, message = 'the hub message', retryAfter: number | null = null) =>
  new HubError(status, { code, message, request_id: 'req-1' }, retryAfter);

afterEach(() => setLocale('en'));

describe('describeHubError', () => {
  it('translates a known code into English', () => {
    expect(describeHubError(hubError(409, 'camera_exists'))).toBe('A camera with this ID already exists. Choose another ID.');
  });

  it('translates a known code into Brazilian Portuguese', () => {
    setLocale('pt-BR');
    expect(describeHubError(hubError(409, 'camera_exists'))).toBe('Já existe uma câmera com este ID. Escolha outro ID.');
  });

  it('shows the hub message for a code with no wording of its own', () => {
    setLocale('pt-BR');
    expect(describeHubError(hubError(400, 'brand_new_code', 'the hub says what happened'))).toBe('the hub says what happened');
  });

  it('shows the unreachable text when the call never reached the hub', () => {
    expect(describeHubError(new TypeError('Failed to fetch'))).toBe('The hub cannot be reached.');
    setLocale('pt-BR');
    expect(describeHubError(new TypeError('Failed to fetch'))).toBe('O hub não pode ser acessado.');
  });

  it('does not show English for an answer with no body', () => {
    setLocale('pt-BR');
    expect(describeHubError(new HubError(502, null))).toBe('O hub enviou uma resposta que não foi entendida. Tente de novo.');
  });

  it('gives the retry time for a rate limit that names one', () => {
    expect(describeHubError(hubError(429, 'too_many_requests', 'slow down', 30))).toBe('Too many attempts. Try again in 30 s.');
    setLocale('pt-BR');
    expect(describeHubError(hubError(429, 'too_many_requests', 'slow down', 30))).toBe('Muitas tentativas. Tente novamente em 30 s.');
  });

  it('has wording in both catalogs for every code the hub sends', () => {
    for (const code of HUB_CODES) {
      const key = `err.code.${code}` as MessageKey;
      expect(en[key], code).toBeTruthy();
      expect(ptBR[key], code).toBeTruthy();
      expect(describeHubCode(code), code).toBe(en[key]);
    }
  });
});

describe('describeNodeResult', () => {
  it('uses the wizard wording first, then the hub wording, then the node message', () => {
    expect(describeNodeResult('port_required', 'raw')).toBe(en['camera.node.portRequired']);
    expect(describeNodeResult('camera_exists', 'raw')).toBe('A camera with this ID already exists. Choose another ID.');
    expect(describeNodeResult('mystery_code', 'the node says so')).toBe('the node says so');
    expect(describeNodeResult(undefined, undefined)).toBeUndefined();
  });
});
