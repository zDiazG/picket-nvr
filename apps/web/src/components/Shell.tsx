import type { ReactNode } from 'react';
import { useChromeReveal } from '../hooks/useChromeReveal.ts';
import { useShell } from '../hooks/useShell.ts';
import { ShellView } from '../views/ShellView.tsx';

/**
 * The side menu. From 1024 px it is the labelled sidebar, or an icon rail, as the user chose.
 * Below 1024 px it is an off-canvas drawer opened by the button in the top bar: Escape closes
 * it, Tab stays inside it, focus returns to the button, and a page change closes it.
 */
export function Shell({ children }: { children: ReactNode }) {
  useChromeReveal();
  return <ShellView {...useShell()}>{children}</ShellView>;
}
