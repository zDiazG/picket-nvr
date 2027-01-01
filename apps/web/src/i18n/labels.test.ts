import { describe, expect, it } from 'vitest';
import { en } from './en.ts';
import { ptBR } from './pt-BR.ts';
import { translate, type MessageKey } from './index.ts';
import {
  BUILT_IN_THEME,
  CAPTURE,
  DETECT_CLASS,
  DETECTION,
  DETECTION_REASON,
  EXPORT_FAILURE,
  EXPORT_STATE,
  GRANT_ACTION,
  NODE_ROLE,
  RECORDING,
  ROLE,
  USER_STATUS,
  labelFor,
  themeText,
} from './labels.ts';

type LabelMap = Readonly<Record<string, MessageKey>>;

/** Each map with the members its enum has in hub.openapi.yaml. */
const CLOSED: [string, LabelMap, readonly string[]][] = [
  ['camera capture', CAPTURE, ['capturing', 'stalled', 'unreachable', 'stopped', 'unknown']],
  ['camera recording', RECORDING, ['recording', 'caching', 'spooling', 'stopped', 'unknown']],
  ['camera detection', DETECTION, ['running', 'off', 'unavailable', 'degraded', 'unknown']],
  ['detection reason', DETECTION_REASON, ['disabled', 'no_accelerator', 'over_budget']],
  ['role', ROLE, ['admin', 'operator', 'viewer']],
  ['user status', USER_STATUS, ['active', 'pending', 'disabled']],
  ['grant action', GRANT_ACTION, ['view_live', 'view_archive', 'export', 'ptz', 'review']],
  ['node role', NODE_ROLE, ['storage', 'vision']],
  ['export state', EXPORT_STATE, ['queued', 'running', 'ready', 'failed', 'expired', 'cancelled']],
  ['built-in theme', BUILT_IN_THEME, ['graphite', 'amoled', 'light']],
];

/** Maps for open sets: the hub and the vision node send values beyond the ones listed here. */
const OPEN: [string, LabelMap][] = [
  ['export failure', EXPORT_FAILURE],
  ['detector class', DETECT_CLASS],
];

const pt = (key: MessageKey) => translate(key, undefined, 'pt-BR');

describe('label maps', () => {
  it.each(CLOSED)('%s has a key for every member the contract names', (_name, map, members) => {
    expect(Object.keys(map)).toEqual(expect.arrayContaining([...members]));
  });

  it('gives every mapped value a key that exists in both catalogs', () => {
    const maps = [...CLOSED.map(([name, map]) => [name, map] as const), ...OPEN];
    for (const [name, map] of maps) {
      for (const [value, key] of Object.entries(map)) {
        expect(en[key], `${name} ${value} in en`).toBeTruthy();
        expect(ptBR[key], `${name} ${value} in pt-BR`).toBeTruthy();
      }
    }
  });
});

describe('labelFor', () => {
  it('shows the catalog text of a known value in the current locale', () => {
    expect(labelFor(pt, CAPTURE, 'capturing')).toBe('capturando');
    expect(labelFor(pt, DETECTION, 'off')).toBe('desligada');
    expect(labelFor(pt, GRANT_ACTION, 'view_archive')).toBe('Ver gravações');
  });

  it('shows an unknown value as it arrives', () => {
    expect(labelFor(pt, DETECT_CLASS, 'hedgehog')).toBe('hedgehog');
    expect(labelFor(pt, EXPORT_FAILURE, 'disk_full')).toBe('disk_full');
  });

  it('does not treat object property names as labels', () => {
    expect(labelFor(pt, ROLE, 'constructor')).toBe('constructor');
    expect(labelFor(pt, ROLE, 'toString')).toBe('toString');
  });
});

describe('themeText', () => {
  it('translates a built-in theme and shows a custom palette name as given', () => {
    const palettes = [{ id: 'sunset', name: 'Pôr do Sol' }];
    expect(themeText(pt, 'graphite', [])).toBe('grafite');
    expect(themeText(pt, 'palette:sunset', palettes)).toBe('Pôr do Sol');
    expect(themeText(pt, 'palette:gone', palettes)).toBe('palette:gone');
  });
});
