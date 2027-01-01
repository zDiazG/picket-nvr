import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { getMyNotifications, putMyNotifications } from './api/client.ts';
import type { UserNotifySettings, UserNotifySettingsWrite } from './api/types.ts';
import { useAuth } from './auth.tsx';
import { t, tp, useT } from './i18n/index.ts';
import {
  deviceState,
  enabledFor,
  readPermission,
  subscribe,
  turnOff as deviceOff,
  turnOn as deviceOn,
  type DeviceState,
  type Permission,
  type TurnOnResult,
} from './lib/notify/device.ts';
import { startEngine } from './lib/notify/engine.ts';
import { DEFAULT_CATEGORIES, wanted, type Category, type Notice } from './lib/notify/rules.ts';
import { toWrite } from './lib/notify/settings.ts';

const NOTIFY_ICON = '/brand/helm-globe/favicon-helm-globe-static.svg';
const SW_URL = '/sw.js';
const TOAST_MS = 8000;

/** The account settings as far as this browser knows them. */
export type Prefs =
  | { status: 'loading' }
  | { status: 'ready'; doc: UserNotifySettings }
  /** The hub predates notification settings: the defaults apply and cannot be changed. */
  | { status: 'unavailable' };

interface Toast {
  id: number;
  title: string;
  body: string;
  url: string;
}

interface NotifyApi {
  device: DeviceState;
  permission: Permission;
  prefs: Prefs;
  categories: Record<Category, boolean>;
  isAdmin: boolean;
  turnOn: () => Promise<TurnOnResult>;
  turnOff: () => void;
  /** Saves a full write; the answer replaces the local copy. */
  save: (doc: UserNotifySettingsWrite) => Promise<void>;
  setCategory: (key: Category, on: boolean) => Promise<void>;
  /** Shows a system notification now, whatever the page state. */
  test: () => Promise<boolean>;
}

const Ctx = createContext<NotifyApi | null>(null);


/** Registers the worker that opens the app when a notification is clicked. Needed on Android. */
async function registration(): Promise<ServiceWorkerRegistration | null> {
  if (typeof navigator === 'undefined' || !navigator.serviceWorker) return null;
  try {
    return (await navigator.serviceWorker.getRegistration(SW_URL)) ?? (await navigator.serviceWorker.register(SW_URL));
  } catch {
    return null;
  }
}

/** The hash route as a URL the worker can open in a new window. */
const appUrl = (route: string) => `/#${route}`;

/** Counts system notifications in this module, so two made in the same millisecond still differ. */
let sequence = 0;

/**
 * A browser tag no earlier notification has. A browser that gets a notification with a tag it
 * already shows replaces that one without a new popup, so a reused tag can look like nothing was
 * sent. The logical key stays in the tag so the entry is still recognisable in the system list.
 */
function browserTag(key: string): string {
  sequence += 1;
  return `picket:${key}:${Date.now().toString(36)}-${sequence.toString(36)}`;
}

/**
 * Shows one system notification. `key` is the logical key of the notice (see `Notice.tag`);
 * each call gets its own browser tag and no `renotify`, so every notification shows as new.
 */
export async function showSystem(title: string, body: string, key: string, route: string, onClick: (route: string) => void): Promise<boolean> {
  if (readPermission() !== 'granted') return false;
  const options: NotificationOptions = { body, tag: browserTag(key), icon: NOTIFY_ICON, data: { url: appUrl(route), route, key } };
  const reg = await registration();
  try {
    if (reg) {
      await reg.showNotification(title, options);
      return true;
    }
    const n = new Notification(title, options);
    n.onclick = () => {
      window.focus();
      onClick(route);
      n.close();
    };
    return true;
  } catch {
    return false;
  }
}

/**
 * Notifications for the signed-in user: the account settings from the hub, this device's
 * switch and permission, the engine that watches the hub while the switch is on, and the
 * in-page messages.
 */
