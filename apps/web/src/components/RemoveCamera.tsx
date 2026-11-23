import { useRef, useState } from 'react';
import { deleteCamera } from '../api/client.ts';
import type { Camera, CameraApplyResult } from '../api/types.ts';
import { describeCameraError } from '../lib/camera-admin.ts';
import { ApplyResult } from './ApplyResult.tsx';
import { Card } from './ResourceView.tsx';

/**
 * Admin-only removal of a camera from every node. The footage already recorded is kept:
 * the request always says keep_footage=true, and the confirmation says what that means.
 */
export function RemoveCamera({ camera, onRemoved }: { camera: Camera; onRemoved: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refused, setRefused] = useState<CameraApplyResult | null>(null);
  const opener = useRef<HTMLButtonElement>(null);

  async function remove() {
    setBusy(true);
    setError(null);
    setRefused(null);
    try {
      const result = await deleteCamera(camera.id);
      if (result.status === 'complete') onRemoved();
      else setRefused(result);
    } catch (e) {
      setError(describeCameraError(e));
    } finally {
      setBusy(false);
    }
  }

  function close() {
    setAsking(false);
    setError(null);
    setRefused(null);
    // Back to the control that opened the question.
    queueMicrotask(() => opener.current?.focus());
  }

  return (
    <div className="mt-3">
      <Card title="Remove camera">
        {!asking ? (
          <div className="space-y-2">
            <p className="text-muted">Take this camera off the hub and its storage node. Recordings already made stay.</p>
            <button ref={opener} type="button" className="btn" onClick={() => setAsking(true)}>
              Remove camera...
            </button>
          </div>
        ) : (
          <div role="group" aria-labelledby="remove-title" className="space-y-3">
            <h3 id="remove-title" className="font-semibold">Remove {camera.name}?</h3>
            <ul className="list-disc space-y-1 pl-5">
              <li>The camera stops recording and its live view ends.</li>
              <li>Its access grants and settings are removed from every node.</li>
              <li><strong>Footage stays.</strong> Recordings already made remain on the storage node until retention removes them. They are not deleted now.</li>
              <li>You can add the camera again later.</li>
            </ul>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn !border-danger !text-danger" onClick={() => void remove()} disabled={busy}>
                {busy ? 'Removing' : 'Remove camera'}
              </button>
              <button type="button" className="btn" onClick={close} disabled={busy} autoFocus>
                Cancel
              </button>
            </div>
            {error && <p role="alert" className="text-danger">{error}</p>}
            {refused && (
              <>
                <ApplyResult result={refused} doing="Removing the camera" />
                <p className="text-muted">The camera is unchanged. You can try again.</p>
              </>
            )}
          </div>
        )}
      </Card>
    </div>
  );
}
