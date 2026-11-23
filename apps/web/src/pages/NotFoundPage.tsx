import { Link } from 'react-router-dom';
import { PageTitle } from '../components/ResourceView.tsx';

/** Also shown for a page the user's role may not open, so the route does not reveal it. */
export function NotFoundPage() {
  return (
    <>
      <PageTitle>Not found</PageTitle>
      <p className="text-muted">This page does not exist, or your account may not open it.</p>
      <Link to="/" className="mt-2 inline-block text-accent hover:underline">Back to live view</Link>
    </>
  );
}
