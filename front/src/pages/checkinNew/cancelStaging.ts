import { api, ApiError } from '../../workflow-api';
import type { StagingResult } from './model';

/** Cancels a staging session. One that was cancelled before, for example when the answer got lost, is fine. */
export async function cancelStaging(id: string): Promise<void> {
  try {
    await api(`/staging/${id}`, 'DELETE');
  } catch (reason) {
    if (!(reason instanceof ApiError) || reason.status !== 409) throw reason;
    const staging = await api<StagingResult>(`/staging/${id}`).catch(() => null);
    if (staging?.status !== 'CANCELLED') throw reason;
  }
}
