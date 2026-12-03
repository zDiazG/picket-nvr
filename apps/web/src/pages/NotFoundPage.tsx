import { Link } from 'react-router-dom';
import { PageTitle } from '../components/ResourceView.tsx';
import { useT } from '../i18n/index.ts';

/** Also shown for a page the user's role may not open, so the route does not reveal it. */
export function NotFoundPage() {
  const t = useT();
  return (
    <>
      <PageTitle>{t('notFound.title')}</PageTitle>
      <p className="text-muted">{t('notFound.body')}</p>
      <Link to="/" className="mt-2 inline-block text-accent hover:underline">{t('notFound.back')}</Link>
    </>
  );
}
