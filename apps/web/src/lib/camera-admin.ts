import { HubError } from '../api/client.ts';
import type { StorageProfile } from '../api/types.ts';

/** Same pattern as CameraConnection.address in the hub contract. */
export const ADDRESS = /^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$/;
/** Same pattern as Identifier in the hub contract. */
export const IDENTIFIER = /^[a-z0-9][a-z0-9-]{0,31}$/;

/** The two 24/7 profiles. The hub also accepts primary and secondary as aliases. */
export type Profile = 'main' | 'sub';

export const PROFILE_LABEL: Record<Profile, string> = {
  sub: 'Sub, the low profile (about 360p)',
  main: 'Main, the full profile (about 1080p)',
};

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
const NODE_CODE_TEXT: Record<string, string> = {
  port_required: 'The address needs a port. Add the port the camera listens on, or use Find ports to look for it.',
  onvif_port_not_found: 'No ONVIF port answered on this address. Check the address and the camera, then try again.',
};

/** Plain words for a node's refusal code, or undefined when the code has no wording of its own. */
export function describeNodeCode(code: string | undefined): string | undefined {
  return code !== undefined ? NODE_CODE_TEXT[code] : undefined;
}

/** Plain words for the hub's camera-management refusals; the node's own message is appended when it adds detail. */
export function describeCameraError(err: unknown): string {
  if (!(err instanceof HubError)) return 'The hub cannot be reached.';
  const plain = describeNodeCode(err.code);
  if (plain !== undefined) return plain;
  switch (err.code) {
    case 'camera_exists':
      return 'A camera with this ID already exists. Choose another ID.';
    case 'unknown_node':
      return 'The hub does not know that storage node.';
    case 'node_unreachable':
      return 'The storage node cannot be reached right now. Nothing was changed.';
    case 'probe_in_progress':
      return 'This camera is already being tested. Wait a moment and try again.';
    case 'recent_sign_in_required':
      return 'Confirm your password to do this.';
    case 'too_many_requests':
      return err.retryAfter ? `Too many attempts. Try again in ${err.retryAfter} s.` : 'Too many attempts. Try again later.';
    case 'forbidden':
      return 'Only an admin may manage cameras.';
    case 'camera_configured':
    case 'defined_by_main_file':
    case 'defined_by_operator':
      return 'A configuration file defines this camera, so the interface cannot remove it. Remove it from that file instead.';
    case 'change_in_progress':
      return 'Another camera change is being applied. Try again in a moment.';
    case 'footage_removal_unsupported':
      return 'Removing footage together with a camera is not supported. The footage stays under retention.';
    case 'not_found':
      return 'The camera no longer exists. Reload the list.';
    default:
      return err.message;
  }
}
