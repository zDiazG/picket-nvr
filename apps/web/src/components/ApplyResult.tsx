import type { CameraApplyResult } from '../api/types.ts';
import { describeNodeResult } from '../lib/camera-admin.ts';
import { t, useT, type MessageKey } from '../i18n/index.ts';
import { NODE_ROLE, labelFor } from '../i18n/labels.ts';

type NodeResult = CameraApplyResult['nodes'][number];

const OUTCOME: Record<NodeResult['outcome'], MessageKey> = {
  accepted: 'apply.accepted',
  refused: 'apply.refused',
  unreachable: 'apply.unreachable',
};

/** True when every node accepted. The hub answers 201 then; 207 means at least one did not. */
export const isComplete = (r: CameraApplyResult) => r.status === 'complete';

/**
 * Per-node outcome of a camera change. A partial result is shown as partial: the hub does
 * not roll back a node that accepted, so the text says what state the camera is in.
 */
export function ApplyResult({ result, doing }: { result: CameraApplyResult; doing: string }) {
  const tr = useT();
  const tone = result.status === 'complete' ? 'text-ok' : 'text-danger';
  const headline =
    result.status === 'complete'
      ? t('apply.complete', { doing })
      : result.status === 'partial'
        ? t('apply.partial', { doing })
        : t('apply.none', { doing });
  return (
    <div role={result.status === 'complete' ? 'status' : 'alert'} className="stack-2">
      <p className={tone}>{headline}</p>
      <ul aria-label={tr('apply.nodesAria')} className="stack-1">
        {result.nodes.map((n) => {
          const detail = describeNodeResult(n.code, n.message);
          return (
            <li key={`${n.role}-${n.node_id}`} className="rounded-control border border-line px-2 py-1">
              <span className="font-medium">{n.node_id}</span> <span className="text-muted">({labelFor(tr, NODE_ROLE, n.role)})</span>:{' '}
              <span className={n.outcome === 'accepted' ? 'text-ok' : 'text-danger'}>{tr(OUTCOME[n.outcome])}</span>
              {n.code && <span className="text-muted"> [{n.code}]</span>}
              {detail && <span className="block text-muted">{detail}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
