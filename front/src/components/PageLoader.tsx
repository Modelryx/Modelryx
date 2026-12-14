import { Component, Suspense, type ErrorInfo, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Button } from './Button';

/** Placeholder shown while a page's code or data loads. */
export function PageLoading({ label = 'Loading…' }: { label?: string }) {
  return (
    <p className="page-loading" role="status">
      {label}
    </p>
  );
}

type BoundaryProps = { children: ReactNode; resetKey?: string };
type BoundaryState = { error: Error | null };

/**
 * Catch a page that fails to render or whose code fails to download (for example after a
 * new version is deployed), so the rest of the app keeps working.
 */
export class PageErrorBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): BoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Page failed to render', error, info.componentStack);
  }

  componentDidUpdate(previous: BoundaryProps) {
    if (this.state.error && previous.resetKey !== this.props.resetKey)
      this.setState({ error: null });
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const chunkFailed =
      /dynamically imported module|Importing a module script failed|Loading chunk/i.test(
        error.message
      );
    return (
      <div className="page-error" role="alert">
        <h1>{chunkFailed ? 'This page could not be loaded' : 'Something went wrong'}</h1>
        <p>
          {chunkFailed
            ? 'A newer version of Modelryx may be available. Reload to get it.'
            : 'This page hit an unexpected error. Reload to try again.'}
        </p>
        <div className="page-error-actions">
          <Button onClick={() => window.location.reload()}>Reload</Button>
          <Link to="/">Return home</Link>
        </div>
      </div>
    );
  }
}

/** A page loaded on demand: loading placeholder plus error boundary. */
export function LazyPage({
  children,
  label,
  resetKey,
}: {
  children: ReactNode;
  label?: string;
  resetKey?: string;
}) {
  return (
    <PageErrorBoundary resetKey={resetKey}>
      <Suspense fallback={<PageLoading label={label} />}>{children}</Suspense>
    </PageErrorBoundary>
  );
}
