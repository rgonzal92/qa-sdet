// A weekday's traffic pattern: vehicles per hour and each hour's share of the day.
export function hourlyPattern(volumes) {
  const total = volumes.reduce((n, v) => n + v.count, 0) || 1;
  return volumes.map(v => ({ hour: v.hour, count: v.count, share: Math.round((100 * v.count) / total) }));
}
