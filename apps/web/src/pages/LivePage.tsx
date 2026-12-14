import { useLiveWall } from '../hooks/useLiveWall.ts';
import { LiveGridView } from '../views/LiveGridView.tsx';

export function LivePage() {
  return <LiveGridView {...useLiveWall()} />;
}
