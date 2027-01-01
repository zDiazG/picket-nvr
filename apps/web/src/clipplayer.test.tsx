import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ClipPlayer } from './components/ClipPlayer.tsx';

describe('ClipPlayer', () => {
  it('plays the clip file with the browser controls and its sound, not muted', () => {
    const mediaRef = vi.fn();
    render(<ClipPlayer src="/api/v1/media/x" start={Date.parse('2026-11-14T06:00:00Z')} at={Date.parse('2026-11-14T06:00:10Z')} mediaRef={mediaRef} onTime={() => {}} onFailure={() => {}} />);
    const video = screen.getByLabelText('Clip') as HTMLVideoElement;
    expect(video.controls).toBe(true);
    expect(video.muted).toBe(false);
    expect(video).toHaveAttribute('src', '/api/v1/media/x');
    expect(mediaRef).toHaveBeenCalledWith(video);
  });
});
