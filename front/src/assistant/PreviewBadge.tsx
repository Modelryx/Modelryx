import { useResource } from '../components/ResourceState';

type ReleaseStatus = { release_stage?: 'preview' | 'general' };

/**
 * S10: Ask Modelryx is labelled Preview until every pilot release gate passes and the
 * deployment sets MODELRYX_AI_RELEASE_STAGE=general. While the status is unknown the label
 * stays, so a failed status call never hides it.
 */
export function PreviewBadge() {
  const status = useResource<ReleaseStatus>('/ai/status');
  if (status.data?.release_stage === 'general') return null;
  return (
    <span
      className="assistant-preview-badge"
      title="Ask Modelryx is in pilot. Check important answers against their cited sources."
    >
      Preview
    </span>
  );
}
