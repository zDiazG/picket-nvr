import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { HubError, changePassword, forgetNotBuilt, getMe, getSetupState, setupAdmin, signIn, signOut } from './api/client.ts';
import type { Me, Registration, SetupAdmin } from './api/types.ts';
import { clearAudioPreference } from './lib/audio.ts';
import { clearMotionTest } from './lib/motion.ts';
import { clearLiveSessionCache } from './lib/liveSessionCache.ts';
import { describeHubError } from './lib/errors.ts';

export type AuthState =
  | { status: 'loading' }
  | { status: 'setup' }
  /** `registration` says whether the sign-in page offers sign-up. */
  | { status: 'signed-out'; registration: Registration }
  /** Signed in, but the hub wants a second step (TOTP or a new password) first. */
  | { status: 'pending'; me: Me }
  | { status: 'ready'; me: Me }
  | { status: 'error'; message: string };

interface AuthApi {
  state: AuthState;
  refresh: () => Promise<void>;
  signIn: (userName: string, password: string) => Promise<void>;
  setupAdmin: (body: SetupAdmin) => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const Ctx = createContext<AuthApi | null>(null);

function fromMe(me: Me): AuthState {
  return me.session.state === 'active' ? { status: 'ready', me } : { status: 'pending', me };
}

async function signedOut(signal?: AbortSignal): Promise<AuthState> {
  try {
    const s = await getSetupState(signal);
    return s.setup_required ? { status: 'setup' } : { status: 'signed-out', registration: s.registration };
  } catch {
    // An older hub without /setup/state: offer sign-in only.
    return { status: 'signed-out', registration: 'disabled' };
  }
}

/** Works out where the page starts: signed in, first run, or signed out. */
export async function resolveAuth(signal?: AbortSignal): Promise<AuthState> {
  try {
    return fromMe(await getMe(signal));
  } catch (err) {
    if (!(err instanceof HubError) || err.status !== 401) {
      return { status: 'error', message: describeHubError(err) };
    }
    // A login session owns its sound preference, animation test and live-view sessions.
    clearAudioPreference();
    clearMotionTest();
    clearLiveSessionCache();
  }
  return signedOut(signal);
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: 'loading' });

  const refresh = useCallback(async () => {
    setState(await resolveAuth());
  }, []);

  useEffect(() => {
    const ctl = new AbortController();
    void resolveAuth(ctl.signal).then((s) => {
      if (!ctl.signal.aborted) setState(s);
    });
    return () => ctl.abort();
  }, []);

  const api = useMemo<AuthApi>(
    () => ({
      state,
      refresh,
      signIn: async (userName, password) => {
        clearAudioPreference();
        await signIn(userName, password);
        setState(fromMe(await getMe()));
      },
      setupAdmin: async (body) => {
        // The hub signs the new admin in, as sign-in does.
        clearAudioPreference();
        await setupAdmin(body);
        setState(fromMe(await getMe()));
      },
      changePassword: async (currentPassword, newPassword) => {
        await changePassword(currentPassword, newPassword);
        setState(fromMe(await getMe()));
      },
      signOut: async () => {
        forgetNotBuilt();
        clearAudioPreference();
        clearMotionTest();
        clearLiveSessionCache();
        try {
          await signOut();
        } catch {
          // The session then ends by idle timeout on the hub; this browser forgets it now.
        }
        setState(await signedOut());
      },
    }),
    [state, refresh],
  );

  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthApi {
  const v = useContext(Ctx);
  if (!v) throw new Error('useAuth outside AuthProvider');
  return v;
}

/** The signed-in user's id, or '' when nobody is signed in or no provider is above (a pad rendered on its own). */
export function useSignedInUserId(): string {
  const v = useContext(Ctx);
  return v?.state.status === 'ready' ? v.state.me.id : '';
}