export function NotifyProvider({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const me = state.status === 'ready' ? state.me : null;
  const userId = me?.id ?? null;
  const isAdmin = me?.roles.includes('admin') ?? false;
  const navigate = useNavigate();
  const [prefs, setPrefs] = useState<{ id: string; value: Prefs } | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextToast = useRef(1);
  // Outages whose notice was shown, so their recovery is shown too.
  const shownDown = useRef(new Set<string>());

  const enabled = useSyncExternalStore(subscribe, () => enabledFor(userId), () => false);
  const permission = useSyncExternalStore(subscribe, readPermission, () => 'unsupported' as Permission);
  const device = deviceState(enabled, permission);

  useEffect(() => {
    if (!userId) return;
    const ctl = new AbortController();
    getMyNotifications(ctl.signal)
      .then((doc) => !ctl.signal.aborted && setPrefs({ id: userId, value: { status: 'ready', doc } }))
      .catch(() => {
        if (ctl.signal.aborted) return;
        // 501 from an older hub, or no answer: the defaults apply and cannot be changed here.
        setPrefs({ id: userId, value: { status: 'unavailable' } });
      });
    return () => ctl.abort();
  }, [userId]);

  const current = useMemo<Prefs>(() => (prefs && prefs.id === userId ? prefs.value : { status: 'loading' }), [prefs, userId]);
  const doc = current.status === 'ready' ? current.doc : null;
  const categories = useMemo<Record<Category, boolean>>(() => ({ ...DEFAULT_CATEGORIES, ...(doc?.categories ?? {}) }), [doc]);

  // The engine reads the latest choices through a ref, so a change does not restart it.
  const live = useRef({ categories, doc, isAdmin });
  useEffect(() => {
    live.current = { categories, doc, isAdmin };
  }, [categories, doc, isAdmin]);

  const go = useCallback((route: string) => navigate(route), [navigate]);

  const toast = useCallback((title: string, body: string, url: string) => {
    const id = nextToast.current++;
    setToasts((list) => [...list.slice(-3), { id, title, body, url }]);
    setTimeout(() => setToasts((list) => list.filter((x) => x.id !== id)), TOAST_MS);
  }, []);

  const deliver = useCallback(
    (notices: Notice[]) => {
      const { categories: cats, doc: d, isAdmin: admin } = live.current;
      const chosen = wanted(notices, { categories: cats, cameraIds: d?.camera_ids ?? [], quietHours: d?.quiet_hours ?? null, isAdmin: admin }, new Date(), shownDown.current);
      for (const n of chosen) {
        const title = t(n.titleKey, n.vars);
        const body = n.count === undefined ? t(n.bodyKey, n.vars) : tp(n.bodyKey, n.count, n.vars);
        const front = document.visibilityState === 'visible' && document.hasFocus();
        if (front && (d?.browser.toast ?? true)) toast(title, body, n.url);
        else void showSystem(title, body, n.tag, n.url, go);
      }
    },
    [toast, go],
  );

  // A click on a notification shown by the worker, while a tab of the app is open.
  useEffect(() => {
    const sw = typeof navigator !== 'undefined' ? navigator.serviceWorker : undefined;
    if (!sw) return;
    const onMessage = (e: MessageEvent) => {
      const data = e.data as { type?: string; route?: string } | null;
      if (data?.type === 'picket.open' && typeof data.route === 'string' && data.route.startsWith('/')) go(data.route);
    };
    sw.addEventListener('message', onMessage);
    return () => sw.removeEventListener('message', onMessage);
  }, [go]);

  const watchCaptures = categories.capture_activity;
  useEffect(() => {
    if (device !== 'on' || !userId) return;
    void registration();
    return startEngine({
      watch: () => {
        const { categories: c, isAdmin: admin } = live.current;
        // Admin routes are read only while an admin category is on.
        return { captures: c.capture_activity, admin: admin && (c.node_health || c.account_pending) };
      },
      deliver,
    });
    // watchCaptures restarts the engine so the new category starts from a fresh baseline.
  }, [device, userId, deliver, watchCaptures]);

  const turnOn = useCallback(async () => {
    if (!userId) return 'unsupported' as const;
    const result = await deviceOn(userId);
    if (result === 'on') toast(t('notify.onTitle'), t('notify.onBody'), '/settings/notifications');
    return result;
  }, [userId, toast]);

  const turnOff = useCallback(() => {
    if (userId) deviceOff(userId);
  }, [userId]);

  const save = useCallback(
    async (write: UserNotifySettingsWrite) => {
      if (!userId) return;
      const stored = await putMyNotifications(write);
      setPrefs({ id: userId, value: { status: 'ready', doc: stored } });
    },
    [userId],
  );

  const setCategory = useCallback(
    async (key: Category, on: boolean) => {
      if (!doc) return;
      const write = toWrite(doc);
      write.categories = { [key]: on };
      await save(write);
    },
    [doc, save],
  );

  const test = useCallback(() => showSystem(t('notify.testTitle'), t('notify.testBody'), 'test', '/settings/notifications', go), [go]);

  const api = useMemo<NotifyApi>(
    () => ({ device, permission, prefs: current, categories, isAdmin, turnOn, turnOff, save, setCategory, test }),
    [device, permission, current, categories, isAdmin, turnOn, turnOff, save, setCategory, test],
  );

  return (
    <Ctx.Provider value={api}>
      {children}
      <Toasts list={toasts} dismiss={(id) => setToasts((l) => l.filter((x) => x.id !== id))} />
    </Ctx.Provider>
  );
}

function Toasts({ list, dismiss }: { list: Toast[]; dismiss: (id: number) => void }) {
  const tr = useT();
  return (
    <div aria-live="polite" aria-label={tr('notify.title')} className="pointer-events-none fixed bottom-20 right-3 z-40 flex w-80 max-w-[calc(100vw-1.5rem)] flex-col gap-2 md:bottom-3">
      {list.map((x) => (
        <div key={x.id} className="pointer-events-auto rounded-md border border-line bg-panel p-3 text-sm shadow-pop">
          <p className="font-medium">{x.title}</p>
          <p className="text-muted">{x.body}</p>
          <div className="mt-2 flex gap-2">
            <Link to={x.url} className="btn" onClick={() => dismiss(x.id)}>{tr('notify.open')}</Link>
            <button type="button" className="btn" onClick={() => dismiss(x.id)}>{tr('notify.dismiss')}</button>
          </div>
        </div>
      ))}
    </div>
  );
}

const OUTSIDE: NotifyApi = {
  device: 'off',
  permission: 'unsupported',
  prefs: { status: 'loading' },
  categories: DEFAULT_CATEGORIES,
  isAdmin: false,
  turnOn: async () => 'unsupported',
  turnOff: () => {},
  save: async () => {},
  setCategory: async () => {},
  test: async () => false,
};

export function useNotify(): NotifyApi {
  return useContext(Ctx) ?? OUTSIDE;
}
