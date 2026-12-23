import type { StandardView, UpAxis } from '../viewer';

type Vector = [number, number, number];
type Face = Exclude<StandardView, 'iso'>;

export const FACE_NAMES: Record<Face, string> = {
  front: 'Front',
  back: 'Back',
  left: 'Left',
  right: 'Right',
  top: 'Top',
  bottom: 'Bottom',
};
/** Outward, right and up direction of each face as it is read, for a model with Y up. */
const FACES: Record<Face, [Vector, Vector, Vector]> = {
  front: [
    [0, 0, 1],
    [1, 0, 0],
    [0, 1, 0],
  ],
  back: [
    [0, 0, -1],
    [-1, 0, 0],
    [0, 1, 0],
  ],
  left: [
    [-1, 0, 0],
    [0, 0, 1],
    [0, 1, 0],
  ],
  right: [
    [1, 0, 0],
    [0, 0, -1],
    [0, 1, 0],
  ],
  top: [
    [0, 1, 0],
    [1, 0, 0],
    [0, 0, -1],
  ],
  bottom: [
    [0, -1, 0],
    [1, 0, 0],
    [0, 0, 1],
  ],
};
const HALF = 32;
/** Order in which the sides are named, as in "Top front right". */
const ORDER: Face[] = ['top', 'bottom', 'front', 'back', 'left', 'right'];

const toUpAxis = ([x, y, z]: Vector, up: UpAxis): Vector => (up === 'z' ? [x, -z, y] : [x, y, z]);
const matrix = (columns: number[][]) =>
  `matrix3d(${columns.map((column) => column.map((n) => +n.toFixed(6) + 0).join(',')).join(',')})`;

export function cubeFaces(up: UpAxis) {
  return (Object.keys(FACES) as Face[]).map((view) => {
    const [out, right, above] = FACES[view];
    const cells = [1, 0, -1].flatMap((row) =>
      [-1, 0, 1].map((column) => {
        const direction = out.map((n, i) => n + right[i] * column + above[i] * row) as Vector;
        const sides = ORDER.filter(
          (side) => FACES[side][0].reduce((sum, n, i) => sum + n * direction[i], 0) > 0
        );
        const label = sides.map((side) => FACE_NAMES[side].toLowerCase()).join(' ');
        return {
          label: label[0].toUpperCase() + label.slice(1),
          direction: toUpAxis(direction, up),
          isFace: !row && !column,
        };
      })
    );
    const [n, r, u] = [out, right, above].map((vector) => toUpAxis(vector, up));
    return {
      view,
      cells,
      // The page's Y axis points down.
      transform: matrix([
        [...r, 0],
        [...u.map((value) => -value), 0],
        [...n, 0],
        [...n.map((value) => value * HALF), 1],
      ]),
    };
  });
}

/** Turns the cube as the camera sees the model. `rotation` is a column-major 4 by 4 matrix. */
export function cubeTransform(rotation: number[]): string {
  return matrix(
    [0, 4, 8].map((i) => [rotation[i], -rotation[i + 1], rotation[i + 2], 0]).concat([[0, 0, 0, 1]])
  );
}
