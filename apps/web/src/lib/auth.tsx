import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react';

import { api, ApiError, UNAUTHORIZED_EVENT, type User } from '../api/client';
import { Button, Dialog, Field, Input, useToast } from '../components/ui';

interface AuthState {
  user: User | null;
  loading: boolean;
  /** The session could not be checked (server unreachable), as opposed to "not logged in". */
  error: Error | null;
  refresh: () => Promise<unknown>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const me = useQuery({
    queryKey: ['me'],
    queryFn: async () => {
      try {
        return await api.me();
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null;
        throw error;
      }
    },
    staleTime: Infinity,
  });
  const [expired, setExpired] = useState(false);
  const user = me.data ?? null;

  // A request answered 401 while the app thinks it is logged in: the session ran out.
  // Ask for the password in place instead of leaving the page, so unsaved edits survive.
  useEffect(() => {
    const onUnauthorized = () => {
      if (queryClient.getQueryData(['me'])) setExpired(true);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [queryClient]);

  const logout = async () => {
    setExpired(false);
    try {
      await api.logout();
    } catch {
      // Offline or the session is already gone: leave locally all the same.
    }
    queryClient.clear();
    queryClient.setQueryData(['me'], null);
  };

  const value: AuthState = {
    user,
    loading: me.isLoading,
    error: me.isError && !user ? (me.error as Error) : null,
    refresh: () => me.refetch(),
    logout,
  };
  return (
    <AuthContext.Provider value={value}>
      {children}
      {expired && user && <SessionExpiredDialog user={user} onDone={() => setExpired(false)} onLogout={logout} />}
    </AuthContext.Provider>
  );
}

function SessionExpiredDialog({ user, onDone, onLogout }: { user: User; onDone: () => void; onLogout: () => Promise<void> }) {
  const toast = useToast();
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (!password || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.login(user.email, password);
      onDone();
      toast('Вы снова вошли. Повторите последнее действие.', 'success');
    } catch (err) {
      setError(err instanceof ApiError && err.status === 401 ? 'Неверный пароль.' : (err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onDone()}
      title="Сессия истекла"
      description="Войдите снова, чтобы продолжить. Несохранённые изменения останутся на странице."
      width={400}
      footer={
        <>
          <Button variant="ghost" onClick={() => void onLogout()}>
            Выйти
          </Button>
          <Button variant="primary" loading={busy} disabled={!password} onClick={() => void submit()}>
            Войти
          </Button>
        </>
      }
    >
      <form className="flex flex-col gap-4" onSubmit={(e) => void submit(e)}>
        <Field label="Email">
          <Input value={user.email} readOnly autoComplete="username" />
        </Field>
        <Field label="Пароль">
          <Input
            autoFocus
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </Field>
        {error && <p className="text-[13px] text-bad">{error}</p>}
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error('useAuth outside AuthProvider');
  return value;
}
