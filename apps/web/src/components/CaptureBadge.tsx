import type { Camera } from '../api/types.ts';
import { useT } from '../i18n/index.ts';
import { CAPTURE, labelFor } from '../i18n/labels.ts';

export function CaptureBadge({ camera }: { camera: Camera }) {
  const { capture, stale, node_reachable } = camera.state;
  const ok = capture === 'capturing' && node_reachable && !stale;
  const t = useT();
  const text = !node_reachable ? t('state.offline') : stale ? t('state.stale') : labelFor(t, CAPTURE, capture);
  return (
    <span className={`inline-flex items-center gap-1 text-xs ${ok ? 'text-ok' : 'text-danger'}`}>
      <span aria-hidden="true" className={`h-2 w-2 rounded-full ${ok ? 'bg-ok' : 'bg-danger'}`} />
      {text}
    </span>
  );
}
