import { getAudioPreference } from './audio.ts';

let context: AudioContext | null = null;
const gains = new WeakMap<HTMLVideoElement, GainNode>();

function gainFor(video: HTMLVideoElement, audio: AudioContext): GainNode {
  const cached = gains.get(video);
  if (cached) return cached;
  const source = audio.createMediaElementSource(video);
  const gain = audio.createGain();
  source.connect(gain);
  gain.connect(audio.destination);
  gains.set(video, gain);
  return gain;
}

/** Crossfades two already-playing profiles when browser audio is unlocked. */
export async function crossfadeLiveAudio(cameraId: string, from: HTMLVideoElement, to: HTMLVideoElement, durationMs = 150): Promise<boolean> {
  if (getAudioPreference().camera !== cameraId || typeof window.AudioContext !== 'function') return false;
  try {
    context ??= new window.AudioContext();
    await context.resume();
    if (context.state !== 'running') return false;
    const outgoing = gainFor(from, context);
    const incoming = gainFor(to, context);
    from.volume = getAudioPreference().volume;
    to.volume = getAudioPreference().volume;
    from.muted = false;
    to.muted = false;
    const now = context.currentTime;
    const duration = Math.max(0.05, durationMs / 1000);
    outgoing.gain.cancelScheduledValues(now);
    incoming.gain.cancelScheduledValues(now);
    outgoing.gain.setValueAtTime(outgoing.gain.value, now);
    incoming.gain.setValueAtTime(incoming.gain.value, now);
    outgoing.gain.linearRampToValueAtTime(0, now + duration);
    incoming.gain.linearRampToValueAtTime(1, now + duration);
    await new Promise((resolve) => window.setTimeout(resolve, durationMs));
    return true;
  } catch {
    return false;
  }
}
