const SIGNALS = [{ id: 'I-101', pattern: 3 }, { id: 'I-102', pattern: 7 }];
const SCHEDULE = [{ start: '06:00', end: '09:30', pattern: 3 }, { start: '15:30', end: '19:00', pattern: 7 }];

const slots = () => SIGNALS.flatMap(s => SCHEDULE.map(x => ({ intersection: s.id, ...x })));

module.exports = { SIGNALS, SCHEDULE, slots };
