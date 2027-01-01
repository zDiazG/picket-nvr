import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Overlay controls that hide after `idleMs` without pointer movement. A pinned overlay (focus
 * inside it) stays shown until the pin is released. `hide` hides at once, for a keyboard shortcut.
 */
export function useControlsReveal(idleMs: number) {
  const [shown, setShown] = useState(true);
  const timer = useRef<number | undefined>(undefined);
  const pinned = useRef(false);

  const arm = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      if (!pinned.current) setShown(false);
    }, idleMs);
  }, [idleMs]);

  const show = useCallback(() => {
    setShown(true);
    arm();
  }, [arm]);

  const hide = useCallback(() => {
    window.clearTimeout(timer.current);
    setShown(false);
  }, []);

  const setPinned = useCallback(
    (value: boolean) => {
      pinned.current = value;
      if (value) {
        setShown(true);
        window.clearTimeout(timer.current);
      } else {
        arm();
      }
    },
    [arm],
  );

  useEffect(() => {
    arm();
    return () => window.clearTimeout(timer.current);
  }, [arm]);

  return { shown, show, hide, setPinned };
}
