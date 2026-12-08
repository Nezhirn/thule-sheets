import clsx from 'clsx';
import { Loader2, RotateCw, TriangleAlert, X } from 'lucide-react';
import { Dialog as RDialog, DropdownMenu, Tooltip as RTooltip } from 'radix-ui';
import {
  createContext,
  forwardRef,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
} from 'react';

export { clsx as cx };

type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger';

const buttonVariants: Record<ButtonVariant, string> = {
  primary:
    'bg-gradient-to-b from-[#9b6dff] to-accent-strong text-white shadow-[0_8px_24px_-10px_rgba(139,92,246,0.9)] hover:brightness-110',
  secondary: 'bg-raised text-fg hairline hover:bg-hover',
  ghost: 'text-fg-muted hover:bg-hover hover:text-fg',
  danger: 'bg-bad/15 text-bad hover:bg-bad/25',
};

export const Button = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & {
    variant?: ButtonVariant;
    size?: 'sm' | 'md' | 'lg';
    loading?: boolean;
    icon?: ReactNode;
  }
>(function Button(
  { variant = 'secondary', size = 'md', loading, icon, className, children, disabled, ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={clsx(
        'inline-flex select-none items-center justify-center gap-2 rounded-[10px] font-medium transition disabled:pointer-events-none disabled:opacity-50',
        size === 'sm' && 'h-8 px-3 text-[13px]',
        size === 'md' && 'h-9 px-4 text-sm',
        size === 'lg' && 'h-11 px-5 text-[15px]',
        buttonVariants[variant],
        className,
      )}
      {...props}
    >
      {loading ? <Loader2 className="size-4 animate-spin" /> : icon}
      {children}
    </button>
  );
});

export const IconButton = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { active?: boolean; label: string }
>(function IconButton({ active, label, className, children, ...props }, ref) {
  return (
    <Tooltip label={label}>
      <button
        ref={ref}
        aria-label={label}
        aria-pressed={active}
        className={clsx(
          'inline-flex h-8 min-w-8 items-center justify-center gap-1 rounded-lg px-1.5 text-fg-muted transition hover:bg-hover hover:text-fg disabled:pointer-events-none disabled:opacity-40',
          active && 'bg-accent-soft text-fg',
          className,
        )}
        {...props}
      >
        {children}
      </button>
    </Tooltip>
  );
});

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(
  function Input({ className, ...props }, ref) {
    return (
      <input
        ref={ref}
        className={clsx(
          'h-9 w-full rounded-[10px] bg-app/60 px-3 text-sm text-fg placeholder:text-fg-subtle hairline outline-none transition focus:border-accent/60 focus:ring-2 focus:ring-accent/25',
          className,
        )}
        {...props}
      />
    );
  },
);

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement>>(
  function Select({ className, children, ...props }, ref) {
    return (
      <select
        ref={ref}
        className={clsx(
          'h-9 rounded-[10px] bg-app/60 px-2.5 text-sm text-fg hairline outline-none focus:border-accent/60',
          className,
        )}
        {...props}
      >
        {children}
      </select>
    );
  },
);

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-[12px] font-medium text-fg-muted">{label}</span>
      {children}
      {hint && <span className="text-[12px] text-fg-subtle">{hint}</span>}
    </label>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <Loader2 className={clsx('size-4 animate-spin text-fg-muted', className)} />;
}

export function Tooltip({
  label,
  children,
  side,
  delay = 450,
}: {
  label: ReactNode;
  children: ReactNode;
  side?: 'top' | 'right' | 'bottom' | 'left';
  delay?: number;
}) {
  return (
    <RTooltip.Root delayDuration={delay}>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          side={side}
          sideOffset={6}
          className="z-50 rounded-md bg-[#2a2a36] px-2 py-1 text-[12px] text-fg shadow-lg hairline"
        >
          {label}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  );
}

export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  width = 460,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  const hasBody = children !== undefined && children !== null && children !== false;
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-40 bg-black/50 backdrop-blur-[2px]" />
        <RDialog.Content
          style={{ width }}
          // A column: the header and footer keep their size and only the body scrolls, so the
          // buttons stay on screen however tall the description and the window are.
          className="window fixed left-1/2 top-[14vh] z-50 flex max-h-[calc(86dvh-16px)] max-w-[calc(100vw-32px)] -translate-x-1/2 flex-col overflow-hidden outline-none"
        >
          <div className={clsx('flex shrink-0 items-start justify-between gap-4 px-6 pt-5', !hasBody && 'pb-5')}>
            <div>
              <RDialog.Title className="text-[15px] font-semibold">{title}</RDialog.Title>
              {description ? (
                <RDialog.Description className="mt-1 text-[13px] text-fg-muted">{description}</RDialog.Description>
              ) : (
                <RDialog.Description className="sr-only">{title}</RDialog.Description>
              )}
            </div>
            <RDialog.Close className="rounded-md p-1 text-fg-subtle hover:bg-hover hover:text-fg" aria-label="Закрыть">
              <X className="size-4" />
            </RDialog.Close>
          </div>
          {hasBody && <div className="min-h-0 flex-1 overflow-auto px-6 py-4">{children}</div>}
          {footer && <div className="flex shrink-0 justify-end gap-2 border-t border-line px-6 py-3.5">{footer}</div>}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

