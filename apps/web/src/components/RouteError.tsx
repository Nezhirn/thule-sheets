import { Home, RotateCw, TriangleAlert } from 'lucide-react';
import { isRouteErrorResponse, useRouteError } from 'react-router';

import { Button } from './ui';

/** A lazily loaded page whose file is gone: the app was updated while this tab was open. */
function isStaleBundle(error: unknown): boolean {
  const text = error instanceof Error ? `${error.name} ${error.message}` : String(error);
  return /dynamically imported module|Importing a module script failed|error loading dynamically imported module|Unable to preload CSS|ChunkLoadError/i.test(text);
}

/** Replaces react-router's developer screen for errors thrown while rendering a page. */
export function RouteError({ fullscreen = false }: { fullscreen?: boolean }) {
  const error = useRouteError();
  const stale = isStaleBundle(error);
  const notFound = isRouteErrorResponse(error) && error.status === 404;
  const title = stale ? 'Вышла новая версия приложения' : notFound ? 'Страница не найдена' : 'Что-то пошло не так';
  const text = stale
    ? 'Обновите страницу, чтобы загрузить её.'
    : notFound
      ? 'Проверьте адрес или вернитесь на главную.'
      : 'Страница не смогла отобразиться. Обновите её; если ошибка повторится, сообщите нам, что вы делали перед этим.';

  const content = (
    <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
      <div className="flex size-11 items-center justify-center rounded-2xl bg-bad/10 text-bad">
        <TriangleAlert className="size-5" strokeWidth={1.75} />
      </div>
      <p className="text-[15px] font-medium">{title}</p>
      <p className="max-w-md text-[13px] text-fg-muted">{text}</p>
      <div className="mt-1 flex gap-2">
        <Button variant="primary" icon={<RotateCw className="size-4" />} onClick={() => window.location.reload()}>
          Обновить страницу
        </Button>
        <Button icon={<Home className="size-4" />} onClick={() => window.location.assign('/')}>
          На главную
        </Button>
      </div>
    </div>
  );
  if (fullscreen) {
    return (
      <div className="relative z-10 flex h-full p-2">
        <main className="window flex flex-1">{content}</main>
      </div>
    );
  }
  return <main className="window relative z-10 flex min-w-0 flex-1">{content}</main>;
}
