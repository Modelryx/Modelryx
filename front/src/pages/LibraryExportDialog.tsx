import { downloadManagedFile } from '../api';
import { ExportDialog, type ExportFormat } from '../components/ExportDialog';

/** As on the server. */
const MAX_ITEMS = 10_000;

/** The name has the day of the person, not that of the server. */
function fileName(format: ExportFormat) {
  const now = new Date();
  const day = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
    .map((part) => String(part).padStart(2, '0'))
    .join('-');
  return `Library_${day}.${format}`;
}

export function LibraryExportDialog({
  search,
  total,
  onClose,
}: {
  /** The search request of the list on the screen. */
  search: Record<string, unknown>;
  total: number;
  onClose: () => void;
}) {
  const tooMany = total > MAX_ITEMS;
  const items = `${total.toLocaleString()} ${total === 1 ? 'item' : 'items'}`;
  return (
    <ExportDialog
      title="Export list"
      description={
        tooMany
          ? `This list has ${items}, and a file can have ${MAX_ITEMS.toLocaleString()}. Filter it more.`
          : 'All pages of the list, with the current search, filters and order.'
      }
      submitLabel={`Export ${items}`}
      disabled={tooMany}
      download={(format) =>
        downloadManagedFile('/api/v1/search/export', fileName(format), { ...search, format })
      }
      onClose={onClose}
    />
  );
}