export const Menu = DropdownMenu.Root;
export const MenuTrigger = DropdownMenu.Trigger;

export function MenuContent({
  children,
  align = 'start',
  side,
}: {
  children: ReactNode;
  align?: 'start' | 'end';
  side?: 'top' | 'right' | 'bottom' | 'left';
}) {
  return (
    <DropdownMenu.Portal>
      <DropdownMenu.Content
        align={align}
        side={side}
        sideOffset={6}
        collisionPadding={8}
        className="glass z-50 max-h-[var(--radix-dropdown-menu-content-available-height)] min-w-[220px] !bg-[rgb(26_26_34/0.97)] overflow-y-auto rounded-xl p-1.5 text-[13px] shadow-2xl hairline"
      >
        {children}
      </DropdownMenu.Content>
    </DropdownMenu.Portal>
  );
}

export function MenuItem({
  children,
  onSelect,
  icon,
  shortcut,
  disabled,
  danger,
}: {
  children: ReactNode;
  onSelect?: () => void;
  icon?: ReactNode;
  shortcut?: string;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <DropdownMenu.Item
      disabled={disabled}
      onSelect={onSelect}
      className={clsx(
        'flex h-8 cursor-default items-center gap-2.5 rounded-lg px-2.5 outline-none data-[disabled]:opacity-40 data-[highlighted]:bg-accent data-[highlighted]:text-white',
        danger ? 'text-bad' : 'text-fg',
      )}
    >
      <span className="flex size-4 items-center justify-center opacity-80">{icon}</span>
      <span className="flex-1">{children}</span>
      {shortcut && <span className="text-[12px] opacity-50">{shortcut}</span>}
    </DropdownMenu.Item>
  );
}

export function MenuSeparator() {
  return <DropdownMenu.Separator className="my-1 h-px bg-line" />;
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return <DropdownMenu.Label className="px-2.5 pb-1 pt-1.5 text-[11px] uppercase tracking-wider text-fg-subtle">{children}</DropdownMenu.Label>;
}

export function Avatar({ name, color, size = 28 }: { name: string; color?: string; size?: number }) {
  const initials = name
    .split(/\s+/)
    .map((part) => part[0])
    .join('')
    .slice(0, 2)
    .toUpperCase();
  return (
    <span
      title={name}
      style={{ width: size, height: size, background: color ?? '#8b5cf6', fontSize: size * 0.38 }}
      className="inline-flex shrink-0 items-center justify-center rounded-full font-semibold text-white ring-2 ring-panel"
    >
      {initials || '?'}
    </span>
  );
}

// ---------------------------------------------------------------- error state

