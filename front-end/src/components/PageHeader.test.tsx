import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { PageHeader } from './PageHeader';

describe('PageHeader', () => {
  it('shows the title, description and actions', () => {
    render(
      <PageHeader
        title="Library"
        description="Find parts and assemblies."
        actions={<button type="button">New Item</button>}
      />
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Library' })).toBeInTheDocument();
    expect(screen.getByText('Find parts and assemblies.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New Item' })).toBeInTheDocument();
  });

  it('leaves out what is not given', () => {
    const { container } = render(<PageHeader title="Workspace" />);
    expect(container.querySelector('.page-head-description')).toBeNull();
    expect(container.querySelector('.page-head-actions')).toBeNull();
  });
});
