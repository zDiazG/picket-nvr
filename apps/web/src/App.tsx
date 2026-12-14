import { lazy, Suspense } from 'react';
import { HashRouter, Navigate, Route, Routes } from 'react-router-dom';
import { useAuth } from './auth.tsx';
import { Shell } from './components/Shell.tsx';
import { Guard } from './components/Guard.tsx';
import { LivePage } from './pages/LivePage.tsx';
import { NotFoundPage } from './pages/NotFoundPage.tsx';
import { SetupPage } from './pages/SetupPage.tsx';
import { SignInPage } from './pages/SignInPage.tsx';
import { ChangePasswordPage } from './pages/ChangePasswordPage.tsx';
import { ReauthDialog } from './components/ReauthDialog.tsx';
import { AppearanceProvider } from './appearance/provider.tsx';
import { MotionProvider } from './motion.tsx';
import { NotifyProvider } from './notify.tsx';
import { useT } from './i18n/index.ts';

// Every route except the landing page (and the sign-in screen) loads on first visit.
const AddCameraPage = lazy(() => import('./pages/AddCameraPage.tsx').then((m) => ({ default: m.AddCameraPage })));
const CameraRoute = lazy(() => import('./pages/CameraPage.tsx').then((m) => ({ default: m.CameraRoute })));
const MediaPage = lazy(() => import('./pages/MediaPage.tsx').then((m) => ({ default: m.MediaPage })));
const CamerasPage = lazy(() => import('./pages/CamerasPage.tsx').then((m) => ({ default: m.CamerasPage })));
const CameraDetailRoute = lazy(() => import('./pages/CamerasPage.tsx').then((m) => ({ default: m.CameraDetailRoute })));
const ImportCamerasPage = lazy(() => import('./pages/ImportCamerasPage.tsx').then((m) => ({ default: m.ImportCamerasPage })));
const EventsPage = lazy(() => import('./pages/EventsPage.tsx').then((m) => ({ default: m.EventsPage })));
const ExportsPage = lazy(() => import('./pages/ExportsPage.tsx').then((m) => ({ default: m.ExportsPage })));
const SettingsPage = lazy(() => import('./pages/SettingsPage.tsx').then((m) => ({ default: m.SettingsPage })));
const SystemPage = lazy(() => import('./pages/SystemPage.tsx').then((m) => ({ default: m.SystemPage })));
const UsersPage = lazy(() => import('./pages/UsersPage.tsx').then((m) => ({ default: m.UsersPage })));

const STAFF = ['admin', 'operator'] as const;
const ADMIN = ['admin'] as const;

function Centered({ children }: { children: React.ReactNode }) {
  return <div className="flex min-h-screen items-center justify-center p-6 text-center text-muted">{children}</div>;
}

export function App() {
  return (
    <AppearanceProvider>
      <MotionProvider>
        <Screens />
      </MotionProvider>
    </AppearanceProvider>
  );
}

function Screens() {
  const t = useT();
  const { state, signOut, refresh } = useAuth();

  switch (state.status) {
    case 'loading':
      return <Centered>{t('common.loading')}</Centered>;
    case 'error':
      return (
        <Centered>
          <div className="space-y-3">
            <p role="alert" className="text-danger">{state.message}</p>
            <button type="button" className="btn" onClick={() => void refresh()}>{t('common.tryAgain')}</button>
          </div>
        </Centered>
      );
    case 'setup':
      return <SetupPage />;
    case 'signed-out':
      return <SignInPage registration={state.registration} />;
    case 'pending':
      if (state.me.session.state === 'password_change_required') return <ChangePasswordPage />;
      return (
        <Centered>
          <div className="space-y-3">
            <p>{t('app.oneTimeCode')}</p>
            <button type="button" className="btn" onClick={() => void signOut()}>{t('common.signOut')}</button>
          </div>
        </Centered>
      );
    case 'ready':
      return (
        <HashRouter>
          <NotifyProvider>
          <Shell>
            <Suspense fallback={<p className="text-muted">{t('common.loading')}</p>}>
            <Routes>
              <Route path="/" element={<LivePage />} />
              {/* Recordings moved under Live: the old entry point redirects, replacing its history entry. */}
              <Route path="/recordings" element={<Navigate to="/" replace />} />
              <Route path="/recordings/*" element={<Navigate to="/" replace />} />
              <Route path="/camera/:id" element={<CameraRoute />} />
              <Route path="/media" element={<MediaPage />} />
              <Route path="/events" element={<EventsPage />} />
              <Route path="/exports" element={<ExportsPage />} />
              <Route path="/cameras" element={<Guard access={STAFF}><CamerasPage /></Guard>} />
              <Route path="/cameras/new" element={<Guard access={ADMIN}><AddCameraPage /></Guard>} />
              <Route path="/cameras/import" element={<Guard access={ADMIN}><ImportCamerasPage /></Guard>} />
              <Route path="/cameras/:id" element={<Guard access={STAFF}><CameraDetailRoute /></Guard>} />
              <Route path="/users" element={<Guard access={ADMIN}><UsersPage /></Guard>} />
              <Route path="/settings/*" element={<SettingsPage />} />
              <Route path="/system" element={<Guard access={STAFF}><SystemPage /></Guard>} />
              <Route path="*" element={<NotFoundPage />} />
            </Routes>
            </Suspense>
          </Shell>
          </NotifyProvider>
          <ReauthDialog />
        </HashRouter>
      );
  }
}
