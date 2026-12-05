import type { Session } from '../session';

// Pedestrian walk time, in seconds.
export function validateWalk(value: number): string | null {
  if (value < -1) return 'Walk time must be 0 or more';
  return null;
}

export function formatSeconds(value: number): string {
  return `${value} s`;
}
