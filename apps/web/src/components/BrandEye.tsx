import { useEffect, useRef, useState } from 'react';
import { REST, paths, PUPIL_R, type EyeState } from '../lib/eye/geometry.ts';
import { EyeScheduler, registerEyePlayer } from '../lib/eye/scheduler.ts';
import { FAVICON, staticIcon } from '../lib/motion.ts';
import { useMotion } from '../motion.tsx';

const cache = new Map<string, Promise<string>>();

function fetchIcon(src: string): Promise<string> {
  let p = cache.get(src);
  if (!p) {
    p = fetch(src).then((r) => {
      if (!r.ok) throw new Error(`icon ${src}: ${r.status}`);
      return r.text();
    });
    p.catch(() => cache.delete(src));
    cache.set(src, p);
  }
  return p;
}

/** Forgets loaded icons (tests). */
export function clearBrandEyeCache(): void {
  cache.clear();
}

interface Parts {
  thickness: number;
  lid: Element;
  sclera: Element;
  iris: Element;
  pupil: Element;
}

let instances = 0;

/**
 * Parses a generated icon, drops its SMIL and gives its IDs a prefix of their own, so
 * several copies can live in one page. Returns null for anything that is not a marked icon.
 */
export function inlineIcon(text: string, size: number): { svg: SVGSVGElement; parts: Parts } | null {
  const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
  const svg = doc.documentElement;
  if (svg.nodeName !== 'svg' || doc.querySelector('parsererror')) return null;
  svg.querySelectorAll('animate, animateTransform, animateMotion, set').forEach((n) => n.remove());
  const prefix = `be${++instances}-`;
  const ids = new Map<string, string>();
  svg.querySelectorAll('[id]').forEach((el) => {
    const id = el.getAttribute('id') as string;
    ids.set(id, prefix + id);
    el.setAttribute('id', prefix + id);
  });
  for (const el of [svg, ...Array.from(svg.querySelectorAll('*'))]) {
    for (const attr of Array.from(el.attributes)) {
      const v = attr.value.replace(/url\(#([^)]+)\)/g, (m, id: string) => (ids.has(id) ? `url(#${ids.get(id)})` : m));
      const ref = /^#(.+)$/.exec(v);
      const next = ref?.[1] && (attr.name === 'href' || attr.name === 'xlink:href') && ids.has(ref[1]) ? `#${ids.get(ref[1])}` : v;
      if (next !== attr.value) el.setAttribute(attr.name, next);
    }
  }
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const eye = svg.querySelector('[data-part="eye"]');
  const lid = svg.querySelector('[data-part="lid"]');
  const sclera = svg.querySelector('[data-part="sclera"]');
  const iris = svg.querySelector('[data-part="iris"]');
  const pupil = svg.querySelector('[data-part="pupil"]');
  if (!eye || !lid || !sclera || !iris || !pupil) return null;
  const node = document.importNode(svg, true) as unknown as SVGSVGElement;
  const q = (part: string) => node.querySelector(`[data-part="${part}"]`) as Element;
  return {
    svg: node,
    parts: { thickness: Number(eye.getAttribute('data-thickness')) || 11, lid: q('lid'), sclera: q('sclera'), iris: q('iris'), pupil: q('pupil') },
  };
}

function draw(p: Parts, s: EyeState) {
  const { lid, sclera } = paths(s, p.thickness, 1);
  p.lid.setAttribute('d', lid);
  p.sclera.setAttribute('d', sclera);
  p.iris.setAttribute('transform', `translate(${s.dx.toFixed(1)} ${s.dy.toFixed(1)})`);
  p.pupil.setAttribute('r', (PUPIL_R * s.pr).toFixed(1));
}

/**
 * The logo eye. Inlines a generated icon and moves its eye with the scheduler while brand
 * motion is on; at rest otherwise. Falls back to the static file if the icon cannot load.
 */
export function BrandEye({ src = FAVICON, size = 20, className = '' }: { src?: string; size?: number; className?: string }) {
  const host = useRef<HTMLSpanElement>(null);
  const [parts, setParts] = useState<Parts | null>(null);
  const [failed, setFailed] = useState(false);
  const scheduler = useRef<EyeScheduler | null>(null);
  const { effective } = useMotion();
  const on = effective.categories.brand;
  const { glance, blink, pupil } = effective.brand;
  const pace = effective.pace;

  useEffect(() => {
    let live = true;
    fetchIcon(src)
      .then((text) => {
        if (!live || !host.current) return;
        const inlined = inlineIcon(text, size);
        if (!inlined) throw new Error('not a marked icon');
        host.current.replaceChildren(inlined.svg);
        setParts(inlined.parts);
        setFailed(false);
      })
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, [src, size]);

  useEffect(() => {
    if (!parts) return;
    const s = new EyeScheduler({ flags: { glance: false, blink: false, pupil: false }, onState: (st) => draw(parts, st) });
    draw(parts, REST);
    s.start();
    scheduler.current = s;
    const off = registerEyePlayer((a) => s.play(a));
    return () => {
      off();
      s.stop();
      scheduler.current = null;
    };
  }, [parts]);

  // Declared after the effect above, so a new scheduler gets the current switches at once.
  useEffect(() => {
    scheduler.current?.setFlags({ glance: on && glance, blink: on && blink, pupil: on && pupil });
  }, [parts, on, glance, blink, pupil]);
  useEffect(() => {
    scheduler.current?.setPauseScale(effective.pauseScale);
  }, [parts, effective.pauseScale]);
  useEffect(() => {
    scheduler.current?.setPace(pace);
  }, [parts, pace]);

  return (
    <span
      className={`inline-flex shrink-0 ${className}`}
      style={{ width: size, height: size }}
      data-testid="brand-eye"
      data-eye={parts ? 'live' : failed ? 'fallback' : 'loading'}
    >
      {failed ? <img src={staticIcon(src)} width={size} height={size} alt="" /> : <span ref={host} className="inline-flex" />}
    </span>
  );
}
