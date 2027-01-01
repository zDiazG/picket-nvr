import { useSyncExternalStore } from 'react';
import type { PageLayout } from '../appearance/builtins.ts';
import { useAppearance } from '../appearance/provider.tsx';

const NARROW = '(max-width: 639px)';

function useNarrow(): boolean {
  return useSyncExternalStore(
    (listen) => {
      const m = window.matchMedia?.(NARROW);
      m?.addEventListener?.('change', listen);
      return () => m?.removeEventListener?.('change', listen);
    },
    () => window.matchMedia?.(NARROW).matches === true,
    () => false,
  );
}

/**
 * The page layout in effect on this screen. Phones below 640 px always get the classic structure,
 * so every variant keeps the same phone layout (the plan's decision 5).
 */
export function useVariant(): PageLayout {
  const { resolved } = useAppearance();
  const narrow = useNarrow();
  return narrow ? 'classic' : resolved.layout;
}
