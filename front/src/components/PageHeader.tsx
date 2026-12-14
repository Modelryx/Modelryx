import type { ReactNode } from 'react';

/**
 * The one page header: title, an optional one-line description and the page's actions on the
 * same row. Pages use it so every screen starts the same way and the content starts high.
 */
export function PageHeader({
  title,
  description,
  actions,
  badge,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  badge?: ReactNode;
}) {
  return (
    <header className="page-head">
      <div className="page-head-text">
        <h1>
          {title}
          {badge}
        </h1>
        {description && <p className="page-head-description">{description}</p>}
      </div>
      {actions && <div className="page-head-actions">{actions}</div>}
    </header>
  );
}
