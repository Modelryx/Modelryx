import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { RevisionTabs, revisionTabs, revisionViewPath } from './RevisionNavigation';

const base = '/items/i1/revisions/r1';

function renderTabs(activeSection: string, isAssembly = false, versionId?: string) {
  render(
    <MemoryRouter>
      <RevisionTabs
        tabs={revisionTabs(isAssembly)}
        activeSection={activeSection}
        basePath={base}
        versionId={versionId}
      />
    </MemoryRouter>
  );
}

describe('Revision tabs', () => {
  it('shows six flat tabs and no commands', () => {
    renderTabs('overview');
    const nav = screen.getByRole('navigation', { name: 'Revision sections' });
    expect(
      within(nav)
        .getAllByRole('link')
        .map((link) => link.textContent)
    ).toEqual(['Overview', 'Model', 'Properties', 'Files', 'Structure', 'Activity']);
    expect(within(nav).getByRole('link', { name: 'Overview' })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(screen.queryByRole('group')).not.toBeInTheDocument();
    expect(screen.queryByText(/Release|Compare|Edit revision/)).not.toBeInTheDocument();
  });

  it('marks the tab of a grouped view and offers its views', () => {
    renderTabs('relationships', true);
    expect(screen.getByRole('link', { name: 'Structure' })).toHaveAttribute('aria-current', 'page');
    const views = within(screen.getByRole('group', { name: 'Structure views' }));
    expect(views.getAllByRole('link').map((link) => link.textContent)).toEqual([
      'BOM',
      'Relationships',
      'BOM Intelligence',
    ]);
    expect(views.getByRole('link', { name: 'Relationships' })).toHaveAttribute(
      'aria-current',
      'true'
    );
  });

  it('offers the sizes only for a part that has some', () => {
    const views = (hasSizes: boolean) =>
      revisionTabs(false, hasSizes)
        .find((tab) => tab.label === 'Model')
        ?.views.map((view) => view.label);
    expect(views(false)).toEqual(['Model']);
    expect(views(true)).toEqual(['Model', 'Sizes']);
  });

  it('keeps the selected version across snapshot and revision-level views', () => {
    renderTabs('preview', false, 'v2');
    expect(screen.getByRole('link', { name: 'Files' })).toHaveAttribute(
      'href',
      `${base}?section=revision-files&version=v2`
    );
    expect(screen.getByRole('link', { name: 'Properties' })).toHaveAttribute(
      'href',
      `${base}?section=properties&version=v2`
    );
    expect(revisionViewPath(base, 'overview')).toBe(base);
  });
});
