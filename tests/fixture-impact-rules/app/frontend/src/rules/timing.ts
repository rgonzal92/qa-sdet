import type { Session } from '../session';

// Max green override, in seconds: operators 10-120, supervisors 10-180; viewers never edit.
export function maxGreenLimit(s: Session): number | null {
  if (s.role === 'supervisor') return 180;
  if (s.role === 'operator') return 120;
  return null;
}

export function canOverride(s: Session): boolean {
  return s.flags.includes('ADAPTIVE_TIMING') && maxGreenLimit(s) !== null;
}

export function validateMaxGreen(s: Session, value: number): string | null {
  const max = maxGreenLimit(s);
  if (max === null) return 'You cannot change timing';
  if (!Number.isInteger(value) || value < 10 || value > max) return `Max green must be 10-${max} seconds`;
  return null;
}

// Pedestrian walk time, in seconds.
export function validateWalk(value: number): string | null {
  if (value < -1) return 'Walk time must be 0 or more';
  return null;
}

export function formatSeconds(value: number): string {
  return `${value} s`;
}
