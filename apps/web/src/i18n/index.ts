import { useSyncExternalStore } from 'react';
import { en } from './en.ts';
import { ptBR } from './pt-BR.ts';

/** Locales the web app ships. English is the default and the fallback for any missing key. */
export type Locale = 'en' | 'pt-BR';

export const LOCALES: readonly { value: Locale; label: string }[] = [
  { value: 'en', label: 'English' },
  { value: 'pt-BR', label: 'Português (Brasil)' },
];

/** Keys come from the English catalog, so a typo in a key fails the type check. */
export type MessageKey = keyof typeof en;
export type Catalog = Partial<Record<MessageKey, string>>;
export type Catalogs = Record<Locale, Catalog>;
export type Vars = Record<string, string | number>;

export const LOCALE_STORAGE_KEY = 'picket.locale';

const CATALOGS: Catalogs = { en, 'pt-BR': ptBR };

/** Browser language starting with "pt" means Brazilian Portuguese; anything else means English. */
export function detectLocale(language: string | null | undefined): Locale {
  return language?.toLowerCase().startsWith('pt') ? 'pt-BR' : 'en';
}

function storedLocale(): Locale | null {
  try {
    const v = localStorage.getItem(LOCALE_STORAGE_KEY);
    return v === 'en' || v === 'pt-BR' ? v : null;
  } catch {
    // Storage can be blocked (private mode); the browser language still applies.
    return null;
  }
}

function browserLocale(): Locale {
  return detectLocale(typeof navigator === 'undefined' ? null : navigator.language);
}

/** The languages an account stores. Null means the account does not set that level. */
export interface AccountLanguage {
  /** The signed-in user's language. */
  user: Locale | null;
  /** The instance default for users who have none. */
  instance: Locale | null;
}

const NO_ACCOUNT: AccountLanguage = { user: null, instance: null };

/**
 * The locale a page shows: the user's language, else the instance default, else the choice this
 * browser remembers, else the browser language.
 */
export function resolveLocale(account: AccountLanguage, stored: Locale | null, browser: Locale): Locale {
  return account.user ?? account.instance ?? stored ?? browser;
}

/** The locale before any account is known (the sign-in page): this browser's choice, else the browser's. */
export function initialLocale(): Locale {
  return resolveLocale(NO_ACCOUNT, storedLocale(), browserLocale());
}

let account: AccountLanguage = NO_ACCOUNT;
let current: Locale = initialLocale();
const listeners = new Set<() => void>();

function setDocumentLanguage(locale: Locale): void {
  if (typeof document !== 'undefined') document.documentElement.lang = locale;
}
setDocumentLanguage(current);

export function getLocale(): Locale {
  return current;
}

/**
 * The locale for `Intl` calls that produce visible text. English uses en-GB, the day-first dates and
 * 24-hour clock the timeline and clip stamps already show; Brazilian Portuguese uses pt-BR.
 */
export function locale(): string {
  return current === 'pt-BR' ? 'pt-BR' : 'en-GB';
}

/** Recomputes the locale from the account, the browser's choice and the browser, then tells the components. */
function apply(): void {
  current = resolveLocale(account, storedLocale(), browserLocale());
  setDocumentLanguage(current);
  listeners.forEach((l) => l());
}

/**
 * Remembers this browser's choice and shows it, unless the account sets a language. The account
 * wins because it follows the user to every browser.
 */
export function setLocale(locale: Locale): void {
  try {
    localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // Kept for this page only.
  }
  apply();
}

/**
 * Applies the languages the account stores (both null when signed out or before the hub answered).
 * The shown locale is also written to this browser's memory, so the sign-in page of the next visit
 * starts in the same language.
 */
export function setAccountLanguage(next: AccountLanguage): void {
  account = next;
  apply();
  try {
    localStorage.setItem(LOCALE_STORAGE_KEY, current);
  } catch {
    // Kept for this page only.
  }
}

/** Replaces each {name} in the text with the matching value. Unknown names stay as they are. */
export function interpolate(text: string, vars?: Vars): string {
  if (!vars) return text;
  return text.replace(/\{(\w+)\}/g, (whole, name: string) => (name in vars ? String(vars[name]) : whole));
}

/**
 * Looks a key up in the locale, then in English. A key missing everywhere shows the key itself,
 * so a gap is visible rather than blank.
 */
export function translate(
  key: MessageKey,
  vars?: Vars,
  locale: Locale = current,
  catalogs: Catalogs = CATALOGS,
): string {
  const text = catalogs[locale][key] ?? catalogs.en[key] ?? key;
  return interpolate(text, vars);
}

/** Translates a key in the current locale. Components that render text should use `useT`. */
export function t(key: MessageKey, vars?: Vars): string {
  return translate(key, vars);
}

/**
 * A count message: a base whose `.one` and `.other` keys both exist in English. `tp` chooses
 * between them, so the base is the only name a caller needs.
 */
export type PluralBase = {
  [K in MessageKey]: K extends `${infer B}.one` ? (`${B}.other` extends MessageKey ? B : never) : never;
}[MessageKey];

/**
 * Translates a count message. `Intl.PluralRules` decides the form for the locale: the `one`
 * category uses `.one`, every other category uses `.other`. `{count}` is always filled in.
 */
export function tp(base: PluralBase, count: number, vars?: Vars, locale: Locale = current): string {
  const form = new Intl.PluralRules(locale).select(count) === 'one' ? 'one' : 'other';
  return translate(`${base}.${form}` as MessageKey, { ...vars, count }, locale);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The current locale; the component re-renders when it changes. */
export function useLocale(): Locale {
  return useSyncExternalStore(subscribe, getLocale, () => 'en');
}

/** `t` for render code. Calling it subscribes the component to locale changes. */
export function useT(): typeof t {
  useLocale();
  return t;
}
