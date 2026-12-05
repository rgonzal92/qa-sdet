// Speed limits a zone may carry, in mph.
export const MAX_SPEED = 100;

export function validateSpeed(value: string): string | null {
  const n = Number(value);
  if (!Number.isInteger(n)) return 'Speed must be a whole number';
  if (n < 0 || n > MAX_SPEED) return `Speed must be 0-${MAX_SPEED}`;
  return null;
}
