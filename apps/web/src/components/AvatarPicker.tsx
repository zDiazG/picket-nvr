import { useEffect, useMemo, useRef, useState } from 'react';
import { deleteMyAvatar } from '../api/client.ts';
import { useAppearance } from '../appearance/provider.tsx';
import { useAuth } from '../auth.tsx';
import { useT } from '../i18n/index.ts';
import { hash32, avatarValue, designUrl, parseAvatar, pickerOptions, randomSeed, type Style } from '../lib/avatar.ts';
import { markAvatarChanged } from '../lib/avatar-picture.ts';
import type { MessageKey } from '../i18n/index.ts';
import { Avatar } from './Avatar.tsx';
import { AvatarCrop } from './AvatarCrop.tsx';
import { Icon } from './Icon.tsx';

/** A picture larger than this is refused before it is decoded. */
const MAX_SOURCE_BYTES = 20 * 1024 * 1024;
const STYLE_LABEL: Record<Style, MessageKey> = {
  mosaic: 'avatar.style.mosaic',
  shapes: 'avatar.style.shapes',
  rings: 'avatar.style.rings',
  orb: 'avatar.style.orb',
};
/** The grid has the default design and eleven generated ones. */
const DESIGNS = 11;

/** The first grid of a user: seeds drawn from the user's id, so it is the same each visit until Shuffle. */
function initialSeeds(userId: string): string[] {
  return Array.from({ length: DESIGNS }, (_, i) => hash32(`${userId}:${i}`).toString(36));
}

/**
 * The account's picture: a grid of designs (the default first), Shuffle for new ones, and an uploaded picture
 * that is cropped in this browser before it is sent.
 */
export function AvatarPicker() {
  const t = useT();
  const { state } = useAuth();
  const { settings, saveUserSettings, storeUserSettings } = useAppearance();
  const me = state.status === 'ready' ? state.me : null;
  const userId = me?.id ?? '';
  const [shuffled, setShuffled] = useState<string[] | null>(null);
  const [source, setSource] = useState<ImageBitmap | null>(null);
  const [error, setError] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const seeds = useMemo(() => shuffled ?? initialSeeds(userId), [shuffled, userId]);
  const current = parseAvatar(settings?.avatar);
  const hasPicture = settings?.avatar === 'image';

  // The decoded picture is released when the crop closes, whether or not it was saved.
  useEffect(() => () => source?.close(), [source]);

  if (!me) return null;

  async function choose(value: string | null) {
    setError(null);
    try {
      await saveUserSettings({ avatar: value });
    } catch {
      setError(t('avatar.saveFailed'));
    }
  }

  async function removePicture() {
    setError(null);
    try {
      storeUserSettings(await deleteMyAvatar());
      markAvatarChanged();
    } catch {
      setError(t('avatar.saveFailed'));
    }
  }

  async function pickFile(list: FileList | null) {
    const picked = list?.[0];
    if (!picked) return;
    setError(null);
    if (!picked.type.startsWith('image/')) {
      setError(t('avatar.notPicture'));
      return;
    }
    if (picked.size > MAX_SOURCE_BYTES) {
      setError(t('avatar.tooLargeSource'));
      return;
    }
    try {
      setSource(await createImageBitmap(picked));
    } catch {
      setError(t('avatar.notPicture'));
    }
  }

  const cells = [
    { key: 'default', label: t('avatar.default'), value: null as string | null, selected: current.kind === 'default', style: null as Style | null, seed: '' },
    ...pickerOptions(seeds.slice(0, DESIGNS)).map((o, i) => {
      const selected = current.kind === 'generated' && current.style === o.style && current.seed === o.seed;
      return {
        key: `${o.style}-${o.seed}`,
        label: t('avatar.option', { style: t(STYLE_LABEL[o.style]), n: i + 1 }),
        value: avatarValue(o.style, o.seed),
        selected,
        style: o.style,
        seed: o.seed,
      };
    }),
  ];

  return (
    <div className="stack-3">
      <div className="flex items-center gap-4">
        <Avatar userId={userId} value={settings?.avatar} size={72} />
        <p className="text-sm text-muted">{t('avatar.hint')}</p>
      </div>
      <div role="group" aria-label={t('avatar.title')} className="grid grid-cols-4 gap-2 sm:grid-cols-6">
        {cells.map((c) => (
          <button
            key={c.key}
            type="button"
            aria-pressed={c.selected}
            aria-label={c.label}
            title={c.label}
            onClick={() => void choose(c.value)}
            className={`flex min-h-14 items-center justify-center rounded-md border p-1 hover:bg-panel2 ${c.selected ? 'border-accent ring-2 ring-accent' : 'border-line'}`}
          >
            {c.style ? (
              <img src={designUrl(c.style, c.seed)} alt="" width={44} height={44} draggable={false} className="h-11 w-11 rounded-full" />
            ) : (
              <Avatar userId={userId} value={null} size={44} />
            )}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn min-h-11" onClick={() => setShuffled(Array.from({ length: DESIGNS }, () => randomSeed()))}>
          <Icon name="shuffle" />
          {t('avatar.shuffle')}
        </button>
        <button type="button" className="btn min-h-11" onClick={() => file.current?.click()}>
          <Icon name="upload" />
          {t('avatar.upload')}
        </button>
        <input
          ref={file}
          type="file"
          accept="image/*"
          tabIndex={-1}
          aria-hidden="true"
          className="sr-only"
          onChange={(e) => {
            void pickFile(e.target.files);
            e.target.value = '';
          }}
        />
        {hasPicture && (
          <button type="button" className="btn min-h-11" onClick={() => void removePicture()}>
            {t('avatar.remove')}
          </button>
        )}
      </div>
      {error && <p role="alert" className="text-xs text-danger">{error}</p>}
      {source && <AvatarCrop source={source} onClose={() => setSource(null)} />}
    </div>
  );
}
