import { useMemo } from 'react';
import { useResource } from './components/ResourceState';

type CadSystem = { id: string; label: string; aliases: string[]; hasWorker: boolean };

const systemToken = (value: string) => value.toLowerCase().replace(/[^a-z0-9]/g, '');

export function useCadSystemCatalog() {
  const { data } = useResource<CadSystem[]>('/workers/cad-systems');
  return useMemo(() => {
    const systems = data ?? [];
    const labels = new Map<string, string>();
    for (const system of systems) {
      for (const name of [system.id, system.label, ...system.aliases]) {
        labels.set(systemToken(name), system.label);
      }
    }
    return {
      systems,
      label: (value?: string | null) =>
        value ? (labels.get(systemToken(value)) ?? value.trim()) : '',
    };
  }, [data]);
}
