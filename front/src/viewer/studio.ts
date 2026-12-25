import * as THREE from 'three';
import { toUpAxis } from './camera';
import type { UpAxis } from './types';
import { axisOf } from './upAxis';

// Khronos PBR Neutral. It keeps CAD colors as specified and only compresses highlights;
// the film-style curve used before washed colors out. This three.js release has no
// built-in version, so it fills the hook that three.js provides for custom curves.
THREE.ShaderChunk.tonemapping_pars_fragment = THREE.ShaderChunk.tonemapping_pars_fragment.replace(
  'vec3 CustomToneMapping( vec3 color ) { return color; }',
  /* glsl */ `vec3 CustomToneMapping( vec3 color ) {
    const float startCompression = 0.8 - 0.04;
    const float desaturation = 0.15;
    color *= toneMappingExposure;
    float x = min( color.r, min( color.g, color.b ) );
    float offset = x < 0.08 ? x - 6.25 * x * x : 0.04;
    color -= offset;
    float peak = max( color.r, max( color.g, color.b ) );
    if ( peak < startCompression ) return color;
    float d = 1.0 - startCompression;
    float newPeak = 1.0 - d * d / ( peak + d - startCompression );
    color *= newPeak / peak;
    float g = 1.0 - 1.0 / ( desaturation * ( peak - newPeak ) + 1.0 );
    return mix( color, vec3( newPeak ), g );
  }`
);

export const STUDIO_TONE_MAPPING = THREE.CustomToneMapping;

/** A photo studio: a soft grey room with an overhead softbox and two side panels. */
export function createStudioEnvironment(
  pmrem: THREE.PMREMGenerator,
  up: UpAxis
): THREE.WebGLRenderTarget {
  const scene = new THREE.Scene();
  const studio = new THREE.Group();
  const [x, y, z] = [
    [1, 0, 0],
    [0, 1, 0],
    [0, 0, 1],
  ].map((axis) => toUpAxis(new THREE.Vector3(...axis), up));
  studio.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(x, y, z));
  scene.add(studio);
  const disposables: Array<{ dispose(): void }> = [];

  const room = new THREE.SphereGeometry(10, 32, 24);
  const heights = room.getAttribute('position');
  const shades = new Float32Array(heights.count * 3);
  for (let i = 0; i < heights.count; i += 1) {
    const height = heights.getY(i) / 10;
    shades.fill(THREE.MathUtils.lerp(0.32, 0.85, (height + 1) / 2), i * 3, i * 3 + 3);
  }
  room.setAttribute('color', new THREE.BufferAttribute(shades, 3));
  const roomMaterial = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.BackSide });
  studio.add(new THREE.Mesh(room, roomMaterial));
  disposables.push(room, roomMaterial);

  const panel = (
    width: number,
    height: number,
    position: [number, number, number],
    brightness: number
  ) => {
    const geometry = new THREE.PlaneGeometry(width, height);
    const material = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide });
    material.color.setScalar(brightness);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(...position);
    mesh.lookAt(0, 0, 0);
    studio.add(mesh);
    disposables.push(geometry, material);
  };
  panel(9, 6, [0, 8, 1], 5);
  panel(4, 8, [-8, 2, 3], 4);
  panel(2, 8, [8, 1, 2], 2);
  panel(6, 2, [0, 3, -8.5], 2.5);

  const target = pmrem.fromScene(scene, 0.03);
  disposables.forEach((item) => item.dispose());
  return target;
}

/** Soft shadow under the model. It is drawn once and reused until the model changes. */
export class GroundShadow {
  readonly object = new THREE.Group();
  private readonly target = new THREE.WebGLRenderTarget(512, 512);
  private readonly swap = new THREE.WebGLRenderTarget(512, 512);
  private readonly camera = new THREE.OrthographicCamera();
  readonly depth = new THREE.MeshDepthMaterial({ side: THREE.DoubleSide });
  private readonly blur: THREE.ShaderMaterial;
  private readonly quadScene = new THREE.Scene();
  private readonly quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  private readonly quad: THREE.Mesh<THREE.PlaneGeometry, THREE.ShaderMaterial>;
  private readonly plane: THREE.Mesh<THREE.PlaneGeometry, THREE.MeshBasicMaterial>;

