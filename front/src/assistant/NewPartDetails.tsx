import { useState } from 'react';
import { Link } from 'react-router-dom';
import { downloadManagedFile } from '../api';
import { Button } from '../components/Button';
import { draftProgress, usePartDraft, type NewPartSize } from '../part-drafts';

/** Every size of a prepared part. The ones that the user did not give are marked. */
export function NewPartSizes({ sizes, leftOut }: { sizes: NewPartSize[]; leftOut: string[] }) {
  return (
    <>
      <table className="assistant-new-part">
        <thead>
          <tr>
            <th scope="col">Size</th>
            <th scope="col">Value</th>
          </tr>
        </thead>
        <tbody>
          {sizes.map((size, index) => (
            <tr key={`${index}-${size.label}`}>
              <th scope="row">{size.label}</th>
              <td>
                {size.value}
                {size.assumed && <span className="assistant-proposal-assumed">assumed</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {leftOut.length > 0 && <p>Not included: {leftOut.join(', ')}. Add it in the CAD system.</p>}
    </>
  );
}

/** Follows a confirmed part until it is built, and leads to its page. */
export function NewPartProgress({ draftId }: { draftId: string }) {
  const { draft, error } = usePartDraft(draftId);
  const [downloadError, setDownloadError] = useState('');

  if (error && !draft) return <p className="assistant-error">{error}</p>;
  const source = draft?.files.source;
  return (
    <>
      <p role="status">{draftProgress(draft)}</p>
      {draft && source && (
        <div className="assistant-proposal-actions">
          <Link className="button button--primary button-link" to={`/new-parts/${draftId}`}>
            {draft.can_check_in ? 'Look at it and check it in' : 'Look at the part'}
          </Link>
          <Button
            type="button"
            variant="secondary"
            onClick={() =>
              downloadManagedFile(source.url, draft.file_name).catch((failure: Error) =>
                setDownloadError(failure.message)
              )
            }
          >
            Download CAD file
          </Button>
        </div>
      )}
      {(error || downloadError) && <p className="assistant-error">{error || downloadError}</p>}
    </>
  );
}
