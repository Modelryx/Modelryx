import { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, X } from 'lucide-react';
import { THINNEST_MM, type ClashPlace } from '../clash/clashFinder';
import { clashRows, clashText, millimeters, type PartName } from '../clash/clashParts';
import type { Clashes } from './useClashes';
import type { ModelNotes } from './useModelNotes';
import './ClashPanel.css';

const LIMITS = [THINNEST_MM, 0.1, 0.2, 0.5, 1, 2];
/** More rows than anybody reads would only slow the page down. */
const MOST_ROWS = 200;
const MOST_NAMES = 5;
const WRITING = 'Save or cancel the note first';

const count = (n: number, one: string, many = `${one}s`) =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

export function ClashPanel({
  clashes: { open, check, shown, start, stop, toggle, show, back, placeOf, checkable },
  nameOf,
  selected,
  notes,
}: {
  clashes: Clashes;
  nameOf: (component: string) => PartName;
  /** Selected structure items. */
  selected: string[];
  notes: Pick<ModelNotes, 'canWrite' | 'draft' | 'startWritingAt'>;
}) {
  const [thinnest, setThinnest] = useState(THINNEST_MM);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const report = check?.state === 'done' ? check.report : undefined;
  const rows = useMemo(
    () => (report ? clashRows(report.places, nameOf, thinnest) : []),
    [report, nameOf, thinnest]
  );
  if (!open) return null;
  const chosenNow = checkable(selected);
  const places = rows.reduce((sum, row) => sum + row.places.length, 0);
  const chosen = check?.state === 'done' ? check.chosen : undefined;
  const scope =
    check?.state !== 'done'
      ? ''
      : chosen === undefined
        ? `${count(check.parts, 'part')} checked`
        : `only for ${count(chosen, 'selected part')}`;
  const openNames = report ? [...new Set(report.open.map((part) => nameOf(part).name))] : [];
  const namesOf = (place: ClashPlace) =>
    place.components.map((part) => nameOf(part).name).sort() as [string, string];
  // The note keeps the picture as it is when it is saved, so that must stay the same.
  const writing = !!notes.draft;
  const writeNote = (place: ClashPlace) => {
    const target = placeOf(place);
    if (target) notes.startWritingAt(target, clashText(namesOf(place), place));
  };
  const button = (place: ClashPlace, names: [string, string], extra?: string) => (
    <button
      title={writing ? WRITING : 'Show these two parts and where they overlap'}
      disabled={writing}
      aria-pressed={shown === place}
      onClick={() => show(place)}
    >
      <span>
        {names[0]} <em>and</em> {names[1]}
        {extra && <small>{extra}</small>}
      </span>
      <b>{millimeters(place.thickness)}</b>
    </button>
  );
  return (
    <section className="clash-panel" aria-label="Clashes">
      <header>
        <strong>Clashes</strong>
        <label>
          thicker than{' '}
          <select
            aria-label="Smallest overlap to list"
            value={thinnest}
            onChange={(event) => setThinnest(Number(event.target.value))}
          >
            {LIMITS.map((limit) => (
              <option key={limit} value={limit}>
                {limit} mm
              </option>
            ))}
          </select>
        </label>
        <button
          aria-label="Close clashes"
          title={writing ? WRITING : 'Close'}
          disabled={writing}
          onClick={toggle}
        >
          <X />
        </button>
      </header>
      {check?.state === 'running' && (
        <div className="clash-progress">
          <span role="status">
            {check.total
              ? `Checking ${count(check.total, 'pair')} of parts…`
              : 'Preparing the check…'}
          </span>
          <progress
            aria-label="Progress of the check"
            max={check.total || 1}
            value={check.total ? check.done : undefined}
          />
          <button onClick={stop}>Stop</button>
        </div>
      )}
      {check?.state === 'stopped' && <p role="status">The check was stopped.</p>}
      {check?.state === 'failed' && (
        <p role="alert">
          The check could not be finished. The model may be too large for this browser. Hide some
          parts and try again.
        </p>
      )}
      {report && (
        <p role="status">
          {places
            ? `${count(places, 'overlap')} found, ${scope}.`
            : `No overlaps thicker than ${thinnest} mm found, ${scope}.`}
        </p>
      )}
      {rows.length > 0 && (
        <ul>
          {rows.slice(0, MOST_ROWS).map((row) => {
            const several = row.places.length > 1;
            const isExpanded = expanded.has(row.key);
            return (
              <li key={row.key}>
                <div>
                  {several && (
                    <button
                      className="clash-expand"
                      aria-expanded={isExpanded}
                      aria-label={`${isExpanded ? 'Hide' : 'List'} places of ${row.names.join(' and ')}`}
                      onClick={() =>
                        setExpanded((current) => {
                          const next = new Set(current);
                          if (!next.delete(row.key)) next.add(row.key);
                          return next;
                        })
                      }
                    >
                      {isExpanded ? <ChevronDown /> : <ChevronRight />}
                    </button>
                  )}
                  {button(
                    row.places[0],
                    row.names,
                    several ? `${row.places.length.toLocaleString()} places, up to` : undefined
                  )}
                </div>
                {several && isExpanded && (
                  <ul>
                    {row.places.slice(0, MOST_ROWS).map((place) => (
                      <li key={place.components.join('\n')}>{button(place, namesOf(place))}</li>
                    ))}
                  </ul>
                )}
              </li>
            );
          })}
          {rows.length > MOST_ROWS && <li>{count(rows.length - MOST_ROWS, 'more row')}</li>}
        </ul>
      )}
      {shown && (
        <p>
          The overlap is red.{' '}
          {notes.canWrite && !writing && (
            <button onClick={() => writeNote(shown)}>Write a note</button>
          )}{' '}
          {!writing && <button onClick={back}>Back to the picture before</button>}
        </p>
      )}
      {check?.state === 'done' && (
        <>
          {openNames.length > 0 && (
            <p className="clash-warning">
              Not checked, because {openNames.length === 1 ? 'it is' : 'they are'} not closed in the
              3D file: {openNames.slice(0, MOST_NAMES).join(', ')}
              {openNames.length > MOST_NAMES && ` and ${openNames.length - MOST_NAMES} more`}
            </p>
          )}
          {check.report.failed > 0 && (
            <p className="clash-warning">
              {count(check.report.failed, 'pair')} of parts could not be calculated.
            </p>
          )}
          {check.hidden > 0 && <p>{count(check.hidden, 'hidden part')} left out.</p>}
          <p>A quick check of the 3D file. It does not find press fits.</p>
        </>
      )}
      {check && check.state !== 'running' && !writing && (
        <p>
          <button onClick={() => start()}>
            {chosen === undefined ? 'Check again' : 'Check all parts'}
          </button>{' '}
          {chosenNow.length > 0 && (
            <button onClick={() => start(chosenNow)}>
              Check only {chosenNow.length === 1 ? 'the selected part' : 'the selected parts'}
            </button>
          )}
        </p>
      )}
    </section>
  );
}
