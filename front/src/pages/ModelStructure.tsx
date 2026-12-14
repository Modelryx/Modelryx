import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  Box,
  Boxes,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Ellipsis,
  Eye,
  EyeOff,
  Search,
  X,
} from 'lucide-react';
import type { ModelryxBomItem, ModelryxViewer } from '../viewer';
import type { PreviewRecord } from './PreviewPanels';

export function ModelStructure({
  nodes,
  links,
  viewer,
  selected,
  modelName,
  close,
  openMenu,
  refresh,
}: {
  nodes: Map<string, ModelryxBomItem>;
  links: Map<string, PreviewRecord>;
  viewer: ModelryxViewer | null;
  selected: string[];
  modelName: string;
  close: () => void;
  openMenu: (item: ModelryxBomItem, x: number, y: number, target: HTMLElement) => void;
  refresh: () => void;
}) {
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState(new Set<string>());
  const tree = useRef<HTMLDivElement>(null);
  const byParent = useMemo(() => {
    const parents = new Map<string, ModelryxBomItem[]>();
    nodes.forEach((item) => {
      const id = item.parentOccurrenceId;
      const key = id && id !== item.occurrenceId && nodes.has(id) ? id : '';
      if (!parents.has(key)) parents.set(key, []);
      parents.get(key)!.push(item);
    });
    return parents;
  }, [nodes]);
  useEffect(() => {
    const roots = byParent.get('') ?? [];
    setExpanded(
      new Set(
        roots.flatMap((root) => [
          root.occurrenceId,
          ...(byParent.get(root.occurrenceId) ?? []).map((item) => item.occurrenceId),
        ])
      )
    );
  }, [byParent]);
  useEffect(() => {
    if (!selected.length) return;
    setExpanded((current) => {
      const next = new Set(current);
      for (const id of selected) {
        let parent = nodes.get(id)?.parentOccurrenceId;
        const seen = new Set<string>();
        while (parent && !seen.has(parent)) {
          seen.add(parent);
          next.add(parent);
          parent = nodes.get(parent)?.parentOccurrenceId;
        }
      }
      return next;
    });
    const frame = requestAnimationFrame(() =>
      tree.current?.querySelector('.is-selected')?.scrollIntoView?.({ block: 'nearest' })
    );
    return () => cancelAnimationFrame(frame);
  }, [selected, nodes]);
  const term = query.trim().toLowerCase();
  const matches = term
    ? [...nodes.values()].filter((item) => {
        const linked = links.get(item.occurrenceId)?.node;
        return [
          item.name,
          item.partId,
          linked?.child_item.item_number,
          linked?.child_item.name,
          linked?.reference_designator,
        ].some((value) => value?.toLowerCase().includes(term));
      })
    : null;
  const renderList = (items: ModelryxBomItem[]): ReactNode => (
    <ul>
      {items.map((item) => {
        const id = item.occurrenceId;
        const children = !matches && byParent.get(id);
        const open = expanded.has(id);
        const visible = viewer?.isOccurrenceVisible(id);
        const chosen = selected.includes(id);
        const link = links.get(id)?.node;
        const label = link?.child_item.name || item.name;
        const Icon = byParent.has(id) ? Boxes : Box;
        const menu = (button: HTMLElement) => {
          const rect = button.getBoundingClientRect();
          openMenu(item, rect.left, rect.bottom, button);
        };
        return (
          <li key={id}>
            <div className="model-node" data-selected={chosen}>
              {children ? (
                <button
                  aria-label={(open ? 'Collapse ' : 'Expand ') + label}
                  aria-expanded={open}
                  onClick={() =>
                    setExpanded((current) => {
                      const next = new Set(current);
                      if (open) next.delete(id);
                      else next.add(id);
                      return next;
                    })
                  }
                >
                  {open ? <ChevronDown /> : <ChevronRight />}
                </button>
              ) : (
                <span />
              )}
              <button
                className={'node-label' + (chosen ? ' is-selected' : '')}
                aria-pressed={chosen}
                data-hidden={visible === false}
                title={[
                  item.name,
                  link?.child_item.item_number,
                  link?.reference_designator,
                  item.revision && 'Rev ' + item.revision,
                ]
                  .filter(Boolean)
                  .join(' · ')}
                onClick={(event) =>
                  event.ctrlKey || event.metaKey
                    ? viewer?.toggleOccurrence(id)
                    : viewer?.selectOccurrence(id)
                }
                onDoubleClick={() => viewer?.fitSelection()}
                onContextMenu={(event) => {
                  event.preventDefault();
                  openMenu(item, event.clientX, event.clientY, event.currentTarget);
                }}
                onKeyDown={(event) => {
                  if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
                    event.preventDefault();
                    menu(event.currentTarget);
                  }
                }}
              >
                <Icon />
                <span>
                  {label}
                  {link && link.quantity > 1 ? ' × ' + link.quantity : ''}
                  {link?.reference_designator && ' · ' + link.reference_designator}
                </span>
              </button>
              <button
                disabled={visible === undefined}
                aria-label={(visible === false ? 'Show ' : 'Hide ') + label}
                title={visible === undefined ? 'No mapped geometry' : visible ? 'Hide' : 'Show'}
                onClick={() => {
                  if (visible) viewer?.hideOccurrence(id);
                  else viewer?.showOccurrence(id);
                  refresh();
                }}
              >
                {visible === false ? <EyeOff /> : <Eye />}
              </button>
              <button
                aria-label={'Actions for ' + label}
                aria-haspopup="menu"
                onClick={(e) => menu(e.currentTarget)}
              >
                <Ellipsis />
              </button>
            </div>
            {children && open && renderList(children)}
          </li>
        );
      })}
    </ul>
  );
  return (
    <aside className="model-structure" aria-label="Preview model navigation">
      <header className="pane-title">
        <Boxes /> Structure
        <button
          title="Expand all"
          aria-label="Expand all"
          disabled={!!term}
          onClick={() => setExpanded(new Set(byParent.keys()))}
        >
          <ChevronsUpDown />
        </button>
        <button
          title="Collapse all"
          aria-label="Collapse all"
          disabled={!!term}
          onClick={() => setExpanded(new Set())}
        >
          <ChevronsDownUp />
        </button>
        <button aria-label="Close structure" onClick={close}>
          <X />
        </button>
      </header>
      <label className="model-filter">
        <Search />
        <input
          aria-label="Filter structure"
          type="search"
          placeholder="Find component"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </label>
      <div ref={tree} className="model-nodes">
        {matches && !matches.length ? (
          <p className="muted">No matching components.</p>
        ) : byParent.has('') ? (
          renderList(matches ?? byParent.get('')!)
        ) : (
          <button className="panel-action" onClick={() => viewer?.fitAll()}>
            <Box />
            {modelName}
          </button>
        )}
      </div>
    </aside>
  );
}
