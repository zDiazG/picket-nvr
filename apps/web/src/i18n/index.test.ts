import { afterEach, describe, expect, it, vi } from 'vitest';
import { en } from './en.ts';
import { ptBR } from './pt-BR.ts';
import {
  LOCALE_STORAGE_KEY,
  detectLocale,
  getLocale,
  initialLocale,
  interpolate,
  setLocale,
  t,
  translate,
  type Catalogs,
} from './index.ts';

/** Placeholder names in a message, sorted, so a translation can be compared with its English source. */
const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

afterEach(() => {
  setLocale('en');
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe('t', () => {
  it('returns the English text under the English locale', () => {
    setLocale('en');
    expect(t('auth.signIn.title')).toBe('Sign in');
  });

  it('returns the Brazilian Portuguese text after the locale changes', () => {
    setLocale('pt-BR');
    expect(getLocale()).toBe('pt-BR');
    expect(t('auth.signIn.title')).toBe('Entrar');
  });

  it('fills {name} placeholders from the values given', () => {
    setLocale('en');
    expect(t('field.passwordHint', { min: 12 })).toBe('At least 12 characters.');
    setLocale('pt-BR');
    expect(t('field.passwordHint', { min: 12 })).toBe('Pelo menos 12 caracteres.');
  });
});

describe('translate', () => {
  it('falls back to English when the locale has no text for the key', () => {
    const catalogs: Catalogs = { en: { 'common.loading': 'Loading' }, 'pt-BR': {} };
    expect(translate('common.loading', undefined, 'pt-BR', catalogs)).toBe('Loading');
  });

  it('uses the locale text when it has one', () => {
    const catalogs: Catalogs = { en: { 'common.loading': 'Loading' }, 'pt-BR': { 'common.loading': 'Carregando' } };
    expect(translate('common.loading', undefined, 'pt-BR', catalogs)).toBe('Carregando');
  });

  it('shows the key itself when no catalog has the key', () => {
    const catalogs: Catalogs = { en: {}, 'pt-BR': {} };
    expect(translate('common.tryAgain', undefined, 'en', catalogs)).toBe('common.tryAgain');
  });
});

describe('interpolate', () => {
  it('replaces every {name} that has a value', () => {
    expect(interpolate('{a} and {b} and {a}', { a: 'x', b: 2 })).toBe('x and 2 and x');
  });

  it('keeps a placeholder that has no value, so a gap shows', () => {
    expect(interpolate('{a} and {b}', { a: 'x' })).toBe('x and {b}');
  });

  it('returns the text unchanged when no values are given', () => {
    expect(interpolate('Loading {n}')).toBe('Loading {n}');
  });
});

describe('detectLocale', () => {
  it('chooses Brazilian Portuguese for any browser language starting with pt', () => {
    expect(detectLocale('pt-BR')).toBe('pt-BR');
    expect(detectLocale('pt')).toBe('pt-BR');
    expect(detectLocale('PT-pt')).toBe('pt-BR');
  });

  it('chooses English for every other language and when none is known', () => {
    expect(detectLocale('en-US')).toBe('en');
    expect(detectLocale('es')).toBe('en');
    expect(detectLocale(null)).toBe('en');
    expect(detectLocale(undefined)).toBe('en');
  });
});

describe('initialLocale', () => {
  it('follows the browser language when nothing is stored', () => {
    vi.stubGlobal('navigator', { language: 'pt-BR' });
    expect(initialLocale()).toBe('pt-BR');
  });

  it('prefers the stored choice over the browser language', () => {
    vi.stubGlobal('navigator', { language: 'pt-BR' });
    localStorage.setItem(LOCALE_STORAGE_KEY, 'en');
    expect(initialLocale()).toBe('en');
  });

  it('ignores a stored value that is not a known locale', () => {
    vi.stubGlobal('navigator', { language: 'pt-BR' });
    localStorage.setItem(LOCALE_STORAGE_KEY, 'fr');
    expect(initialLocale()).toBe('pt-BR');
  });

  it('keeps the chosen locale in localStorage under picket.locale', () => {
    setLocale('pt-BR');
    expect(localStorage.getItem('picket.locale')).toBe('pt-BR');
  });
});

describe('catalogs', () => {
  it('translates every English key into Brazilian Portuguese', () => {
    const missing = Object.keys(en).filter((k) => !ptBR[k as keyof typeof en]);
    expect(missing).toEqual([]);
  });

  it('keeps the same placeholders in each translation as in the English text', () => {
    for (const [key, english] of Object.entries(en)) {
      const portuguese = ptBR[key as keyof typeof en] ?? '';
      expect(placeholders(portuguese), key).toEqual(placeholders(english));
    }
  });
});
