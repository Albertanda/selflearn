"use client";

import { useId, type ReactNode } from "react";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";

import PickerShell from "@/components/common/PickerShell";

type Props = {
  open: boolean;
  onClose: () => void;
  title?: string;
  subtitle?: string;
  children: ReactNode;
  footer?: ReactNode;
  width?: "sm" | "md" | "wide";
  testId?: string;
  closeTestId?: string;
  labelledBy?: string;
  ariaLabel?: string;
  bare?: boolean;
};

const widthClasses = {
  sm: "w-[min(28rem,calc(100vw-1rem))]",
  md: "w-[min(48rem,calc(100vw-1rem))]",
  wide: "w-[min(72rem,calc(100vw-1rem))]",
};

/**
 * Local subject business surface. It deliberately sits below the shared
 * discard-confirmation layer (z=70): a dirty-close confirmation must own the
 * focus trap and the only active backdrop while it is open.
 */
export default function SubjectDialog({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
  width = "wide",
  testId,
  closeTestId,
  labelledBy,
  ariaLabel,
  bare = false,
}: Props) {
  const { t } = useTranslation();
  const generated = useId();
  const titleId = `subject-dialog-title-${generated}`;

  return (
    <PickerShell
      open={open}
      onClose={onClose}
      labelledBy={title ? titleId : labelledBy}
      ariaLabel={!title && !labelledBy ? (ariaLabel ?? title ?? t("Dialog")) : ariaLabel}
      zIndex={65}
      className="p-1 sm:p-4"
      backdropClass="bg-[var(--overlay)] backdrop-blur-sm"
    >
      <div
        role="document"
        className={`flex max-h-[calc(100dvh-1rem)] min-h-0 flex-col overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] shadow-2xl ${widthClasses[width]}`}
        data-testid={testId}
      >
        {!bare && (
          <header className="flex shrink-0 items-start gap-3 border-b border-[var(--border)] p-3 sm:p-4">
            <div className="min-w-0 flex-1">
              {title && <h2 id={titleId} className="text-base font-semibold">{title}</h2>}
              {subtitle && <div className="mt-0.5 truncate text-xs text-[var(--muted-foreground)]" title={subtitle}>{subtitle}</div>}
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label={t("Close")}
              className="rounded-lg border border-[var(--border)] p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
              data-testid={closeTestId}
            >
              <X size={16} />
            </button>
          </header>
        )}
        <div className={`min-h-0 flex-1 overscroll-contain ${bare ? "flex flex-col overflow-hidden" : "overflow-y-auto"}`}>{children}</div>
        {footer && <div className="shrink-0 border-t border-[var(--border)] p-3">{footer}</div>}
      </div>
    </PickerShell>
  );
}
