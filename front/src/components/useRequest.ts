import { useState } from 'react';

/** Runs a request of a form or dialog: with its error next to the buttons. */
export function useRequest() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await action();
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Something went wrong. Try again.');
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, run };
}

/** False when the text could not be copied and has to be shown instead. */
export async function copyText(text: string): Promise<boolean> {
  try {
    // Browsers offer the clipboard only on HTTPS and localhost.
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
