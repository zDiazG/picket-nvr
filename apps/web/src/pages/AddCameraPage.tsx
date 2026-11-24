import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { createCamera, discoverCamera, listCameras, listNodes, probeCamera, testCameraStream } from '../api/client.ts';
import type { CameraApplyResult, CameraConnection, CameraDiscovery, CameraProbeResult, CameraTestResult } from '../api/types.ts';
import { ApplyResult, isComplete } from '../components/ApplyResult.tsx';
import { PageTitle } from '../components/ResourceView.tsx';
import {
  ADDRESS,
  IDENTIFIER,
  PROFILE_LABEL,
  describeCameraError,
  suggestId,
  type Profile,
} from '../lib/camera-admin.ts';
import { loadAddresses, rememberAddress, type AddressEntry } from '../lib/addressHistory.ts';
import { useResource } from '../lib/resource.ts';

const STEPS = ['Name and address', 'Camera login', 'Probe and test', 'Save'] as const;

type LoginMode = 'enter' | 'reuse';

/** Outcome of one request: the value, or the words to show. */
type Attempt<T> = { status: 'busy' } | { status: 'ok'; value: T } | { status: 'error'; message: string };

/**
 * Add-camera wizard: name and address, the login, a probe and a stream test on the storage
 * node, the choice of the 24/7 profile, then save. The password lives only in this
 * component's state: it is sent with the probe, the test and the save, shown nowhere, and
 * cleared as soon as the save request has been sent, whatever the answer.
 */
