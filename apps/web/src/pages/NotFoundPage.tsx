import { Link } from 'react-router-dom';
import { PageHeader } from '../components/PageHeader.tsx';
import { useT } from '../i18n/index.ts';

/** Also shown for a page the user's role may not open, so the route does not reveal it. */
export function NotFoundPage() {
  const t = useT();
  return (
    <>
      <PageHeader>{t('notFound.title')}</PageHeader>
      <p className="text-muted">{t('notFound.body')}</p>
      <Link to="/" className="mt-2 inline-block text-accent hover:underline">{t('notFound.back')}</Link>
    </>
  );
}
