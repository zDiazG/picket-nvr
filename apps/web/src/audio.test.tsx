import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HlsPlayer } from './components/HlsPlayer.tsx';
import { clearAudioPreference, getAudioPreference, reloadAudioPreference, setAudioCamera } from './lib/audio.ts';
import { instances, resetHls } from './test/hls-mock.ts';

vi.mock('hls.js', async () => {
  const m = await import('./test/hls-mock.ts');
  return { default: m.FakeHls };
});

const KEY = 'picket.audio';

beforeEach(() => {
  resetHls();
  localStorage.clear();
  reloadAudioPreference();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function videos(container: HTMLElement): HTMLVideoElement[] {
  return Array.from(container.querySelectorAll('video'));
}

/** The n-th video of a container; fails the test when it is missing. */
function video(container: HTMLElement, index = 0): HTMLVideoElement {
  const el = videos(container)[index];
  if (!el) throw new Error(`no video at index ${index}`);
  return el;
}

/** Waits until the player has loaded hls.js and created instance n (the import is asynchronous). */
async function hlsReady(n = 0) {
  await vi.waitFor(() => expect(instances[n]).toBeDefined());
}

/** The n-th HLS instance created by the player under test. */
function hlsAt(index = 0) {
  const hls = instances[index];
  if (!hls) throw new Error(`no hls instance at index ${index}`);
  return hls;
}

describe('sound control', () => {
  it('starts with sound off: no volume slider and the video muted', () => {
    const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    const button = screen.getByRole('button', { name: 'Sound' });
    expect(button).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('slider', { name: 'Volume' })).toBeNull();
    expect(video(container).muted).toBe(true);
  });

  it('turning sound on shows the slider and unmutes; turning it off removes the slider', () => {
    const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    const button = screen.getByRole('button', { name: 'Sound' });

    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('slider', { name: 'Volume' })).toBeInTheDocument();
    expect(video(container).muted).toBe(false);

    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('slider', { name: 'Volume' })).toBeNull();
    expect(video(container).muted).toBe(true);
  });

  it('keeps the volume while sound is off, and survives a reload', () => {
    const first = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    fireEvent.click(screen.getByRole('button', { name: 'Sound' }));
    fireEvent.change(screen.getByRole('slider', { name: 'Volume' }), { target: { value: '0.4' } });
    expect(JSON.parse(localStorage.getItem(KEY) ?? '{}')).toEqual({ camera: 'cam01', volume: 0.4 });
    first.unmount();

    // A reload: the module state is rebuilt from storage.
    reloadAudioPreference();
    render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    expect(screen.getByRole('button', { name: 'Sound' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('slider', { name: 'Volume' })).toHaveValue('0.4');
  });

  it('gives sound to one camera at a time', () => {
    const { container } = render(
      <>
        <HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />
        <HlsPlayer src="/cam02/index.m3u8" live audioId="cam02" />
      </>,
    );
    const first = video(container, 0);
    const second = video(container, 1);
    const buttons = screen.getAllByRole('button', { name: 'Sound' });
    const [b1, b2] = buttons;
    if (!b1 || !b2) throw new Error('expected two sound buttons');

    fireEvent.click(b1);
    expect(first.muted).toBe(false);
    expect(second.muted).toBe(true);

    fireEvent.click(b2);
    expect(getAudioPreference().camera).toBe('cam02');
    expect(first.muted).toBe(true);
    expect(second.muted).toBe(false);
    expect(b1).toHaveAttribute('aria-pressed', 'false');
    expect(b2).toHaveAttribute('aria-pressed', 'true');
  });

  it('falls back to muted when the browser blocks sound, and a click enables it', async () => {
    // A reload: sound was on for cam01 before, and the browser now needs a gesture.
    setAudioCamera('cam01');
    let refuse = true;
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      if (refuse && !this.muted) {
        refuse = false;
        return Promise.reject(new DOMException('blocked', 'NotAllowedError'));
      }
      return Promise.resolve();
    });

    const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    await hlsReady();
    act(() => hlsAt().emit('hlsManifestParsed', {}));

    const button = await screen.findByRole('button', { name: 'Sound' });
    await waitFor(() => expect(button).toHaveAttribute('title', 'The browser blocked sound. Select to enable it.'));
    expect(button).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('slider', { name: 'Volume' })).toBeNull();
    expect(video(container).muted).toBe(true);

    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-pressed', 'true'));
    expect(video(container).muted).toBe(false);
    expect(screen.getByRole('slider', { name: 'Volume' })).toBeInTheDocument();
  });

  it('enables blocked sound on the first gesture anywhere on the page', async () => {
    setAudioCamera('cam01');
    let refuse = true;
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      if (refuse && !this.muted) {
        refuse = false;
        return Promise.reject(new DOMException('blocked', 'NotAllowedError'));
      }
      return Promise.resolve();
    });

    render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    await hlsReady();
    act(() => hlsAt().emit('hlsManifestParsed', {}));
    const button = await screen.findByRole('button', { name: 'Sound' });
    await waitFor(() => expect(button).toHaveAttribute('title', 'The browser blocked sound. Select to enable it.'));

    fireEvent.click(document.body);
    await waitFor(() => expect(button).toHaveAttribute('aria-pressed', 'true'));
  });

  it('clearing the preference (sign-out or a new sign-in) turns sound off and volume back to full', () => {
    setAudioCamera('cam01');
    render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    expect(screen.getByRole('button', { name: 'Sound' })).toHaveAttribute('aria-pressed', 'true');

    act(() => clearAudioPreference());
    expect(screen.getByRole('button', { name: 'Sound' })).toHaveAttribute('aria-pressed', 'false');
    expect(localStorage.getItem(KEY)).toBeNull();
    expect(getAudioPreference()).toEqual({ camera: null, volume: 1 });
  });

  it('players without audioId keep the muted prop and show no sound control', () => {
    const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live />);
    expect(screen.queryByRole('button', { name: 'Sound' })).toBeNull();
    expect(video(container).muted).toBe(true);
  });
});

