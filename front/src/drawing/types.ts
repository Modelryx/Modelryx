export type DrawingFit = 'page' | 'width';
export type DrawingTool = 'pan' | 'select';

export type DrawingViewState = {
  page: number;
  pageCount: number;
  /** 1 is 100%. */
  zoom: number;
  /** The fit that is kept when the viewer is resized, or null after zooming by hand. */
  fit: DrawingFit | null;
  /** Null when nothing is searched for. */
  search: { current: number; total: number; pending: boolean } | null;
};

export type DrawingView = {
  goToPage: (page: number) => void;
  zoomIn: () => void;
  zoomOut: () => void;
  fit: (fit: DrawingFit) => void;
  rotate: () => void;
  setTool: (tool: DrawingTool) => void;
  /** An empty query clears the search. Without a step, the search starts again. */
  search: (query: string, step?: 'next' | 'previous') => void;
};
