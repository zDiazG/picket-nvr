import { useRef, useState, type KeyboardEvent } from 'react';
import { CaptureBadge } from '../components/CaptureBadge.tsx';
import { PageHeader } from '../components/PageHeader.tsx';
import { PtzControl, canMove } from '../components/PtzControl.tsx';
import type { CameraPageModel } from '../hooks/useCameraPage.ts';
import { useT } from '../i18n/index.ts';
import { CameraVideoPanel } from './CameraVideoPanel.tsx';
import { ClipsPanel } from './ClipsPanel.tsx';
import { TimelinePanel } from './TimelinePanel.tsx';
import { TransportPanel } from './TransportPanel.tsx';

type Tab = 'clips' | 'ptz' | 'details';

/**
 * The workspace camera page: picture and transport at the left, a tabbed panel at the right, and the
 * timeline across both. All panels stay mounted (inactive ones are hidden), so the requests match the classic page.
 */
export function WorkspaceCameraLayout(page: CameraPageModel) {
  const tr = useT();
  const { camera, id } = page;
  const hasPtz = camera !== null && canMove(camera);
  const tabs: Tab[] = hasPtz ? ['clips', 'ptz', 'details'] : ['clips', 'details'];
  const [tab, setTab] = useState<Tab>('clips');
  const tabRefs = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({});
  const labels: Record<Tab, string> = { clips: tr('camera.tabs.clips'), ptz: tr('camera.tabs.ptz'), details: tr('camera.tabs.details') };
  const yesNo = (v: boolean | undefined) => (v ? tr('camera.details.yes') : tr('camera.details.no'));

  // Arrow keys, Home and End move between the tabs, as the ARIA tab pattern asks.
  function onTabKey(e: KeyboardEvent) {
    const i = tabs.indexOf(tab);
    let next = -1;
    if (e.key === 'ArrowRight') next = (i + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (i - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const target = tabs[next];
    if (!target) return;
    setTab(target);
    tabRefs.current[target]?.focus();
  }

  return (
    <div className="workspace-camera stack-2">
      <PageHeader breadcrumbs={[{ label: tr('nav.live'), to: '/' }]} actions={camera && <CaptureBadge camera={camera} />}>
        {camera?.name ?? id}
      </PageHeader>

      <div className="workspace-cols">
        <div className="workspace-main overflow-hidden rounded-card border border-line bg-panel">
          <CameraVideoPanel {...page} />
          <TransportPanel {...page} />
        </div>

        <aside className="workspace-side rounded-card border border-line bg-panel">
          <div role="tablist" aria-label={tr('camera.tabs.label')} className="workspace-tabs flex gap-1 border-b border-line p-1" onKeyDown={onTabKey}>
            {tabs.map((t) => (
              <button
                key={t}
                ref={(el) => {
                  tabRefs.current[t] = el;
                }}
                type="button"
                role="tab"
                id={`cam-tab-${t}`}
                aria-selected={tab === t}
                aria-controls={`cam-panel-${t}`}
                tabIndex={tab === t ? 0 : -1}
                className={`btn btn-sm ${tab === t ? 'bg-panel2 text-fg' : 'text-muted'}`}
                onClick={() => setTab(t)}
              >
                {labels[t]}
              </button>
            ))}
          </div>
          <div role="tabpanel" id="cam-panel-clips" aria-labelledby="cam-tab-clips" hidden={tab !== 'clips'} className="p-2">
            <ClipsPanel {...page} />
          </div>
          {hasPtz && camera && (
            <div role="tabpanel" id="cam-panel-ptz" aria-labelledby="cam-tab-ptz" hidden={tab !== 'ptz'} className="p-2">
              <PtzControl camera={camera} />
            </div>
          )}
          <div role="tabpanel" id="cam-panel-details" aria-labelledby="cam-tab-details" hidden={tab !== 'details'} className="p-3">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              <dt className="text-muted">{tr('camera.details.id')}</dt>
              <dd className="min-w-0 break-all">{id}</dd>
              <dt className="text-muted">{tr('camera.details.ptz')}</dt>
              <dd>{yesNo(camera?.capabilities.ptz)}</dd>
              <dt className="text-muted">{tr('camera.details.zoom')}</dt>
              <dd>{yesNo(camera?.capabilities.zoom)}</dd>
              <dt className="text-muted">{tr('camera.details.presets')}</dt>
              <dd>{yesNo(camera?.capabilities.presets)}</dd>
            </dl>
          </div>
        </aside>

        <div className="workspace-time">
          <TimelinePanel {...page} />
        </div>
      </div>
    </div>
  );
}