describe('sound icon on the picture', () => {
  it('shows the volume as a percentage next to the slider', () => {
    render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    fireEvent.click(screen.getByRole('button', { name: 'Sound' }));
    fireEvent.change(screen.getByRole('slider', { name: 'Volume' }), { target: { value: '0.4' } });
    expect(screen.getByText('40%')).toBeInTheDocument();
  });

  it('stays dimly visible while muted, and is fully visible when the pointer moves over the player', () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
      const box = screen.getByRole('button', { name: 'Sound' }).parentElement as HTMLElement;
      expect(box).toHaveClass('opacity-60');
      fireEvent.pointerMove(container.firstElementChild as Element);
      expect(box).toHaveClass('opacity-100');
      act(() => void vi.advanceTimersByTime(2600));
      expect(box).toHaveClass('opacity-60');
    } finally {
      vi.useRealTimers();
    }
  });

  it('fades out when sound is on and the pointer rests, and comes back on movement', () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
      const button = screen.getByRole('button', { name: 'Sound' });
      fireEvent.click(button);
      const box = button.parentElement as HTMLElement;
      act(() => void vi.advanceTimersByTime(2600));
      expect(box).toHaveClass('opacity-0');
      fireEvent.pointerMove(container.firstElementChild as Element);
      expect(box).toHaveClass('opacity-100');
    } finally {
      vi.useRealTimers();
    }
  });

  it('has no dark box around the icon', () => {
    render(<HlsPlayer src="/cam01/index.m3u8" live audioId="cam01" />);
    const box = screen.getByRole('button', { name: 'Sound' }).parentElement as HTMLElement;
    expect(box.className).not.toMatch(/\bbg-/);
  });
});
