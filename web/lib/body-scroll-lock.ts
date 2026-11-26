let activeLocks = 0;
let previousOverflow = "";

/**
 * Shared body scroll lock for nested business + confirmation surfaces.
 * A simple save/restore pair is wrong when two overlays lock in sequence:
 * the inner restore can leave the page hidden after the outer one closes.
 */
export function lockBodyScroll(): () => void {
  if (typeof document === "undefined") return () => {};
  if (activeLocks === 0) {
    previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
  }
  activeLocks += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    activeLocks = Math.max(0, activeLocks - 1);
    if (activeLocks === 0) document.body.style.overflow = previousOverflow;
  };
}

export function activeBodyScrollLocks(): number {
  return activeLocks;
}
