/**
 * Still pictures of clip files, taken in the browser. A clip is read only as far as its first
 * picture, a few at a time, and each picture is kept for the page's life, so a list of clips
 * costs the host one short read per clip and never a transcode.
 */

const WIDTH = 320;
const MAX_RUNNING = 2;
const GIVE_UP_MS = 15_000;
/** The picture is taken this far into the clip, past any black first frame. */
const AT_SECONDS = 0.5;

const pictures = new Map<string, string>();
const waiting = new Map<string, Promise<string | null>>();
const queue: Array<() => void> = [];
let running = 0;

export const cachedPicture = (url: string): string | null => pictures.get(url) ?? null;

function drain(): void {
  while (running < MAX_RUNNING && queue.length > 0) {
    running += 1;
    queue.shift()?.();
  }
}

function capture(url: string): Promise<string | null> {
  return new Promise((resolve) => {
    const video = document.createElement('video');
    video.muted = true;
    video.preload = 'metadata';
    video.playsInline = true;
    const finish = (picture: string | null) => {
      window.clearTimeout(timer);
      video.removeAttribute('src');
      video.load();
      resolve(picture);
    };
    const timer = window.setTimeout(() => finish(null), GIVE_UP_MS);
    video.addEventListener('error', () => finish(null), { once: true });
    video.addEventListener('loadedmetadata', () => {
      video.currentTime = Math.min(AT_SECONDS, Math.max(0, (video.duration || 0) / 2));
    }, { once: true });
    video.addEventListener('seeked', () => {
      try {
        const height = Math.round((WIDTH * video.videoHeight) / Math.max(1, video.videoWidth)) || 180;
        const canvas = document.createElement('canvas');
        canvas.width = WIDTH;
        canvas.height = height;
        canvas.getContext('2d')?.drawImage(video, 0, 0, WIDTH, height);
        finish(canvas.toDataURL('image/jpeg', 0.75));
      } catch {
        finish(null);
      }
    }, { once: true });
    video.src = url;
  });
}

/** The picture of a clip file: from the cache, or taken now (at most two at a time). Null when it cannot be read. */
export function pictureOf(url: string): Promise<string | null> {
  const known = pictures.get(url);
  if (known) return Promise.resolve(known);
  const pending = waiting.get(url);
  if (pending) return pending;
  const job = new Promise<string | null>((resolve) => {
    queue.push(() => {
      capture(url).then((picture) => {
        if (picture) pictures.set(url, picture);
        waiting.delete(url);
        running -= 1;
        resolve(picture);
        drain();
      });
    });
    drain();
  });
  waiting.set(url, job);
  return job;
}
