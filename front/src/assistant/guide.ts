/**
 * "What can I ask?" in the Ask Modelryx panel. Keep these questions identical to the tables
 * in docs/ai/user-guide.md: a backend test checks that both list the same questions and that
 * every one of them is answered without an AI provider.
 */

/** Stands for a real part number; questions that contain it are shown as examples only. */
export const PART_NUMBER_PLACEHOLDER = 'PF-100';

export type GuideSection = {
  title: string;
  questions: string[];
};

export const GUIDE_SECTIONS: GuideSection[] = [
  {
    title: 'Anywhere',
    questions: [
      'Find aluminum parts heavier than 2 kg',
      'Find parts with holes',
      'Which parts are made of stainless steel?',
      'Find parts without material',
      'Which released assemblies use PF-100?',
      'What material is PF-100 made of?',
      'Which gearbox covers have a gasket groove?',
    ],
  },
  {
    title: 'With a part or assembly open',
    questions: [
      'Summarize this item',
      'What material is this?',
      'Show revision history',
      'What changed from the previous revision?',
      'Which current assemblies use this revision?',
      'Which released assemblies use this revision?',
      'What is affected if I change this revision?',
      'Does this part have holes?',
      'How many fillets and chamfers are there?',
      'Find similar parts',
      'Find parts with a similar shape',
      'Which tolerances are on this part?',
      'What tolerances are on the drawing?',
      'Show the drawing notes',
      'Why did validation fail?',
      'How do I fix this?',
      'Anything unusual about this part?',
    ],
  },
  {
    title: 'With an assembly open',
    questions: [
      'What components are in this assembly?',
      'Export the parts list',
      'How many holes are in this assembly?',
      'Highlight all bearings',
      'Isolate all bearings',
      'Highlight modified components',
      'Which parts are not released?',
      'Show everything made of steel',
    ],
  },
  {
    title: 'In the 3D view of a part or assembly',
    questions: [
      'Hide the bearings',
      'Cut through the middle',
      'Explode it',
      'Color by release state',
      'Look from the top',
      'Check for clashes',
      'Show the position tolerances',
      'Which views does the CAD file have?',
    ],
  },
  {
    title: 'With a component selected in the 3D viewer',
    questions: ['What is this selected component?', 'Where else is this selected component used?'],
  },
];

/** Shown as text: they only make sense after an earlier answer. */
export const GUIDE_FOLLOW_UPS = [
  'Now only the released ones',
  'What about rev A?',
  'What about PF-200?',
  'Where is it used?',
];
