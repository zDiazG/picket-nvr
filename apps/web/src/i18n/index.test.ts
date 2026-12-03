import { afterEach, describe, expect, it, vi } from 'vitest';
import { en } from './en.ts';
import { ptBR } from './pt-BR.ts';
import {
  LOCALE_STORAGE_KEY,
  detectLocale,
  getLocale,
  initialLocale,
  interpolate,
  locale,
  resolveLocale,
  setAccountLanguage,
  setLocale,
  t,
  tp,
  translate,
  type Catalogs,
} from './index.ts';

/** Placeholder names in a message, sorted, so a translation can be compared with its English source. */
const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

afterEach(() => {
  setAccountLanguage({ user: null, instance: null });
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

describe('tp', () => {
  it('uses the one form for a count of one and the other form for every other count', () => {
    setLocale('en');
    expect(tp('clip.gaps', 1)).toBe('1 gap');
    expect(tp('clip.gaps', 2)).toBe('2 gaps');
    expect(tp('clip.gaps', 0)).toBe('0 gaps');
  });

  it('fills the count into the text, so a count of one no longer reads "1 alerts"', () => {
    setLocale('en');
    expect(tp('notify.nodeAlerts.body', 1)).toBe('1 open alert. See System.');
    expect(tp('notify.nodeAlerts.body', 3)).toBe('3 open alerts. See System.');
  });

  it('chooses the Brazilian Portuguese forms in that locale', () => {
    setLocale('pt-BR');
    expect(tp('clip.gaps', 1)).toBe('1 lacuna');
    expect(tp('clip.gaps', 2)).toBe('2 lacunas');
    expect(tp('shell.pendingBadge', 4)).toBe('4 aguardando aprovação');
  });

  it('fills other placeholders alongside the count', () => {
    setLocale('en');
    expect(tp('coverage.groupCount', 1, { at: '10:00' })).toBe('1 clip or event from 10:00');
    expect(tp('coverage.groupCount', 5, { at: '10:00' })).toBe('5 clips and events from 10:00');
  });

  it('takes the locale as an argument, for code that is not in a component', () => {
    expect(tp('clip.gaps', 2, undefined, 'pt-BR')).toBe('2 lacunas');
    expect(tp('clip.gaps', 2, undefined, 'en')).toBe('2 gaps');
  });
});

describe('plural keys', () => {
  it('has a one and an other form in both catalogs for every count message', () => {
    const bases = Object.keys(en)
      .filter((k) => k.endsWith('.one'))
      .map((k) => k.slice(0, -'.one'.length));
    expect(bases.length).toBeGreaterThan(0);
    for (const base of bases) {
      for (const [name, catalog] of [['en', en], ['pt-BR', ptBR]] as const) {
        expect(catalog[`${base}.one` as keyof typeof en], `${name} ${base}.one`).toBeTruthy();
        expect(catalog[`${base}.other` as keyof typeof en], `${name} ${base}.other`).toBeTruthy();
      }
    }
  });
});

describe('resolveLocale', () => {
  it('takes the user language first, then the instance default, then this browser, then the browser language', () => {
    expect(resolveLocale({ user: 'pt-BR', instance: 'en' }, 'en', 'en')).toBe('pt-BR');
    expect(resolveLocale({ user: null, instance: 'pt-BR' }, 'en', 'en')).toBe('pt-BR');
    expect(resolveLocale({ user: null, instance: null }, 'pt-BR', 'en')).toBe('pt-BR');
    expect(resolveLocale({ user: null, instance: null }, null, 'pt-BR')).toBe('pt-BR');
  });
});

describe('setAccountLanguage', () => {
  it('shows the user language over the choice this browser remembers', () => {
    setLocale('en');
    setAccountLanguage({ user: 'pt-BR', instance: null });
    expect(getLocale()).toBe('pt-BR');
  });

  it('shows the instance default to a user who has none of their own', () => {
    setAccountLanguage({ user: null, instance: 'pt-BR' });
    expect(getLocale()).toBe('pt-BR');
  });

  it('remembers the shown language, so the sign-in page of the next visit starts in it', () => {
    setAccountLanguage({ user: 'pt-BR', instance: null });
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('pt-BR');
    setAccountLanguage({ user: null, instance: null });
    expect(getLocale()).toBe('pt-BR');
  });

  it('sets the document language to the shown locale', () => {
    setAccountLanguage({ user: 'pt-BR', instance: null });
    expect(document.documentElement.lang).toBe('pt-BR');
    setAccountLanguage({ user: null, instance: null });
    setLocale('en');
    expect(document.documentElement.lang).toBe('en');
  });

  it('keeps the account language over a later browser choice', () => {
    setAccountLanguage({ user: 'pt-BR', instance: null });
    setLocale('en');
    expect(getLocale()).toBe('pt-BR');
  });
});

describe('locale', () => {
  it('is en-GB for English and pt-BR for Brazilian Portuguese, whatever the browser language', () => {
    vi.stubGlobal('navigator', { language: 'pt-BR' });
    setLocale('en');
    expect(locale()).toBe('en-GB');
    setLocale('pt-BR');
    expect(locale()).toBe('pt-BR');
  });
});
