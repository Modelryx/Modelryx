import { FlipHorizontal2, X } from 'lucide-react';
import { useState } from 'react';
import type { ModelryxViewer, SectionAxis, SectionView } from '../viewer';

const axes: SectionAxis[] = ['x', 'y', 'z'];

/** Section and exploded view of the open model. Both affect only what is on the screen. */
export function useViewTools(viewer: () => ModelryxViewer | null) {
  const [section, setSection] = useState<SectionView>();
  const [explosion, setExplosion] = useState<number>();
  const changeSection = (value: SectionView | undefined) => {
    viewer()?.setSection(value);
    setSection(value);
  };
  const changeExplosion = (value: number | undefined) => {
    viewer()?.setExplosion(value ?? 0);
    setExplosion(value);
  };
  const cut = (axis: SectionAxis) =>
    changeSection({ axis, position: 0.5, flipped: !!viewer()?.sectionFacesAway(axis) });
  return {
    section,
    explosion,
    changeSection,
    changeExplosion,
    cut,
    toggleSection: () => (section ? changeSection(undefined) : cut('x')),
    toggleExplosion: () => changeExplosion(explosion === undefined ? 0.5 : undefined),
    /** For a newly opened model, which starts whole and assembled. */
    reset: () => {
      setSection(undefined);
      setExplosion(undefined);
    },
    /** For a saved view, which the viewer already shows. */
    adopt: (view: { section?: SectionView; explosion: number }) => {
      setSection(view.section);
      setExplosion(view.explosion || undefined);
    },
  };
}
export type ViewTools = ReturnType<typeof useViewTools>;

export function ModelViewTools({
  viewer,
  tools: { section, explosion, changeSection, changeExplosion, cut },
}: {
  viewer: ModelryxViewer | null;
  tools: ViewTools;
}) {
  if (!viewer || (!section && explosion === undefined)) return null;
  const coordinate = viewer.getSectionCoordinate();
  return (
    <div className="model-view-tools">
      {section && (
        <div role="group" aria-label="Section view">
          <strong>Section</strong>
          <span className="section-axes">
            {axes.map((axis) => (
              <button
                key={axis}
                aria-label={`Cut across ${axis.toUpperCase()}`}
                title={`Cut across the ${axis.toUpperCase()} axis`}
                aria-pressed={section.axis === axis}
                onClick={() => section.axis !== axis && cut(axis)}
              >
                {axis.toUpperCase()}
              </button>
            ))}
          </span>
          <input
            type="range"
            aria-label="Section position"
            aria-valuetext={`${coordinate?.toFixed(1)} mm`}
            min="0"
            max="1000"
            value={Math.round(section.position * 1000)}
            onChange={(event) =>
              changeSection({ ...section, position: Number(event.target.value) / 1000 })
            }
          />
          <output>{coordinate?.toFixed(1)} mm</output>
          <button
            aria-label="Flip section"
            title="Show the other side"
            onClick={() => changeSection({ ...section, flipped: !section.flipped })}
          >
            <FlipHorizontal2 />
          </button>
          <button
            aria-label="Close section view"
            title="Close section view"
            onClick={() => changeSection(undefined)}
          >
            <X />
          </button>
        </div>
      )}
      {explosion !== undefined && (
        <div role="group" aria-label="Exploded view">
          <strong>Explode</strong>
          <input
            type="range"
            aria-label="Explode distance"
            min="0"
            max="100"
            value={Math.round(explosion * 100)}
            onChange={(event) => changeExplosion(Number(event.target.value) / 100)}
          />
          <output>{Math.round(explosion * 100)}%</output>
          <button
            aria-label="Close exploded view"
            title="Close exploded view"
            onClick={() => changeExplosion(undefined)}
          >
            <X />
          </button>
        </div>
      )}
      {!!explosion && (
        <p>Measurements between components include the distance they were moved apart.</p>
      )}
    </div>
  );
}
