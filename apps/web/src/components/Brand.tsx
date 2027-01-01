import { BrandEye } from './BrandEye.tsx';

export function Brand() {
  return (
    <span className="inline-flex items-center gap-2 font-semibold tracking-tight">
      <BrandEye size={22} />
      Picket
    </span>
  );
}
