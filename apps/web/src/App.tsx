import { HashRouter, Route, Routes } from 'react-router-dom';
import { useAuth } from './auth.tsx';
import { Shell } from './components/Shell.tsx';
import { Guard } from './components/Guard.tsx';
import { AddCameraPage } from './pages/AddCameraPage.tsx';
import { CameraRoute } from './pages/CameraPage.tsx';
import { MediaPage } from './pages/MediaPage.tsx';
import { CameraDetailRoute, CamerasPage } from './pages/CamerasPage.tsx';
import { ImportCamerasPage } from './pages/ImportCamerasPage.tsx';
import { EventsPage } from './pages/EventsPage.tsx';
import { ExportsPage } from './pages/ExportsPage.tsx';
import { LivePage } from './pages/LivePage.tsx';
import { NotFoundPage } from './pages/NotFoundPage.tsx';
import { RecordingsPage } from './pages/RecordingsPage.tsx';
import { SettingsPage } from './pages/SettingsPage.tsx';
import { SystemPage } from './pages/SystemPage.tsx';
import { UsersPage } from './pages/UsersPage.tsx';
import { SetupPage } from './pages/SetupPage.tsx';
import { SignInPage } from './pages/SignInPage.tsx';
import { ChangePasswordPage } from './pages/ChangePasswordPage.tsx';
import { ReauthDialog } from './components/ReauthDialog.tsx';
import { AppearanceProvider } from './appearance/provider.tsx';
import { MotionProvider } from './motion.tsx';
import { NotifyProvider } from './notify.tsx';
import { useT } from './i18n/index.ts';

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
            <Routes>
              <Route path="/" element={<LivePage />} />
              <Route path="/recordings" element={<RecordingsPage />} />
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
          </Shell>
          </NotifyProvider>
          <ReauthDialog />
        </HashRouter>
      );
  }
}
