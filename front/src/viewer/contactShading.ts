import * as THREE from 'three';
import { GTAOPass } from 'three/examples/jsm/postprocessing/GTAOPass.js';
import { FullScreenQuad } from 'three/examples/jsm/postprocessing/Pass.js';

/**
 * Darkens corners, holes and gaps between parts.
 *
 * The result is kept and multiplied over later frames while the camera and model stay
 * still, so moving the pointer or selecting a part does not compute it again.
 */
export class ContactShading {
  private readonly pass: GTAOPass;
  private readonly quad: FullScreenQuad;
  private readonly shadeMaterial: THREE.ShaderMaterial;
  private readonly size = new THREE.Vector2();
  private readonly view = new THREE.Matrix4();
  private ready = false;

  constructor(scene: THREE.Scene, camera: THREE.PerspectiveCamera) {
    this.pass = new GTAOPass(scene, camera, 1, 1);
    // The pass output is drawn by this class, on top of the normal antialiased picture.
    (this.pass.normalMaterial as THREE.MeshNormalMaterial).side = THREE.DoubleSide;
    this.shadeMaterial = new THREE.ShaderMaterial({
      uniforms: { shade: { value: this.pass.pdRenderTarget.texture }, strength: { value: 0.75 } },
      vertexShader: `varying vec2 vUv;
        void main() { vUv = uv; gl_Position = vec4( position.xy, 0.0, 1.0 ); }`,
      fragmentShader: `varying vec2 vUv; uniform sampler2D shade; uniform float strength;
        void main() {
          gl_FragColor = vec4( vec3( mix( 1.0, texture2D( shade, vUv ).r, strength ) ), 1.0 );
        }`,
      blending: THREE.MultiplyBlending,
      transparent: true,
      depthTest: false,
      depthWrite: false,
      toneMapped: false,
    });
    this.quad = new FullScreenQuad(this.shadeMaterial);
  }

  setClipping(planes: THREE.Plane[] | null): void {
    this.pass.normalMaterial.clippingPlanes = planes;
  }

  get material(): THREE.Material {
    return this.pass.normalMaterial;
  }

  invalidate(): void {
    this.ready = false;
  }

  isCurrent(renderer: THREE.WebGLRenderer, camera: THREE.PerspectiveCamera): boolean {
    const size = renderer.getDrawingBufferSize(new THREE.Vector2());
    if (!this.ready || !size.equals(this.size)) return false;
    // Orbit controls recompute the camera on every update, which leaves rounding noise.
    const current = this.viewOf(camera).elements;
    return this.view.elements.every(
      (value, i) => Math.abs(value - current[i]) <= 1e-5 * Math.max(1, Math.abs(value))
    );
  }

  compute(
    renderer: THREE.WebGLRenderer,
    camera: THREE.PerspectiveCamera,
    radius: number,
    hidden: THREE.Object3D[]
  ): void {
    const size = renderer.getDrawingBufferSize(new THREE.Vector2());
    if (!size.equals(this.size)) {
      this.size.copy(size);
      this.pass.setSize(size.x, size.y);
    }
    this.pass.updateGtaoMaterial({ radius, thickness: radius, distanceExponent: 1.5, samples: 16 });
    this.pass.updatePdMaterial({ radius: 6, samples: 16, rings: 2, lumaPhi: 10, normalPhi: 3 });
    const restore = hidden.filter((object) => object.visible);
    restore.forEach((object) => (object.visible = false));
    // The background is a mesh to three.js, and would be drawn here as part of the model.
    const background = this.pass.scene.background;
    this.pass.scene.background = null;
    const target = this.pass.gtaoRenderTarget;
    // "Denoise" writes to a target that is not needed here; reuse one the pass owns.
    this.pass.output = GTAOPass.OUTPUT.Denoise;
    this.pass.render(renderer, target, target, 0, false);
    this.pass.scene.background = background;
    restore.forEach((object) => (object.visible = true));
    renderer.setRenderTarget(null);
    this.view.copy(this.viewOf(camera));
    this.ready = true;
  }

  draw(renderer: THREE.WebGLRenderer): void {
    const autoClear = renderer.autoClear;
    renderer.autoClear = false;
    this.quad.render(renderer);
    renderer.autoClear = autoClear;
  }

  private viewOf(camera: THREE.PerspectiveCamera): THREE.Matrix4 {
    return new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
  }

  dispose(): void {
    this.pass.dispose();
    this.quad.dispose();
    this.shadeMaterial.dispose();
  }
}
