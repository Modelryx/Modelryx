// Pages load this file up front, so it must not import three.js.
import type { SectionAxis, UpAxis } from './types';

type Vector = [number, number, number];

/** Turns a direction that is written for a model with Y up, so that it fits another up axis. */
export function turnUp([x, y, z]: Vector, up: UpAxis): Vector {
  switch (up) {
    case 'y':
      return [x, y, z];
    case '-y':
      return [x, -y, -z];
    case 'z':
      return [x, -z, y];
    case '-z':
      return [x, z, -y];
    case 'x':
      return [y, -x, z];
    case '-x':
      return [-y, x, z];
  }
}

/** The axis without its direction. */
export const axisOf = (up: UpAxis) => up.slice(-1) as SectionAxis;

export const upAxisName = (up: UpAxis) =>
  `${up.length > 1 ? '−' : ''}${axisOf(up).toUpperCase()} axis up`;
