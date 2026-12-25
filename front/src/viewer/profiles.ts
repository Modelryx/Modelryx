import type { DisplayProfileName } from './types';

export interface DisplayProfile {
  backgroundTop: number;
  backgroundBottom: number;
  environmentIntensity: number;
  keyIntensity: number;
  fillIntensity: number;
  rimIntensity: number;
  shadowStrength: number;
}

export const displayProfiles: Record<DisplayProfileName, DisplayProfile> = {
  cad: {
    backgroundTop: 0xf6f8fb,
    backgroundBottom: 0xd3dbe5,
    environmentIntensity: 0.68,
    keyIntensity: 1.45,
    fillIntensity: 0.45,
    rimIntensity: 0.5,
    shadowStrength: 0.42,
  },
  technical: {
    backgroundTop: 0xffffff,
    backgroundBottom: 0xffffff,
    environmentIntensity: 0.75,
    keyIntensity: 1.2,
    fillIntensity: 0.45,
    rimIntensity: 0.3,
    shadowStrength: 0,
  },
  studio: {
    backgroundTop: 0x37414e,
    backgroundBottom: 0x161b22,
    environmentIntensity: 0.6,
    keyIntensity: 1.5,
    fillIntensity: 0.45,
    rimIntensity: 0.9,
    shadowStrength: 0.6,
  },
};
