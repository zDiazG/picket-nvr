import { defaultDesign, designUrl, parseAvatar } from '../lib/avatar.ts';
import { useOwnPicture } from '../lib/avatar-picture.ts';

/**
 * A user's avatar: the uploaded picture, or a generated design. Without a choice the design comes from the
 * user's id. The picture is decorative here (the name sits beside it), so the image has no alternative text.
 */
export function Avatar({ userId, value, size, className = '' }: { userId: string; value: string | null | undefined; size: number; className?: string }) {
  const choice = parseAvatar(value);
  const picture = useOwnPicture(choice.kind === 'image');
  const design = choice.kind === 'generated' ? choice : { kind: 'default' as const, ...defaultDesign(userId) };
  const src = picture ?? designUrl(design.style, design.seed);
  return (
    <img
      src={src}
      alt=""
      width={size}
      height={size}
      draggable={false}
      className={`shrink-0 rounded-full bg-panel2 object-cover ${className}`}
      style={{ width: size, height: size }}
    />
  );
}
