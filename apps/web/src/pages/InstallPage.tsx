import { Check, Database, HardDrive, ServerCrash } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import { api, ApiError, type InstallStatus } from '../api/client';
import { Button, Field, Input, Spinner } from '../components/ui';

const TOKEN_KEY = 'thule.install.token';

/**
 * First-run configurator: chooses how live mode shares operations between tabs.
 * The in-process backend needs no external service but serves a single uvicorn worker;
 * Redis is required when several workers serve the same workbook.
 */
export function InstallPage() {
  const [params] = useSearchParams();
  const [token, setToken] = useState(() => params.get('token') ?? localStorage.getItem(TOKEN_KEY) ?? '');
  const [status, setStatus] = useState<InstallStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [backend, setBackend] = useState<'memory' | 'redis'>('memory');
  const [redisUrl, setRedisUrl] = useState('redis://127.0.0.1:6379/0');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tested, setTested] = useState<null | { ok: boolean; text: string }>(null);
  const [saved, setSaved] = useState<InstallStatus | null>(null);

  async function load(nextToken = token) {
    setLoading(true);
    try {
      const value = await api.installStatus(nextToken || undefined);
      setStatus(value);
      if (nextToken) localStorage.setItem(TOKEN_KEY, nextToken);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function testRedis() {
    setTested(null);
    setError(null);
    try {
      await api.testInstallRedis(redisUrl, token || undefined);
      setTested({ ok: true, text: 'Redis отвечает' });
    } catch (err) {
      setTested({ ok: false, text: (err as Error).message });
    }
  }

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const value = await api.configureInstall(
        backend,
        backend === 'redis' ? redisUrl : undefined,
        token || undefined,
      );
      setSaved(value);
      setStatus(value);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : (err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const current = saved ?? status;

  return (
    <div className="relative z-10 flex min-h-full items-center justify-center p-6">
      <div className="window flex w-[560px] flex-col gap-5 p-8">
        <div className="flex flex-col items-center gap-3 text-center">
          <div className="flex size-12 items-center justify-center rounded-2xl bg-gradient-to-br from-[#a78bfa] to-[#7c3aed] shadow-[0_10px_30px_-10px_rgba(139,92,246,0.9)]">
            <ServerCrash className="size-6 text-white" />
          </div>
          <h1 className="text-xl font-semibold">Настройка Thule Sheets</h1>
          <p className="max-w-[420px] text-[13px] text-fg-muted">
            Выберите, как live-режим передаёт правки между вкладками. Настройку можно
            изменить позже на этой же странице, если задан установочный токен.
          </p>
        </div>

        {loading && !current ? (
          <div className="flex h-24 items-center justify-center">
            <Spinner />
          </div>
        ) : current && !current.can_configure ? (
          <div className="flex flex-col gap-4">
            <p className="rounded-xl bg-white/[0.04] p-3 text-[13px] text-fg-muted">
              {current.installed
                ? 'Установка уже выполнена. Чтобы изменить настройки live-режима, введите установочный токен.'
                : 'Для первой настройки введите установочный токен сервера.'}{' '}
              Токен задаётся в <code>THULE_INSTALL_TOKEN</code>.
            </p>
            <Field label="Установочный токен">
              <Input
                type="password"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                placeholder="токен из окружения сервера"
              />
            </Field>
            <Button onClick={() => void load(token)} disabled={!token}>
              Открыть настройки
            </Button>
            <Link to="/login" className="text-center text-[13px] text-fg-muted hover:text-fg">
              Перейти ко входу
            </Link>
            {error && <p className="text-[13px] text-bad">{error}</p>}
          </div>
        ) : (
          <>
            <div className="grid gap-3">
              <button
                type="button"
                onClick={() => setBackend('memory')}
                className={`rounded-xl p-4 text-left transition hairline ${
                  backend === 'memory' ? 'bg-accent/10 ring-1 ring-accent/60' : 'bg-white/[0.02] hover:bg-hover'
                }`}
              >
                <div className="flex items-center gap-2 font-medium">
                  <HardDrive className="size-4 text-accent" />
                  Внутренний кэш
                  {backend === 'memory' && <Check className="ml-auto size-4 text-accent" />}
                </div>
                <p className="mt-1 text-[12px] text-fg-muted">
                  Без Redis: операции и ревизии живут в процессе. Подходит для одного
                  uvicorn-воркера.
                </p>
              </button>
              <button
                type="button"
                onClick={() => setBackend('redis')}
                className={`rounded-xl p-4 text-left transition hairline ${
                  backend === 'redis' ? 'bg-accent/10 ring-1 ring-accent/60' : 'bg-white/[0.02] hover:bg-hover'
                }`}
              >
                <div className="flex items-center gap-2 font-medium">
                  <Database className="size-4 text-accent" />
                  Redis
                  {backend === 'redis' && <Check className="ml-auto size-4 text-accent" />}
                </div>
                <p className="mt-1 text-[12px] text-fg-muted">
                  Нужен при нескольких воркерах или серверах: pub/sub разносит операции,
                  ревизии хранятся в Redis.
                </p>
              </button>
            </div>

            {backend === 'redis' && (
              <div className="flex flex-col gap-2">
                <Field label="Адрес Redis">
                  <Input
                    value={redisUrl}
                    onChange={(event) => {
                      setRedisUrl(event.target.value);
                      setTested(null);
                    }}
                    placeholder="redis://127.0.0.1:6379/0"
                    spellCheck={false}
                  />
                </Field>
                <div className="flex items-center gap-3">
                  <Button size="sm" onClick={() => void testRedis()}>
                    Проверить подключение
                  </Button>
                  {tested && (
                    <span className={tested.ok ? 'text-[12px] text-ok' : 'text-[12px] text-bad'}>
                      {tested.ok ? <Check className="mr-1 inline size-3.5" /> : null}
                      {tested.text}
                    </span>
                  )}
                </div>
              </div>
            )}

            {current?.installed && current.users > 0 && (
              <Field label="Установочный токен" hint="Нужен для повторной настройки">
                <Input
                  type="password"
                  value={token}
                  onChange={(event) => setToken(event.target.value)}
                />
              </Field>
            )}

            {error && <p className="text-[13px] text-bad">{error}</p>}

            <Button variant="primary" size="lg" loading={busy} onClick={() => void save()}>
              Применить настройку
            </Button>

            {saved && (
              <p className="rounded-xl bg-ok/10 p-3 text-[13px] text-ok">
                Готово: live-режим использует{' '}
                {saved.effective_backend === 'memory'
                  ? 'внутренний кэш'
                  : saved.effective_backend === 'redis'
                    ? 'Redis'
                    : 'выключенный транспорт'}
                .{' '}
                <Link to="/login" className="underline">
                  Перейти ко входу
                </Link>
              </p>
            )}

            <Link to="/login" className="text-center text-[13px] text-fg-muted hover:text-fg">
              {saved ? 'Готово' : 'Пропустить и перейти ко входу'}
            </Link>
          </>
        )}
      </div>
    </div>
  );
}