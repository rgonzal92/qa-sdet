const settings = require('./settingsService');
const timing = require('./timingService');

// The weekly timing CSV: one row per intersection and schedule slot.
function timingCsv(agency) {
  const head = ['Intersection', 'Start', 'End', `${settings.get(agency).patternLabel} #`];
  const rows = timing.slots().map(s => [s.intersection, s.start, s.end, s.pattern]);
  return [head, ...rows].map(r => r.join(',')).join('\n');
}

module.exports = { timingCsv };
