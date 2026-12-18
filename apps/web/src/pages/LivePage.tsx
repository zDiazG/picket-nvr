import { useLiveWall } from '../hooks/useLiveWall.ts';
import { useVariant } from '../hooks/useVariant.ts';
import { LiveGridView } from '../views/LiveGridView.tsx';

export function LivePage() {
  const variant = useVariant();
  return <LiveGridView {...useLiveWall()} focusWall={variant === 'workspace'} />;
}
