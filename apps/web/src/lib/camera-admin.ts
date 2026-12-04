import { HubError } from '../api/client.ts';
import { t, type MessageKey } from '../i18n/index.ts';
import type { StorageProfile } from '../api/types.ts';
import { describeHubCode, describeHubError } from './errors.ts';

/** Same pattern as CameraConnection.address in the hub contract. */
export const ADDRESS = /^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$/;
/** Same pattern as Identifier in the hub contract. */
export const IDENTIFIER = /^[a-z0-9][a-z0-9-]{0,31}$/;

/** The two 24/7 profiles. The hub also accepts primary and secondary as aliases. */
export type Profile = 'main' | 'sub';


export function canonicalProfile(p: StorageProfile | undefined): Profile | null {
  if (p === 'main' || p === 'primary') return 'main';
  if (p === 'sub' || p === 'secondary') return 'sub';
  return null;
}

/** A camera ID suggested from its name: lower case, letters, digits and dashes, 32 characters at most. */
export function suggestId(name: string): string {
  const slug = name
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+/, '')
    .slice(0, 32)
    .replace(/-+$/, '');
  return slug;
}

/** Plain words for the storage node's refusal codes that the wizard can act on. */
const NODE_CODE_TEXT: Record<string, MessageKey> = {
  port_required: 'camera.node.portRequired',
  onvif_port_not_found: 'camera.node.onvifPortNotFound',
};

/** Plain words for a node's refusal code, or undefined when the code has no wording of its own. */
export function describeNodeCode(code: string | undefined): string | undefined {
  const key = code !== undefined ? NODE_CODE_TEXT[code] : undefined;
  return key === undefined ? undefined : t(key);
}

/**
 * The words for one node's result: the wizard's own wording, then the hub's wording for the code,
 * then the node's message. Only the last one is the node's English text.
 */
export function describeNodeResult(code: string | undefined, message: string | undefined): string | undefined {
  return describeNodeCode(code) ?? describeHubCode(code) ?? message;
}

/** Plain words for the hub's camera-management refusals; the node's own message is appended when it adds detail. */
export function describeCameraError(err: unknown): string {
  if (!(err instanceof HubError)) return t('camera.err.hubUnreachable');
  const plain = describeNodeCode(err.code);
  if (plain !== undefined) return plain;
  switch (err.code) {
    case 'camera_exists':
      return t('camera.err.exists');
    case 'unknown_node':
      return t('camera.err.unknownNode');
    case 'node_unreachable':
      return t('camera.err.nodeUnreachable');
    case 'probe_in_progress':
      return t('camera.err.probeInProgress');
    case 'recent_sign_in_required':
      return t('auth.err.recentSignInRequired');
    case 'too_many_requests':
      return err.retryAfter ? t('auth.err.rateLimitedFor', { seconds: err.retryAfter }) : t('auth.err.rateLimited');
    case 'forbidden':
      return t('camera.err.forbidden');
    case 'camera_configured':
    case 'defined_by_main_file':
    case 'defined_by_operator':
      return t('camera.err.defined');
    case 'change_in_progress':
      return t('camera.err.changeInProgress');
    case 'footage_removal_unsupported':
      return t('camera.err.footageRemoval');
    case 'not_found':
      return t('camera.err.notFound');
    default:
      return describeHubError(err);
  }
}
