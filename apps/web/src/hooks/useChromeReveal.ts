import { useEffect } from 'react';

/**
 * Sets `data-chrome` on the root element: "shown" after pointer, touch or keyboard activity and
 * "hidden" after `idleMs` without it. The header of the wall layout uses it; other layouts ignore it.
 * Focus inside the header keeps it shown.
 */
export function useChromeReveal(idleMs = 3000) {
  useEffect(() => {
    const root = document.documentElement;
    let timer = 0;
    const show = () => {
      root.dataset.chrome = 'shown';
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (document.activeElement?.closest('header')) return;
        root.dataset.chrome = 'hidden';
      }, idleMs);
    };
    const events = ['pointermove', 'pointerdown', 'focusin', 'keydown'] as const;
    for (const e of events) window.addEventListener(e, show, { passive: true });
    show();
    return () => {
      for (const e of events) window.removeEventListener(e, show);
      window.clearTimeout(timer);
      delete root.dataset.chrome;
    };
  }, [idleMs]);
}
