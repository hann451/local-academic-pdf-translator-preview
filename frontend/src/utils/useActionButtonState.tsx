/**
 * Shared async button UX helpers:
 * - Double-Submit Guard (`useActionLock`) using synchronous ref + state
 * - Transient Success Morph (`useTransientSuccess`) for 1.5-2s check feedback
 * - Inline spinner (`ButtonSpinner`) respecting CSS tokens & reduced-motion
 */

import React, { useCallback, useEffect, useRef, useState } from "react";

export function useTransientSuccess(durationMs: number = 1800) {
  const [isSuccess, setIsSuccess] = useState(false);
  const timerRef = useRef<number | null>(null);

  const resetSuccess = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    setIsSuccess(false);
  }, []);

  const triggerSuccess = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    setIsSuccess(true);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      setIsSuccess(false);
    }, durationMs);
  }, [durationMs]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  return { isSuccess, triggerSuccess, resetSuccess };
}

export function useGuardedAction() {
  const inFlightRef = useRef(false);
  const [isBusy, setIsBusy] = useState(false);

  const run = useCallback(async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    if (inFlightRef.current) {
      return undefined;
    }
    inFlightRef.current = true;
    setIsBusy(true);
    try {
      return await fn();
    } finally {
      inFlightRef.current = false;
      setIsBusy(false);
    }
  }, []);

  return { isBusy, inFlightRef, run };
}

export const ButtonSpinner: React.FC<{ className?: string }> = ({ className = "" }) => (
  <span
    aria-hidden="true"
    className={`btn-spinner${className ? ` ${className}` : ""}`}
  />
);
