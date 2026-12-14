import { Search } from 'lucide-react';

export function ListSearch({
  label,
  placeholder,
  value,
  onChange,
}: {
  label: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="list-search">
      <Search size={16} aria-hidden="true" />
      <input
        type="search"
        aria-label={label}
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}

export function ViewOptions({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { key: string; label: string; count?: number }[];
  value: string;
  onChange: (key: string) => void;
}) {
  return (
    <div role="group" className="view-options" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.key}
          type="button"
          aria-pressed={option.key === value}
          onClick={() => onChange(option.key)}
        >
          {option.label}
          {option.count !== undefined && <span>{option.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function readable(value: string) {
  const words = value
    .replaceAll(/[_.]/g, ' ')
    .toLowerCase()
    .replace(/\bcad\b/g, 'CAD');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function StateLabel({ value }: { value: string }) {
  return (
    <span className="state-label" data-state={value}>
      {readable(value)}
    </span>
  );
}

export function matchesQuery(query: string, ...values: (string | null | undefined)[]) {
  const search = query.trim().toLocaleLowerCase();
  return !search || values.some((value) => value?.toLocaleLowerCase().includes(search));
}

export function shortDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf())
    ? '—'
    : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}
