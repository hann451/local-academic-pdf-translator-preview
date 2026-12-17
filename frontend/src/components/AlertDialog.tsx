import React, { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { ButtonSpinner } from "../utils/useActionButtonState";

export interface AlertDialogProps {
  open: boolean;
  testIdPrefix: string;
  title: string;
  description: React.ReactNode;
  confirmLabel: string;
  busyLabel?: string;
  cancelLabel?: string;
  tone?: "danger" | "primary";
  isBusy?: boolean;
  error?: string | null;
  fallbackFocusRef?: React.RefObject<HTMLElement | null>;
  onConfirm: () => Promise<void> | void;
  onCancel: () => void;
}

const FOCUSABLE_SELECTOR = [
  "button:not(:disabled)",
  "[href]",
  "input:not(:disabled)",
  "select:not(:disabled)",
  "textarea:not(:disabled)",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

export const AlertDialog: React.FC<AlertDialogProps> = ({
  open,
  testIdPrefix,
  title,
  description,
  confirmLabel,
  busyLabel,
  cancelLabel = "キャンセル",
  tone = "danger",
  isBusy = false,
  error = null,
  fallbackFocusRef,
  onConfirm,
  onCancel,
}) => {
  const titleId = useId();
  const descriptionId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const capturedFallbackRef = useRef<HTMLElement | null>(null);
  const wasOpenRef = useRef<boolean>(false);
  const wasBusyRef = useRef<boolean>(false);

  useEffect(() => {
    if (open && !wasOpenRef.current) {
      previousFocusRef.current =
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
      capturedFallbackRef.current = fallbackFocusRef?.current ?? null;
      if (isBusy) {
        dialogRef.current?.focus();
      } else {
        cancelBtnRef.current?.focus();
      }
    } else if (open) {
      if (fallbackFocusRef?.current) {
        capturedFallbackRef.current = fallbackFocusRef.current;
      }
      if (isBusy) {
        // When both action buttons become disabled, move focus to the dialog container so it cannot fall to body.
        if (!wasBusyRef.current || !dialogRef.current?.contains(document.activeElement)) {
          dialogRef.current?.focus();
        }
      } else if (wasBusyRef.current) {
        // Operation finished while dialog stayed open (e.g. failed): return focus to an interactive control inside.
        if (cancelBtnRef.current && !cancelBtnRef.current.disabled) {
          cancelBtnRef.current.focus();
        } else {
          dialogRef.current?.focus();
        }
      } else if (error && !dialogRef.current?.contains(document.activeElement)) {
        if (cancelBtnRef.current && !cancelBtnRef.current.disabled) {
          cancelBtnRef.current.focus();
        } else {
          dialogRef.current?.focus();
        }
      }
    } else if (!open && wasOpenRef.current) {
      const prev = previousFocusRef.current;
      previousFocusRef.current = null;
      const fallback = fallbackFocusRef?.current ?? capturedFallbackRef.current;
      capturedFallbackRef.current = null;
      const isPrevFocusable =
        Boolean(prev) &&
        prev!.isConnected &&
        !("disabled" in prev! && Boolean((prev as HTMLButtonElement).disabled));
      if (isPrevFocusable) {
        prev!.focus();
      } else if (
        fallback &&
        fallback.isConnected &&
        !("disabled" in fallback && Boolean((fallback as HTMLButtonElement).disabled))
      ) {
        fallback.focus();
      }
    }
    wasOpenRef.current = open;
    wasBusyRef.current = isBusy;
  }, [open, isBusy, error, fallbackFocusRef]);

  useEffect(() => {
    if (!open) return;

    const handleKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        if (!isBusy) {
          onCancel();
        }
        return;
      }

      if (ev.key === "Tab" && dialogRef.current) {
        const focusables = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
        );
        if (focusables.length === 0) {
          ev.preventDefault();
          if (document.activeElement !== dialogRef.current) {
            dialogRef.current.focus();
          }
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (ev.shiftKey) {
          if (
            active === first ||
            active === dialogRef.current ||
            !dialogRef.current.contains(active)
          ) {
            ev.preventDefault();
            last.focus();
          }
        } else if (
          active === last ||
          active === dialogRef.current ||
          !dialogRef.current.contains(active)
        ) {
          ev.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open, isBusy, onCancel]);

  if (!open) {
    return null;
  }

  const content = (
    <div
      className="modal-backdrop"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget && !isBusy) {
          onCancel();
        }
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="modal-dialog alert-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        data-testid={`${testIdPrefix}-dialog`}
      >
        <h3 id={titleId} className="alert-dialog-title">
          {title}
        </h3>
        <div id={descriptionId} className="alert-dialog-desc text-ui">
          {description}
        </div>

        {error && (
          <div
            role="alert"
            data-testid={`${testIdPrefix}-error`}
            className="alert alert-error alert-dialog-error"
          >
            {error}
          </div>
        )}

        <div className="alert-dialog-actions">
          <button
            ref={cancelBtnRef}
            type="button"
            className="btn btn-secondary"
            data-testid={`${testIdPrefix}-cancel-btn`}
            disabled={isBusy}
            onClick={onCancel}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`btn ${tone === "danger" ? "btn-danger" : "btn-primary"}`}
            data-testid={`${testIdPrefix}-confirm-btn`}
            disabled={isBusy}
            aria-busy={isBusy || undefined}
            onClick={() => {
              if (!isBusy) {
                void onConfirm();
              }
            }}
          >
            {isBusy ? (
              <>
                <ButtonSpinner />
                <span>{busyLabel ?? confirmLabel}</span>
              </>
            ) : (
              confirmLabel
            )}
          </button>
        </div>
      </div>
    </div>
  );

  if (typeof document === "undefined" || !document.body) {
    return content;
  }
  return createPortal(content, document.body);
};