/** A failed load: says what failed and offers to try again, instead of an empty screen. */
export function ErrorState({
  title,
  error,
  onRetry,
  retrying,
  action,
}: {
  title: string;
  error?: unknown;
  onRetry?: () => void;
  retrying?: boolean;
  action?: ReactNode;
}) {
  const message = error instanceof Error ? error.message : typeof error === 'string' ? error : null;
  return (
    <div role="alert" className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
      <div className="flex size-11 items-center justify-center rounded-2xl bg-bad/10 text-bad">
        <TriangleAlert className="size-5" strokeWidth={1.75} />
      </div>
      <p className="text-[15px] font-medium">{title}</p>
      {message && <p className="max-w-md text-[13px] text-fg-muted">{message}</p>}
      <div className="mt-1 flex gap-2">
        {onRetry && (
          <Button icon={<RotateCw className="size-4" />} loading={retrying} onClick={onRetry}>
            Повторить
          </Button>
        )}
        {action}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- toasts

interface Toast {
  id: number;
  text: string;
  tone: 'info' | 'error' | 'success';
}

/** Errors stay long enough to be read in full; hovering a toast keeps it on screen. */
const TOAST_MS: Record<Toast['tone'], number> = { info: 4500, success: 4500, error: 12000 };
const MAX_TOASTS = 4;

const ToastContext = createContext<(text: string, tone?: Toast['tone']) => void>(() => undefined);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const list = useRef<Toast[]>([]);
  const timers = useRef(new Map<number, number>());
  const nextId = useRef(1);

  const update = useCallback((next: Toast[]) => {
    for (const [id, timer] of timers.current) {
      if (!next.some((t) => t.id === id)) {
        window.clearTimeout(timer);
        timers.current.delete(id);
      }
    }
    list.current = next;
    setToasts(next);
  }, []);
  const dismiss = useCallback((id: number) => update(list.current.filter((t) => t.id !== id)), [update]);
  const pause = useCallback((id: number) => {
    window.clearTimeout(timers.current.get(id));
    timers.current.delete(id);
  }, []);
  const schedule = useCallback(
    (toast: Toast) => {
      pause(toast.id);
      timers.current.set(toast.id, window.setTimeout(() => dismiss(toast.id), TOAST_MS[toast.tone]));
    },
    [dismiss, pause],
  );
  const push = useCallback(
    (text: string, tone: Toast['tone'] = 'info') => {
      // The same message again (a retried action failing twice) restarts its timer instead of stacking.
      const same = list.current.find((t) => t.text === text && t.tone === tone);
      if (same) {
        schedule(same);
        return;
      }
      const toast = { id: nextId.current++, text, tone };
      update([...list.current.slice(-(MAX_TOASTS - 1)), toast]);
      schedule(toast);
    },
    [schedule, update],
  );
  useEffect(() => {
    const pending = timers.current;
    return () => pending.forEach((timer) => window.clearTimeout(timer));
  }, []);

  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="pointer-events-none fixed bottom-5 right-5 z-[60] flex flex-col gap-2">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.tone === 'error' ? 'alert' : 'status'}
            onMouseEnter={() => pause(toast.id)}
            onMouseLeave={() => schedule(toast)}
            className={clsx(
              'glass pointer-events-auto flex max-w-sm items-start gap-2 rounded-xl py-3 pl-4 pr-2 text-[13px] shadow-2xl hairline',
              toast.tone === 'error' && 'text-bad',
              toast.tone === 'success' && 'text-ok',
            )}
          >
            <span className="min-w-0 flex-1 break-words">{toast.text}</span>
            <button
              type="button"
              aria-label="Закрыть уведомление"
              onClick={() => dismiss(toast.id)}
              className="-my-0.5 shrink-0 rounded-md p-0.5 text-fg-subtle hover:bg-hover hover:text-fg"
            >
              <X className="size-3.5" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}

// ---------------------------------------------------------------- confirm

export interface ConfirmOptions {
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  /** Red confirm button for destructive actions (the default). */
  danger?: boolean;
  /**
   * Runs on confirm while the dialog shows a spinner. If it throws, the dialog stays open
   * with the message, so the user can retry or cancel.
   */
  action?: () => Promise<unknown>;
}

const ConfirmContext = createContext<(options: ConfirmOptions) => Promise<boolean>>(() => Promise.resolve(false));

interface ConfirmRequest {
  options: ConfirmOptions;
  resolve: (confirmed: boolean) => void;
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<ConfirmRequest | null>(null);
  const current = useRef<ConfirmRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const finish = useCallback((confirmed: boolean) => {
    current.current?.resolve(confirmed);
    current.current = null;
    setRequest(null);
  }, []);
  const confirm = useCallback(
    (options: ConfirmOptions) =>
      new Promise<boolean>((resolve) => {
        current.current?.resolve(false);
        current.current = { options, resolve };
        setError(null);
        setRequest(current.current);
      }),
    [],
  );

  async function accept() {
    const action = request?.options.action;
    if (!action) return finish(true);
    setBusy(true);
    setError(null);
    try {
      await action();
      finish(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const options = request?.options;
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Dialog
        open={request !== null}
        onOpenChange={(open) => !open && !busy && finish(false)}
        title={options?.title ?? ''}
        description={options?.description}
        width={420}
        footer={
          <>
            <Button variant="ghost" disabled={busy} onClick={() => finish(false)}>
              Отмена
            </Button>
            <Button
              variant={options?.danger === false ? 'primary' : 'danger'}
              loading={busy}
              onClick={() => void accept()}
            >
              {options?.confirmLabel ?? 'Удалить'}
            </Button>
          </>
        }
      >
        {error && (
          <p role="alert" className="text-[13px] text-bad">
            {error}
          </p>
        )}
      </Dialog>
    </ConfirmContext.Provider>
  );
}

/** Promise-based replacement for window.confirm, styled like the rest of the app. */
export function useConfirm() {
  return useContext(ConfirmContext);
}
