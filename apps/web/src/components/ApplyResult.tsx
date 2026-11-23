import type { CameraApplyResult } from '../api/types.ts';
import { describeNodeCode } from '../lib/camera-admin.ts';

type NodeResult = CameraApplyResult['nodes'][number];

const OUTCOME: Record<NodeResult['outcome'], string> = {
  accepted: 'Accepted',
  refused: 'Refused',
  unreachable: 'Not reachable',
};

/** True when every node accepted. The hub answers 201 then; 207 means at least one did not. */
export const isComplete = (r: CameraApplyResult) => r.status === 'complete';

/**
 * Per-node outcome of a camera change. A partial result is shown as partial: the hub does
 * not roll back a node that accepted, so the text says what state the camera is in.
 */
export function ApplyResult({ result, doing }: { result: CameraApplyResult; doing: string }) {
  const tone = result.status === 'complete' ? 'text-ok' : 'text-danger';
  const headline =
    result.status === 'complete'
      ? `${doing}: every node accepted.`
      : result.status === 'partial'
        ? `${doing}: only some nodes accepted. The ones that did were not rolled back.`
        : `${doing}: no node accepted it.`;
  return (
    <div role={result.status === 'complete' ? 'status' : 'alert'} className="space-y-2">
      <p className={tone}>{headline}</p>
      <ul aria-label="Node results" className="space-y-1">
        {result.nodes.map((n) => {
          const detail = describeNodeCode(n.code) ?? n.message;
          return (
            <li key={`${n.role}-${n.node_id}`} className="rounded border border-line px-2 py-1">
              <span className="font-medium">{n.node_id}</span> <span className="text-muted">({n.role})</span>:{' '}
              <span className={n.outcome === 'accepted' ? 'text-ok' : 'text-danger'}>{OUTCOME[n.outcome]}</span>
              {n.code && <span className="text-muted"> [{n.code}]</span>}
              {detail && <span className="block text-muted">{detail}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