  constructor() {
    // Darkest where the model touches the ground, fading out with height.
    this.depth.onBeforeCompile = (shader) => {
      shader.fragmentShader = shader.fragmentShader.replace(
        'gl_FragColor = vec4( vec3( 1.0 - fragCoordZ ), opacity );',
        'gl_FragColor = vec4( vec3( 0.0 ), pow( 1.0 - fragCoordZ, 2.0 ) );'
      );
    };
    this.depth.blending = THREE.NoBlending;
    this.blur = new THREE.ShaderMaterial({
      uniforms: { source: { value: null }, stride: { value: new THREE.Vector2() } },
      vertexShader: `varying vec2 vUv;
        void main() { vUv = uv; gl_Position = vec4( position.xy, 0.0, 1.0 ); }`,
      fragmentShader: `varying vec2 vUv; uniform sampler2D source; uniform vec2 stride;
        void main() {
          float sum = 0.0; float total = 0.0;
          for ( int i = -8; i <= 8; i ++ ) {
            float w = exp( - float( i * i ) / 28.0 );
            sum += w * texture2D( source, vUv + stride * float( i ) ).a; total += w;
          }
          gl_FragColor = vec4( 0.0, 0.0, 0.0, sum / total );
        }`,
      depthTest: false,
      depthWrite: false,
      blending: THREE.NoBlending,
    });
    this.quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), this.blur);
    this.quad.frustumCulled = false;
    this.quadScene.add(this.quad);
    // One-sided, so the model is not hidden when it is viewed from below.
    this.plane = new THREE.Mesh(
      new THREE.PlaneGeometry(1, 1),
      new THREE.MeshBasicMaterial({
        map: this.target.texture,
        side: THREE.BackSide,
        transparent: true,
        depthWrite: false,
        toneMapped: false,
      })
    );
    this.plane.renderOrder = -1;
    this.object.add(this.plane);
  }

  setClipping(planes: THREE.Plane[] | null): void {
    this.depth.clippingPlanes = planes;
  }

  update(
    renderer: THREE.WebGLRenderer,
    scene: THREE.Scene,
    model: THREE.Object3D[],
    box: THREE.Box3,
    up: UpAxis,
    strength: number
  ): void {
    this.object.visible = !box.isEmpty() && strength > 0;
    if (!this.object.visible) return;
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const diagonal = size.length();
    const upright = axisOf(up);
    const height = size[upright];
    const [width, depth] = (['x', 'y', 'z'] as const)
      .filter((axis) => axis !== upright)
      .map((axis) => size[axis]);
    const extent = Math.max(width, depth) + diagonal * 0.5;
    const upward = toUpAxis(new THREE.Vector3(0, 1, 0), up);
    const floor = center.clone().addScaledVector(upward, -height / 2 - diagonal * 0.002);

    // Look straight up through the floor, so nearer surfaces give a darker shadow.
    this.camera.left = this.camera.bottom = -extent / 2;
    this.camera.right = this.camera.top = extent / 2;
    this.camera.near = 0;
    this.camera.far = Math.max(diagonal * 0.35, 1e-6);
    this.camera.position.copy(floor);
    this.camera.up.copy(toUpAxis(new THREE.Vector3(0, 0, 1), up));
    this.camera.lookAt(floor.clone().add(upward));
    this.camera.updateProjectionMatrix();
    this.camera.updateMatrixWorld();

    const hidden = [...scene.children].filter((child) => !model.includes(child) && child.visible);
    const lines: THREE.Object3D[] = [];
    model.forEach((root) =>
      root.traverse((child) => {
        if (child instanceof THREE.Line && child.visible) lines.push(child);
      })
    );
    const background = scene.background;
    const clearAlpha = renderer.getClearAlpha();
    hidden.concat(lines).forEach((child) => (child.visible = false));
    scene.background = null;
    scene.overrideMaterial = this.depth;
    renderer.setClearAlpha(0);
    renderer.setRenderTarget(this.target);
    renderer.clear();
    renderer.render(scene, this.camera);
    scene.overrideMaterial = null;
    scene.background = background;
    hidden.concat(lines).forEach((child) => (child.visible = true));

    // A wide pass, then a narrow pass that removes the remaining banding.
    [2.2, 0.9].forEach((spread) => {
      this.blurInto(renderer, this.target, this.swap, spread / 512, 0);
      this.blurInto(renderer, this.swap, this.target, 0, spread / 512);
    });
    renderer.setRenderTarget(null);
    renderer.setClearAlpha(clearAlpha);

    this.plane.material.opacity = strength;
    this.plane.scale.set(extent, extent, 1);
    this.plane.position.copy(floor);
    // The picture was taken from below; showing its back lines it up when seen from above.
    this.plane.quaternion.copy(this.camera.quaternion);
  }

  private blurInto(
    renderer: THREE.WebGLRenderer,
    from: THREE.WebGLRenderTarget,
    to: THREE.WebGLRenderTarget,
    x: number,
    y: number
  ): void {
    this.blur.uniforms.source.value = from.texture;
    this.blur.uniforms.stride.value.set(x, y);
    renderer.setRenderTarget(to);
    renderer.render(this.quadScene, this.quadCamera);
  }

  dispose(): void {
    this.target.dispose();
    this.swap.dispose();
    this.depth.dispose();
    this.blur.dispose();
    this.quad.geometry.dispose();
    this.plane.geometry.dispose();
    this.plane.material.dispose();
  }
}
