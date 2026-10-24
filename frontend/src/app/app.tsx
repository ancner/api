import { QueryClientProvider } from '@tanstack/react-query';
import { lazy, Suspense } from 'react';
import { Navigate, Route, Routes } from 'react-router';
import { ProtectedArea } from '@/features/auth/protected-area';
import { useApplication } from './context';
import { ApplicationProvider } from './provider';
import type { ApplicationSession } from './session';

const LoginPage = lazy(async () => ({
  default: (await import('@/features/auth/login-page')).LoginPage,
}));
const AccountPage = lazy(async () => ({
  default: (await import('@/features/auth/account-page')).AccountPage,
}));
const PasswordPage = lazy(async () => ({
  default: (await import('@/features/auth/password-page')).PasswordPage,
}));
const UsersPage = lazy(async () => ({
  default: (await import('@/features/identity/users-page')).UsersPage,
}));
const UserPage = lazy(async () => ({
  default: (await import('@/features/identity/user-page')).UserPage,
}));
const SessionsPage = lazy(async () => ({
  default: (await import('@/features/identity/sessions-page')).SessionsPage,
}));
const UserSessionsPage = lazy(async () => ({
  default: (await import('@/features/identity/sessions-page')).UserSessionsPage,
}));
const TokensPage = lazy(async () => ({
  default: (await import('@/features/identity/tokens-page')).TokensPage,
}));
const UserTokensPage = lazy(async () => ({
  default: (await import('@/features/identity/tokens-page')).UserTokensPage,
}));
const AuditPage = lazy(async () => ({
  default: (await import('@/features/identity/audit-page')).AuditPage,
}));
const TypesPage = lazy(async () => ({
  default: (await import('@/features/data/types-page')).TypesPage,
}));
const RecordsPage = lazy(async () => ({
  default: (await import('@/features/data/records-page')).RecordsPage,
}));
const RecordPage = lazy(async () => ({
  default: (await import('@/features/data/record-page')).RecordPage,
}));
const PublicationsPage = lazy(async () => ({
  default: (await import('@/features/claims/publications-page'))
    .PublicationsPage,
}));
const PublicationPage = lazy(async () => ({
  default: (await import('@/features/claims/publication-page')).PublicationPage,
}));
const ClaimsPage = lazy(async () => ({
  default: (await import('@/features/claims/claims-page')).ClaimsPage,
}));
const ClaimPage = lazy(async () => ({
  default: (await import('@/features/claims/claim-page')).ClaimPage,
}));

const DashboardPage = lazy(async () => ({
  default: (await import('@/features/dashboard/dashboard-page')).DashboardPage,
}));
const DevicesPage = lazy(async () => ({
  default: (await import('@/features/devices/devices-page')).DevicesPage,
}));
const DevicePage = lazy(async () => ({
  default: (await import('@/features/devices/device-page')).DevicePage,
}));
const TasksPage = lazy(async () => ({
  default: (await import('@/features/tasks/tasks-page')).TasksPage,
}));
const TaskPage = lazy(async () => ({
  default: (await import('@/features/tasks/task-page')).TaskPage,
}));

function ApplicationRoutes() {
  const { ready } = useApplication();
  if (!ready)
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p role="status" className="text-sm text-muted-foreground">
          正在恢复登录状态…
        </p>
      </main>
    );
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={<ProtectedArea />}>
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/devices" element={<DevicesPage />} />
        <Route path="/devices/:id" element={<DevicePage />} />
        <Route path="/devices/:id/tasks" element={<TasksPage />} />
        <Route path="/device-tasks/:id" element={<TaskPage />} />
        <Route path="/account" element={<AccountPage />} />
        <Route path="/password" element={<PasswordPage />} />
        <Route path="/users" element={<UsersPage />} />
        <Route path="/users/:id" element={<UserPage />} />
        <Route path="/sessions" element={<SessionsPage />} />
        <Route path="/users/:id/sessions" element={<UserSessionsPage />} />
        <Route path="/tokens" element={<TokensPage />} />
        <Route path="/users/:id/tokens" element={<UserTokensPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/data-types" element={<TypesPage />} />
        <Route path="/data" element={<RecordsPage />} />
        <Route path="/data/:id" element={<RecordPage />} />
        <Route path="/publications" element={<PublicationsPage />} />
        <Route path="/publications/:id" element={<PublicationPage />} />
        <Route path="/claims" element={<ClaimsPage />} />
        <Route path="/claims/:id" element={<ClaimPage />} />
        <Route path="*" element={<Navigate to="/dashboard" replace />} />
      </Route>
    </Routes>
  );
}

export function App({ application }: { application: ApplicationSession }) {
  return (
    <QueryClientProvider client={application.queries}>
      <ApplicationProvider application={application}>
        <Suspense
          fallback={
            <p role="status" className="p-8 text-sm text-muted-foreground">
              正在打开页面…
            </p>
          }
        >
          <ApplicationRoutes />
        </Suspense>
      </ApplicationProvider>
    </QueryClientProvider>
  );
}
