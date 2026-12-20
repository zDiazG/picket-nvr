import { useEffect, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from 'react';

/**
 * The keyboard part of a modal dialog. The control in `first` takes focus when the dialog opens; Tab and
 * Shift+Tab stay inside `panel`; Escape calls `onEscape`; focus that reaches the page behind the dialog is
 * brought back to `first`. Returns the key handler for the dialog's element.
 */
export function useModal(panel: RefObject<HTMLElement | null>, first: RefObject<HTMLElement | null>, onEscape: () => void) {
  useEffect(() => {
    first.current?.focus();
  }, [first]);

  useEffect(() => {
    const onFocus = (e: FocusEvent) => {
      if (panel.current && !panel.current.contains(e.target as Node)) first.current?.focus();
    };
    document.addEventListener('focusin', onFocus);
    return () => document.removeEventListener('focusin', onFocus);
  }, [panel, first]);

  return function onKeyDown(e: ReactKeyboardEvent<HTMLElement>) {
    if (e.key === 'Escape') {
      e.preventDefault();
      onEscape();
      return;
    }
    if (e.key !== 'Tab') return;
    const stops = Array.from(panel.current?.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), [tabindex="0"]') ?? []);
    const firstStop = stops[0];
    const lastStop = stops[stops.length - 1];
    if (!firstStop || !lastStop) return;
    if (e.shiftKey && document.activeElement === firstStop) {
      e.preventDefault();
      lastStop.focus();
    } else if (!e.shiftKey && document.activeElement === lastStop) {
      e.preventDefault();
      firstStop.focus();
    }
  };
}
