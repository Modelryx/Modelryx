import type { ReactNode } from 'react';
import { RefreshCw } from 'lucide-react';
import { Button } from '../../components/Button';

export function AdminHeading({
  title,
  description,
  loading,
  refresh,
  children,
}: {
  title: string;
  description?: string;
  loading: boolean;
  refresh: () => Promise<void>;
  children?: ReactNode;
}) {
  return (
    <div className="admin-panel-heading">
      <div>
        <h2>{title}</h2>
        {description && <p>{description}</p>}
      </div>
      <div className="admin-actions">
        <Button variant="secondary" disabled={loading} onClick={() => void refresh()}>
          <RefreshCw size={15} />
          Refresh
        </Button>
        {children}
      </div>
    </div>
  );
}