export function AddCameraPage() {
  const [step, setStep] = useState(0);
  const [name, setName] = useState('');
  const [id, setId] = useState('');
  const [idEdited, setIdEdited] = useState(false);
  const [address, setAddress] = useState('');
  const [mode, setMode] = useState<LoginMode>('enter');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [reuseId, setReuseId] = useState('');
  const [nodeId, setNodeId] = useState('');
  const [profile, setProfile] = useState<Profile>('sub');
  const [probe, setProbe] = useState<Attempt<CameraProbeResult> | null>(null);
  // One result per profile: a failed main test must not block a passing sub test, and the reverse.
  const [tests, setTests] = useState<Partial<Record<Profile, Attempt<CameraTestResult>>>>({});
  const [save, setSave] = useState<Attempt<CameraApplyResult> | null>(null);
  const [discovery, setDiscovery] = useState<(Attempt<CameraDiscovery> & { host?: string }) | null>(null);
  // Addresses this browser used before, newest first. Kept in this browser only.
  const [recent, setRecent] = useState<AddressEntry[]>(() => loadAddresses());

  const cameras = useResource(listCameras);
  const nodes = useResource(listNodes);
  const existing = cameras.status === 'ready' ? cameras.data : [];
  const storageNodes = nodes.status === 'ready' ? nodes.data.nodes.filter((n) => n.role === 'storage' && n.enabled) : [];
  const chosenNode = nodeId || storageNodes[0]?.node_id || '';

  const nameOk = name.trim().length > 0 && name.trim().length <= 100;
  const idOk = IDENTIFIER.test(id);
  const addressOk = ADDRESS.test(address.trim());
  /** Find ports is offered for a valid host that has no port yet. */
  const canFindPorts = addressOk && !address.trim().includes(':');
  const step1Ok = nameOk && idOk && addressOk;
  const step2Ok = mode === 'enter' ? username.trim().length > 0 && password.length > 0 : reuseId !== '';

  /** The write-only login block. Built per request so it is never kept as a value. */
  const connection = (): CameraConnection =>
    mode === 'enter'
      ? { address: address.trim(), username: username.trim(), password }
      : { address: address.trim(), use_login_of: reuseId };

  function changeName(v: string) {
    setName(v);
    if (!idEdited) setId(suggestId(v));
  }

  function changeAddress(v: string) {
    setAddress(v);
    setDiscovery(null);
  }

  function goBack() {
    setProbe(null);
    setTests({});
    setSave(null);
    setStep(step - 1);
  }

  /** Lists the open ports of the typed host. An ONVIF port found fills the address with host:port. */
  async function runDiscover() {
    const host = address.trim();
    setDiscovery({ status: 'busy' });
    try {
      const value = await discoverCamera({ address: host });
      setDiscovery({ status: 'ok', value, host });
      if (value.onvif_port !== null) {
        const port = value.onvif_port;
        setAddress((current) => (current.trim() === host ? `${host}:${port}` : current));
      }
    } catch (e) {
      setDiscovery({ status: 'error', message: describeCameraError(e) });
    }
  }

  async function runProbe() {
    const host = address.trim();
    setProbe({ status: 'busy' });
    setTests({});
    try {
      const value = await probeCamera({ connection: connection() });
      setProbe({ status: 'ok', value });
      // A bare host was resolved to its ONVIF port by the probe: the address carries that port from now on,
      // so the stream test and the save use the port that answered.
      const found = value.discovery?.address;
      const used = found && found.includes(':') ? found : host;
      if (found && found.includes(':')) {
        setAddress((current) => (current.trim() === host ? found : current));
      }
      const next = rememberAddress(used);
      if (next) setRecent(next);
    } catch (e) {
      setProbe({ status: 'error', message: describeCameraError(e) });
    }
  }

  async function runTest() {
    const picked = profile;
    setTests((t) => ({ ...t, [picked]: { status: 'busy' } }));
    try {
      const value = await testCameraStream({ node_id: chosenNode, connection: connection(), profile: picked });
      setTests((t) => ({ ...t, [picked]: { status: 'ok', value } }));
    } catch (e) {
      setTests((t) => ({ ...t, [picked]: { status: 'error', message: describeCameraError(e) } }));
    }
  }

  async function runSave() {
    const savedAddress = address.trim();
    setSave({ status: 'busy' });
    try {
      const value = await createCamera({
        id,
        name: name.trim(),
        connection: connection(),
        storage: { node_id: chosenNode, profile },
      });
      setSave({ status: 'ok', value });
      if (value.status !== 'failed') {
        const next = rememberAddress(savedAddress);
        if (next) setRecent(next);
      }
    } catch (e) {
      setSave({ status: 'error', message: describeCameraError(e) });
    } finally {
      // The login is gone once it has been sent. A retry asks for it again.
      setPassword('');
    }
  }

  const tested = tests[profile]?.status === 'ok' && tests[profile].value.ok;
  // A save the node refused (no camera was kept) leaves the wizard open, so the address can be fixed.
  const saved = save?.status === 'ok' && save.value.status !== 'failed';

  return (
    <>
      <PageTitle
        actions={
          <>
            {step === 0 && !saved && <Link to="/cameras/import" className="btn">Import configuration</Link>}
            <Link to="/cameras" className="btn">{saved ? 'Back to cameras' : 'Cancel'}</Link>
          </>
        }
      >
        Add camera
      </PageTitle>
      <ol className="mb-4 flex flex-wrap gap-2 text-xs" aria-label="Steps">
        {STEPS.map((s, i) => (
          <li
            key={s}
            aria-current={i === step ? 'step' : undefined}
            className={`rounded-full border px-3 py-1 ${i === step ? 'border-accent text-fg' : 'border-line text-muted'}`}
          >
            {i + 1}. {s}
          </li>
        ))}
      </ol>

      <div className="max-w-xl space-y-3">
        {step === 0 && (
          <>
            <label className="block space-y-1">
              <span className="text-muted">Name</span>
              <input className="field" value={name} maxLength={100} onChange={(e) => changeName(e.target.value)} autoComplete="off" />
            </label>
            <label className="block space-y-1">
              <span className="text-muted">ID (lower case letters, digits and dashes)</span>
              <input
                className="field"
                value={id}
                maxLength={32}
                onChange={(e) => {
                  setId(e.target.value);
                  setIdEdited(true);
                }}
                autoComplete="off"
                aria-invalid={id !== '' && !idOk}
              />
            </label>
            {id !== '' && !idOk && (
              <p role="alert" className="text-danger">Start with a letter or digit; use only a-z, 0-9 and dashes, 32 characters at most.</p>
            )}
            <label className="block space-y-1">
              <span className="text-muted">Address (host or host:port)</span>
              <input
                className="field"
                value={address}
                onChange={(e) => changeAddress(e.target.value)}
                autoComplete="off"
                inputMode="url"
                aria-invalid={address !== '' && !addressOk}
              />
            </label>
            {address !== '' && !addressOk && (
              <p role="alert" className="text-danger">Use a host name or IP address, with an optional port. No scheme or path.</p>
            )}
            {recent.length > 0 && (
              <div className="space-y-1">
                <span className="text-xs text-muted">Recent addresses</span>
                <ul aria-label="Recent addresses" className="flex flex-wrap gap-2">
                  {recent.map((r) => (
                    <li key={`${r.host}:${r.port}`}>
                      <button type="button" className="btn" onClick={() => changeAddress(`${r.host}:${r.port}`)}>
                        {`${r.host}:${r.port}`}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {canFindPorts && (
              <div className="space-y-1">
                <button type="button" className="btn" disabled={discovery?.status === 'busy'} onClick={() => void runDiscover()}>
                  {discovery?.status === 'busy' ? 'Finding ports' : 'Find ports'}
                </button>
                <p className="text-xs text-muted">Checks the usual camera ports on this one host. No login is sent.</p>
              </div>
            )}
            {discovery?.status === 'error' && <p role="alert" className="text-danger">{discovery.message}</p>}
            {discovery?.status === 'ok' && discovery.host && <PortList host={discovery.host} found={discovery.value} />}
          </>
        )}

        {step === 1 && (
          <>
            <fieldset className="space-y-2">
              <legend className="mb-1 text-muted">Camera login</legend>
              <label className="flex items-center gap-2">
                <input type="radio" name="login-mode" checked={mode === 'enter'} onChange={() => setMode('enter')} />
                Enter a login for this camera
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="login-mode" checked={mode === 'reuse'} onChange={() => setMode('reuse')} />
                Use the login of another camera
              </label>
            </fieldset>
            {mode === 'enter' ? (
              <>
                <label className="block space-y-1">
                  <span className="text-muted">User name</span>
                  <input className="field" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
                </label>
                <label className="block space-y-1">
                  <span className="text-muted">Password</span>
                  <input className="field" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
                </label>
                <p className="text-xs text-muted">The hub passes the login to the storage node and does not keep it.</p>
              </>
            ) : (
              <label className="block space-y-1">
                <span className="text-muted">Camera</span>
                <select className="field" value={reuseId} onChange={(e) => setReuseId(e.target.value)}>
                  <option value="">Choose a camera</option>
                  {existing.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              </label>
            )}
          </>
        )}

        {step === 2 && (
          <CheckStep
            address={address.trim()}
            nodes={nodes.status === 'ready' ? storageNodes.map((n) => n.node_id) : null}
            nodesError={nodes.status === 'error' || nodes.status === 'forbidden' || nodes.status === 'unavailable'}
            nodeId={chosenNode}
            onNode={(v) => {
              setNodeId(v);
              setTests({});
            }}
            profile={profile}
            onProfile={(p) => setProfile(p)}
            probe={probe}
            tests={tests}
            onProbe={() => void runProbe()}
            onTest={() => void runTest()}
          />
        )}

        {step === 3 && (
          <SaveStep
            summary={[
              ['Name', name.trim()],
              ['ID', id],
              ['Address', address.trim()],
              ['Login', mode === 'enter' ? `user ${username.trim()}` : `the login of ${existing.find((c) => c.id === reuseId)?.name ?? reuseId}`],
              ['Storage node', chosenNode],
              ['24/7 profile', PROFILE_LABEL[profile]],
            ]}
            save={save}
            needsLogin={mode === 'enter' && password === ''}
          />
        )}

        {!saved && (
          <div className="flex gap-2 pt-2">
            {step > 0 && (
              <button type="button" className="btn" disabled={save?.status === 'busy'} onClick={goBack}>Back</button>
            )}
            {step < 3 && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={step === 0 ? !step1Ok : step === 1 ? !step2Ok : !tested}
                onClick={() => setStep(step + 1)}
              >
                Next
              </button>
            )}
            {step === 3 && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={save?.status === 'busy' || (mode === 'enter' && password === '')}
                onClick={() => void runSave()}
              >
                {save?.status === 'busy' ? 'Saving' : 'Save camera'}
              </button>
            )}
          </div>
        )}
        {saved && save.value.camera && (
          <p>
            <Link className="btn" to={`/cameras/${encodeURIComponent(save.value.camera.id)}`}>Open camera</Link>
          </p>
        )}
      </div>
    </>
  );
}

interface CheckProps {
  address: string;
  nodes: string[] | null;
  nodesError: boolean;
  nodeId: string;
  onNode: (id: string) => void;
  profile: Profile;
  onProfile: (p: Profile) => void;
  probe: Attempt<CameraProbeResult> | null;
  tests: Partial<Record<Profile, Attempt<CameraTestResult>>>;
  onProbe: () => void;
  onTest: () => void;
}

function CheckStep(p: CheckProps) {
  const probed = p.probe?.status === 'ok' ? p.probe.value : null;
  const test = p.tests[p.profile] ?? null;
  const other = p.profile === 'sub' ? 'main' : 'sub';
  const otherTest = p.tests[other] ?? null;
  const described = useMemo(() => {
    if (!probed) return {} as Partial<Record<Profile, string>>;
    const of = (token: string | null) => probed.profiles.find((x) => x.token === token);
    const line = (x: ReturnType<typeof of>) => (x ? `${x.width}x${x.height}, ${x.codec}${x.frame_rate ? `, ${Math.round(x.frame_rate)} fps` : ''}` : undefined);
    return { main: line(of(probed.suggested.main)), sub: line(of(probed.suggested.sub)) };
  }, [probed]);

  return (
    <div className="space-y-3">
      <p className="text-muted">Address: {p.address}</p>
      {p.nodes !== null && p.nodes.length === 0 && (
        <p role="alert" className="text-danger">No storage node is enrolled, so there is nowhere to record this camera.</p>
      )}
      {p.nodesError && <p role="alert" className="text-danger">The node list could not be read.</p>}
      {p.nodes && p.nodes.length > 1 && (
        <label className="block space-y-1">
          <span className="text-muted">Storage node</span>
          <select className="field" value={p.nodeId} onChange={(e) => p.onNode(e.target.value)}>
            {p.nodes.map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
        </label>
      )}

      <div>
        <button type="button" className="btn" disabled={p.probe?.status === 'busy'} onClick={p.onProbe}>
          {p.probe?.status === 'busy' ? 'Probing' : probed ? 'Probe again' : 'Probe camera'}
        </button>
      </div>
      {p.probe?.status === 'error' && <p role="alert" className="text-danger">{p.probe.message}</p>}
      {probed && (
        <div className="space-y-2">
          <p>
            Probed by {probed.probed_by_node_id}
            {probed.device?.manufacturer || probed.device?.model
              ? `: ${[probed.device.manufacturer, probed.device.model].filter(Boolean).join(' ')}`
              : ''}
            . {probed.profiles.length} stream(s)
            {probed.capabilities.ptz ? ', PTZ' : ''}
            {probed.capabilities.audio ? ', audio' : ''}:
          </p>
          <ul className="list-disc pl-5 text-muted">
            {probed.profiles.map((x) => (
              <li key={x.token}>{x.name}: {x.codec}, {x.width}x{x.height}</li>
            ))}
          </ul>
          <fieldset className="space-y-1">
            <legend className="mb-1 text-muted">24/7 recording profile</legend>
            {(['sub', 'main'] as const).map((k) => (
              <label key={k} className="flex items-start gap-2">
                <input type="radio" name="profile" className="mt-1" checked={p.profile === k} onChange={() => p.onProfile(k)} />
                <span>
                  {PROFILE_LABEL[k]}
                  {described[k] && <span className="block text-xs text-muted">This camera: {described[k]}</span>}
                </span>
              </label>
            ))}
          </fieldset>
          <div>
            <button type="button" className="btn" disabled={test?.status === 'busy' || !p.nodeId} onClick={p.onTest}>
              {test?.status === 'busy' ? 'Testing' : 'Test this stream'}
            </button>
          </div>
        </div>
      )}
      {test?.status === 'error' && <p role="alert" className="text-danger">{test.message}</p>}
      {test?.status === 'ok' && test.value.ok && (
        <p role="status" className="text-ok">
          The {p.profile} stream on {test.value.node_id} works: {test.value.codec} {test.value.width}x{test.value.height}
          {test.value.frame_rate ? `, ${Math.round(test.value.frame_rate)} fps` : ''} ({test.value.duration_ms} ms).
        </p>
      )}
      {test?.status === 'ok' && !test.value.ok && (
        <p role="alert" className="text-danger">
          The {p.profile} stream failed on {test.value.node_id}
          {test.value.failure ? `: ${test.value.failure.message || test.value.failure.code} [${test.value.failure.code}]` : '.'}
        </p>
      )}
      {!test && probed && (
        <p className="text-muted">Test the {p.profile} stream before continuing.</p>
      )}
      {otherTest?.status === 'ok' && !otherTest.value.ok && (
        <p className="text-xs text-muted">The {other} stream failed earlier; it does not block the {p.profile} profile.</p>
      )}
    </div>
  );
}

function PortList({ host, found }: { host: string; found: CameraDiscovery }) {
  return (
    <div className="space-y-2">
      {found.ports.length === 0 ? (
        <p className="text-muted">No known camera port answered on {host}.</p>
      ) : (
        <>
          <p className="text-muted">Open ports on {host}:</p>
          <ul aria-label="Open ports" className="list-disc pl-5">
            {found.ports.map((x) => (
              <li key={x.port}>
                {x.port} {x.protocol}, {x.function}
                {x.detail && <span className="text-muted"> ({x.detail})</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      {found.onvif_port !== null ? (
        <p role="status" className="text-ok">
          ONVIF answers on port {found.onvif_port}. The address now holds {host}:{found.onvif_port}.
        </p>
      ) : (
        <p className="text-muted">No ONVIF port was found. Enter the port the camera listens on, then probe.</p>
      )}
    </div>
  );
}

function SaveStep({ summary, save, needsLogin }: { summary: [string, string][]; save: Attempt<CameraApplyResult> | null; needsLogin: boolean }) {
  return (
    <div className="space-y-3">
      {!(save?.status === 'ok') && (
        <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
          {summary.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted">{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {save?.status === 'ok' ? (
        <ApplyResult result={save.value} doing={isComplete(save.value) ? 'Camera added' : 'Camera not fully added'} />
      ) : null}
      {save?.status === 'error' && <p role="alert" className="text-danger">{save.message}</p>}
      {needsLogin && save && save.status !== 'busy' && save.status !== 'ok' && (
        <p className="text-muted">The login was cleared after it was sent. Go back to the login step to enter it again.</p>
      )}
    </div>
  );
}
