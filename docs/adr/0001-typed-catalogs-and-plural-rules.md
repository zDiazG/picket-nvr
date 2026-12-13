# ADR 0001: Typed message catalogs with Intl.PluralRules

## Contents

- [Context](#context)
- [Decision](#decision)
- [Alternatives](#alternatives)
- [Consequences](#consequences)

Status: accepted

## Context

The web app keeps its text in two TypeScript catalogs, `apps/web/src/i18n/en.ts` (the source,
`as const`) and `pt-BR.ts`. `MessageKey` is `keyof typeof en`, so a misspelled key fails the type
check. Interpolation uses `{name}` placeholders, and a key missing in a locale falls back to English.

Messages with a count, such as `{count} waiting`, have one form. The result reads "1 alerts" in
English. Brazilian Portuguese needs the same distinction.

## Decision

- Keep the typed TypeScript catalogs. Do not add a message-format library.
- A count message has two keys: `<base>.one` and `<base>.other`. `en.ts` defines both, and
  `pt-BR.ts` defines both.
- `tp(base, count, vars)` picks the form with `Intl.PluralRules` for the active locale. The
  rule maps the `one` category to `.one` and every other category to `.other`. It also passes
  `count` to the message as `{count}`.
- Callers pass the raw number. The helper does not format it; the message decides how it reads.
- Tests check that every plural base has both forms in each catalog and that the placeholders
  match the English text.

## Alternatives

| Option | Benefit | Cost |
| --- | --- | --- |
| Typed TypeScript catalogs with `Intl.PluralRules` (chosen) | No dependency. The compile-time key check stays. Matches the 500+ existing keys. | Translators edit TypeScript files. A third language adds one catalog file. |
| ICU MessageFormat (FormatJS) | Standard plural, select, number and date syntax. Translator tools exist. | About 30 kB more. Messages parse at run time. The `keyof` check needs generated types. |
| gettext/PO | Translator tools exist. | A build step converts the files. Poor fit for typed React keys. |

## Consequences

- A new count message needs a `.one` and an `.other` key in both catalogs. The tests fail when one
  is missing.
- Revisit this decision when a third language or outside translators join the project.
