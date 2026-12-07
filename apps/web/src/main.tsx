import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Tooltip } from 'radix-ui';
import { lazy, StrictMode, Suspense, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, createRoutesFromElements, Navigate, Outlet, Route, RouterProvider } from 'react-router';

import { RouteError } from './components/RouteError';
import { Sidebar } from './components/Sidebar';
import { ConfirmProvider, ErrorState, Spinner, ToastProvider } from './components/ui';
import { AuthProvider, useAuth } from './lib/auth';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import './styles.css';

// Sheet canvases draw with whatever fonts are loaded at that moment: fetch the cell font early.
void document.fonts.load('13px Inter', 'AaЯя').catch(() => undefined);

// The spreadsheet engine and the data grid are large: load them only when needed.
const WorkbookPage = lazy(() => import('./pages/WorkbookPage').then((m) => ({ default: m.WorkbookPage })));
const DatabasePage = lazy(() => import('./pages/DatabasePage').then((m) => ({ default: m.DatabasePage })));

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 15_000, retry: 1 } },
});

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading, error, refresh } = useAuth();
  const [retrying, setRetrying] = useState(false);
  if (loading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner className="size-6" />
      </div>
    );
  }
  if (error) {
    // The server did not answer: that is not a reason to show the login form.
    return (
      <div className="relative z-10 flex h-full p-2">
        <main className="window flex flex-1">
          <ErrorState
            title="Не удалось связаться с сервером"
            error={error}
            retrying={retrying}
            onRetry={() => {
              setRetrying(true);
              void refresh().finally(() => setRetrying(false));
            }}
          />
        </main>
      </div>
    );
  }
  return user ? children : <Navigate to="/login" replace />;
}

function Shell() {
  return (
    <RequireAuth>
      <div className="relative flex h-full gap-2 p-2">
        <Sidebar />
        <Suspense
          fallback={
            <main className="window relative z-10 flex flex-1 items-center justify-center">
              <Spinner className="size-6" />
            </main>
          }
        >
          <Outlet />
        </Suspense>
      </div>
    </RequireAuth>
  );
}

// A data router is required for useBlocker (unsaved-changes guard in the editor).
const router = createBrowserRouter(
  createRoutesFromElements(
    <>
      <Route path="/login" element={<LoginPage />} errorElement={<RouteError fullscreen />} />
      <Route element={<Shell />} errorElement={<RouteError fullscreen />}>
        {/* Errors of a page replace only the page: the sidebar stays usable. */}
        <Route errorElement={<RouteError />}>
          <Route index element={<HomePage view="all" />} />
          <Route path="recent" element={<HomePage key="recent" view="recent" />} />
          <Route path="favorites" element={<HomePage key="favorites" view="favorites" />} />
          <Route path="shared" element={<HomePage key="shared" view="shared" />} />
          <Route path="w/:workspaceId" element={<HomePage view="all" />} />
          <Route path="book/:id" element={<WorkbookPage />} />
          <Route path="db" element={<DatabasePage />} />
          <Route path="db/:connectionId" element={<DatabasePage />} />
          <Route path="db/:connectionId/t/:schema/:table" element={<DatabasePage />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </>,
  ),
);

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <Tooltip.Provider>
        <ToastProvider>
          <ConfirmProvider>
            <AuthProvider>
              <RouterProvider router={router} />
            </AuthProvider>
          </ConfirmProvider>
        </ToastProvider>
      </Tooltip.Provider>
    </QueryClientProvider>
  </StrictMode>,
);
