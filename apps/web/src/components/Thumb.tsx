import { useEffect, useRef, useState, type ReactNode } from 'react';
import { cachedPicture, pictureOf } from '../lib/thumbs.ts';

/** A clip's still picture, taken once the box is near the screen. Until then, or when it cannot be read, a plain dark box. */
export function Thumb({ url, className = '', children }: { url: string; className?: string; children?: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [picture, setPicture] = useState<string | null>(() => cachedPicture(url));

  useEffect(() => {
    const el = box.current;
    if (picture || !el || typeof IntersectionObserver === 'undefined') return;
    let alive = true;
    const watch = new IntersectionObserver(([entry]) => {
      if (!entry?.isIntersecting) return;
      watch.disconnect();
      void pictureOf(url).then((found) => {
        if (alive) setPicture(found);
      });
    }, { rootMargin: '160px' });
    watch.observe(el);
    return () => {
      alive = false;
      watch.disconnect();
    };
  }, [url, picture]);

  return (
    <div ref={box} className={`relative overflow-hidden bg-[#070a0c] ${className}`}>
      {picture ? (
        <img src={picture} alt="" className="absolute inset-0 h-full w-full object-cover" />
      ) : (
        <span aria-hidden="true" className="absolute inset-0 grid place-items-center text-white/15">
          <svg viewBox="0 0 24 24" width="32%" height="32%" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round">
            <path d="M3 6h18v12H3z M3 10h18 M7 6l2 4 M12 6l2 4 M17 6l2 4" />
          </svg>
        </span>
      )}
      {children}
    </div>
  );
}
