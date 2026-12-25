import type { AssistantRequestContext, AssistantViewerCommand } from '../api';
import type { AssistantPage } from './AssistantProvider';

/** Starter questions for an open part or assembly revision. */
export function revisionStarters({
  isAssembly,
  selectedOccurrenceId,
  historical,
}: {
  isAssembly: boolean;
  selectedOccurrenceId?: string;
  historical: boolean;
}): string[] {
  return [
    'Summarize this item',
    'What material is this?',
    'What changed from the previous revision?',
    'Show revision history',
    'Which current assemblies use this revision?',
    'Which released assemblies use this revision?',
    'What is affected if I change this revision?',
    ...(isAssembly
      ? [
          'What components are in this assembly?',
          'Export the parts list',
          'How many holes are in this assembly?',
          // Viewer commands act on the current content only.
          ...(historical
            ? []
            : [
                'Highlight modified components',
                'Highlight all bearings',
                'Which parts are not released?',
                'Color by release state',
              ]),
        ]
      : ['Does this part have holes?', 'Find parts with a similar shape']),
    'Find similar parts',
    isAssembly ? 'What tolerances are on the drawing?' : 'Which tolerances are on this part?',
    'Anything unusual about this part?',
    'Check the latest validation result',
    ...(selectedOccurrenceId
      ? ['What is this selected component?', 'Where else is this selected component used?']
      : []),
  ];
}

/**
 * What the item workspace tells Ask Modelryx. A historical content version is answered from
 * the revision's current content (the assistant reads live revisions), so the panel says so,
 * and viewer commands and component selection are left out.
 */
export function revisionAssistantPage({
  itemId,
  revisionId,
  revisionCode,
  itemNumber,
  isAssembly,
  selectedOccurrenceId,
  historicalVersion,
  onViewerAction,
}: {
  itemId: string;
  revisionId: string;
  revisionCode: string;
  itemNumber: string;
  isAssembly: boolean;
  selectedOccurrenceId?: string;
  /** Sequence number of the historical content version on screen, if one is selected. */
  historicalVersion?: number | null;
  onViewerAction: (command: AssistantViewerCommand) => void;
}): AssistantPage {
  const historical = historicalVersion !== undefined;
  const selected = historical ? undefined : selectedOccurrenceId;
  const pointer = { item_id: itemId, revision_id: revisionId };
  const context: AssistantRequestContext = {
    workspace: { page: 'item-revision' },
    item: pointer,
    ...(isAssembly
      ? {
          assembly: {
            ...pointer,
            ...(selected ? { selected_occurrence_id: selected } : {}),
          },
        }
      : {}),
    ...(selected ? { selection: { object_ids: [selected] } } : {}),
  };
  return {
    label: `${itemNumber} · Revision ${revisionCode} · ${historical ? 'Historical' : 'Current'} content`,
    context,
    starters: revisionStarters({ isAssembly, selectedOccurrenceId: selected, historical }),
    ...(historical
      ? {
          notice: `You are viewing historical version${historicalVersion ? ` ${historicalVersion}` : ''}. Answers use the current content of revision ${revisionCode}, and viewer commands are off.`,
        }
      : { onViewerAction }),
  };
}

/** What an item page without an open revision tells Ask Modelryx: its current revision. */
export function itemAssistantPage({
  itemId,
  itemNumber,
  isAssembly,
}: {
  itemId: string;
  itemNumber: string;
  isAssembly: boolean;
}): AssistantPage {
  const pointer = { item_id: itemId, revision_id: null };
  return {
    label: `${itemNumber} · Current revision`,
    context: {
      workspace: { page: 'item' },
      item: pointer,
      ...(isAssembly ? { assembly: pointer } : {}),
    },
    starters: revisionStarters({ isAssembly, historical: false }).filter(
      (starter) => !/^(Highlight|Color) /.test(starter)
    ),
  };
}
