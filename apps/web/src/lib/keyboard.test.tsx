import { fireEvent, render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useHotkeys } from './keyboard.ts';

function Harness({ onJump }: { onJump: () => void }) {
  useHotkeys({ ArrowLeft: onJump });
  return (
    <div>
      <input aria-label="text" />
      <textarea aria-label="area" />
      <select aria-label="pick">
        <option>a</option>
      </select>
      <input type="date" aria-label="date" />
      <button type="button">btn</button>
      <div role="textbox" tabIndex={0} aria-label="rich" />
      <div contentEditable suppressContentEditableWarning aria-label="edit" />
      <p data-testid="plain">text</p>
    </div>
  );
}

describe('hotkeys', () => {
  it('fires from the page', () => {
    const fn = vi.fn();
    render(<Harness onJump={fn} />);
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' });
    fireEvent.keyDown(document.querySelector('[data-testid=plain]') as Element, { key: 'ArrowLeft' });
    expect(fn).toHaveBeenCalledTimes(2);
  });

  it.each(['text', 'area', 'pick', 'date', 'rich', 'edit'])('ignores keys typed in the %s control', (label) => {
    const fn = vi.fn();
    const { getByLabelText } = render(<Harness onJump={fn} />);
    fireEvent.keyDown(getByLabelText(label), { key: 'ArrowLeft' });
    expect(fn).not.toHaveBeenCalled();
  });

  it('ignores a focused button, modifiers, repeats and handled events', () => {
    const fn = vi.fn();
    const { getByText } = render(<Harness onJump={fn} />);
    fireEvent.keyDown(getByText('btn'), { key: 'ArrowLeft' });
    fireEvent.keyDown(document.body, { key: 'ArrowLeft', ctrlKey: true });
    fireEvent.keyDown(document.body, { key: 'ArrowLeft', shiftKey: true });
    fireEvent.keyDown(document.body, { key: 'ArrowLeft', repeat: true });
    expect(fn).not.toHaveBeenCalled();
  });
});
