// The local picker needs one format per CAD system and extension. The server
// chooses the processing endpoint when the job is dispatched.
export function uniqueWorkerFormats<
  T extends { cadSystem: string; cadSystemId?: string; sourceExtensions: string[] },
>(formats: T[]): T[] {
  const seen = new Set<string>();
  return formats.flatMap((format) => {
    const system = format.cadSystemId || format.cadSystem.toLowerCase().replace(/[^a-z0-9]/g, '');
    const sourceExtensions = format.sourceExtensions.filter((extension) => {
      const key = system + extension.toLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    return sourceExtensions.length ? [{ ...format, sourceExtensions }] : [];
  });
}
