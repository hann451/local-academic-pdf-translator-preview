import React, { useCallback, useEffect, useRef, useState } from "react";

export interface ToastEntry {
  id: number;
  message: string;
}

const DEFAULT_TOAST_DURATION_MS = 3500;
const MAX_VISIBLE_TOASTS = 3;

export function useToastQueue(durationMs: number = DEFAULT_TOAST_DURATION_MS) {
  const [toasts, setToasts] = useState<ToastEntry[]>([]);
  const nextIdRef = useRef<number>(1);
  const timersRef = useRef<Map<number, number>>(new Map());

  const dismissToast = useCallback((id: number) => {
    const timer = timersRef.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const pushToast = useCallback(
    (message: string) => {
      const id = nextIdRef.current++;
      setToasts((prev) => {
        const next = [...prev, { id, message }];
        if (next.length <= MAX_VISIBLE_TOASTS) {
          return next;
        }
        const evicted = next.slice(0, next.length - MAX_VISIBLE_TOASTS);
        for (const item of evicted) {
          const t = timersRef.current.get(item.id);
          if (t !== undefined) {
            window.clearTimeout(t);
            timersRef.current.delete(item.id);
          }
        }
        return next.slice(next.length - MAX_VISIBLE_TOASTS);
      });

      const timer = window.setTimeout(() => {
        timersRef.current.delete(id);
        setToasts((prev) => prev.filter((item) => item.id !== id));
      }, durationMs);
      timersRef.current.set(id, timer);
    },
    [durationMs]
  );

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) {
        window.clearTimeout(timer);
      }
      timers.clear();
    };
  }, []);

  return { toasts, pushToast, dismissToast };
}

interface ToastViewportProps {
  toasts: ToastEntry[];
  onDismiss: (id: number) => void;
}

export const ToastViewport: React.FC<ToastViewportProps> = ({
  toasts,
  onDismiss,
}) => {
  return (
    <div
      className="toast-viewport"
      data-testid="toast-viewport"
      role="region"
      aria-label="完了通知"
      aria-live="polite"
      aria-relevant="additions"
    >
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role="status"
          aria-atomic="true"
          data-testid="toast-item"
          className="toast-item"
        >
          <span className="toast-check" aria-hidden="true">
            ✓
          </span>
          <span className="toast-message">{toast.message}</span>
          <button
            type="button"
            className="toast-close-btn"
            aria-label="通知を閉じる"
            onClick={() => onDismiss(toast.id)}
          >
            ×
          </button>
        </div>
      ))}
    </div>
  );
};
