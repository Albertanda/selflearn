"use client";

import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

export type DropdownMenuItem = {
  id: string;
  label: string;
  onSelect?: () => void;
  href?: string;
  download?: boolean;
  disabled?: boolean;
  danger?: boolean;
  testId?: string;
};

type Props = {
  label: string;
  trigger: ReactNode;
  items: DropdownMenuItem[];
  disabled?: boolean;
  className?: string;
  menuClassName?: string;
  testId?: string;
  align?: "start" | "end";
};

type Position = { top: number; left: number; width: number };

/** Find the next enabled menu row without wrapping. */
export function stepEnabled(
  current: number,
  count: number,
  disabled: boolean[],
  delta: 1 | -1,
): number {
  let next = current + delta;
  while (next >= 0 && next < count && disabled[next]) next += delta;
  return next >= 0 && next < count ? next : current;
}

export function edgeEnabled(disabled: boolean[], edge: "first" | "last"): number {
  if (edge === "first") {
    for (let index = 0; index < disabled.length; index += 1) if (!disabled[index]) return index;
  } else {
    for (let index = disabled.length - 1; index >= 0; index -= 1) if (!disabled[index]) return index;
  }
  return -1;
}

/** Keep the fixed menu inside the visual viewport, flipping above if needed. */
export function fitMenuPosition(
  trigger: { top: number; bottom: number; left: number; right: number },
  menu: { width: number; height: number },
  viewport: { width: number; height: number },
  align: "start" | "end" = "end",
): Position {
  const margin = 8;
  const width = Math.min(menu.width, Math.max(0, viewport.width - margin * 2));
  const left = align === "end"
    ? Math.max(margin, Math.min(trigger.right - width, viewport.width - margin - width))
    : Math.max(margin, Math.min(trigger.left, viewport.width - margin - width));
  const below = trigger.bottom + 4;
  const above = trigger.top - 4 - menu.height;
  const top = below + menu.height <= viewport.height - margin || above < margin
    ? Math.min(below, Math.max(margin, viewport.height - margin - menu.height))
    : Math.max(margin, above);
  return {top, left, width};
}

export default function DropdownMenu({
  label,
  trigger,
  items,
  disabled = false,
  className,
  menuClassName,
  testId,
  align = "end",
}: Props) {
  const menuId = useId();
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const itemRefs = useRef<Array<HTMLElement | null>>([]);
  const activating = useRef(false);
  const [open, setOpen] = useState(false);
  const [focused, setFocused] = useState(0);
  const [position, setPosition] = useState<Position | null>(null);
  const disabledRows = items.map(item => Boolean(item.disabled));

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    const first = edgeEnabled(disabledRows, "first");
    setFocused(first);
    const frame = window.requestAnimationFrame(() => {
      if (first >= 0) itemRefs.current[first]?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
    // The menu opens against one item snapshot. While it is open, disabled
    // state changes do not move focus behind the user.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    const measure = () => {
      const triggerNode = triggerRef.current;
      const menuNode = menuRef.current;
      if (!triggerNode || !menuNode) return;
      const rect = triggerNode.getBoundingClientRect();
      const menuRect = menuNode.getBoundingClientRect();
      setPosition(fitMenuPosition(rect, menuRect, {
        width: window.innerWidth,
        height: window.innerHeight,
      }, align));
    };
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [align, open]);

  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      const target = event.target as Node | null;
      if (target && (menuRef.current?.contains(target) || triggerRef.current?.contains(target))) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      setOpen(false);
      triggerRef.current?.focus();
    };
    document.addEventListener("pointerdown", close, true);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", close, true);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  useEffect(() => {
    activating.current = false;
  }, [open]);

  function placeFocus(index: number) {
    if (index < 0) return;
    setFocused(index);
    itemRefs.current[index]?.focus();
  }

  function select(item: DropdownMenuItem) {
    if (disabled || item.disabled || activating.current) return;
    activating.current = true;
    setOpen(false);
    // Restore the trigger before a menu action opens a dialog. The dialog can
    // then capture a stable, still-connected return target.
    triggerRef.current?.focus();
    item.onSelect?.();
  }

  function onMenuKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Tab") {
      setOpen(false);
      triggerRef.current?.focus();
      return;
    }
    let next = focused;
    if (event.key === "ArrowDown") next = stepEnabled(focused, items.length, disabledRows, 1);
    else if (event.key === "ArrowUp") next = stepEnabled(focused, items.length, disabledRows, -1);
    else if (event.key === "Home") next = edgeEnabled(disabledRows, "first");
    else if (event.key === "End") next = edgeEnabled(disabledRows, "last");
    else return;
    event.preventDefault();
    event.stopPropagation();
    placeFocus(next);
  }

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        disabled={disabled}
        onClick={() => setOpen(value => !value)}
        onKeyDown={event => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
          } else if (event.key === "Escape" && open) {
            event.preventDefault();
            setOpen(false);
          }
        }}
        className={className}
        data-testid={testId}
      >
        {trigger}
      </button>
      {open && typeof document !== "undefined" && createPortal(
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label={label}
          onKeyDown={onMenuKeyDown}
          style={{
            position: "fixed",
            zIndex: 69,
            top: position?.top ?? 8,
            left: position?.left ?? 8,
            width: position?.width ?? 224,
            maxHeight: "calc(100dvh - 1rem)",
            overflowY: "auto",
            overscrollBehavior: "contain",
          }}
          className={menuClassName ?? "rounded-xl border border-[var(--border)] bg-[var(--popover,var(--card))] p-1 text-sm text-[var(--foreground)] shadow-2xl"}
          data-testid={testId ? `${testId}-menu` : undefined}
        >
          {items.map((item, index) => {
            const common = {
              role: "menuitem" as const,
              tabIndex: index === focused ? 0 : -1,
              "aria-disabled": item.disabled || undefined,
              "data-testid": item.testId,
              className: `flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs outline-none ${
                item.danger && !items[index - 1]?.danger ? "mt-1 border-t border-[var(--border)] pt-2.5 " : ""
              }${
                item.disabled
                  ? "cursor-not-allowed opacity-40"
                  : item.danger
                    ? "text-red-700 hover:bg-red-500/10 focus:bg-red-500/10 dark:text-red-300"
                    : "hover:bg-[var(--muted)] focus:bg-[var(--muted)]"
              }`,
              ref: (node: HTMLButtonElement | HTMLAnchorElement | null) => {
                itemRefs.current[index] = node;
              },
            };
            if (item.href) {
              return (
                <a
                  {...common}
                  key={item.id}
                  href={item.href}
                  download={item.download || undefined}
                  onClick={event => {
                    if (disabled || item.disabled || activating.current) {
                      event.preventDefault();
                      return;
                    }
                    activating.current = true;
                    setOpen(false);
                    triggerRef.current?.focus();
                    item.onSelect?.();
                  }}
                >
                  {item.label}
                </a>
              );
            }
            return (
              <button
                {...common}
                key={item.id}
                type="button"
                disabled={item.disabled}
                onClick={() => select(item)}
              >
                {item.label}
              </button>
            );
          })}
        </div>,
        document.body,
      )}
    </>
  );
}
