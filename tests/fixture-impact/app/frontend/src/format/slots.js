// One schedule slot as a line of text: "06:00–09:30: Plan 3".
export const describeSlot = (slot, terms) => `${slot.start}–${slot.end}: ${terms.timing(slot.pattern)}`;
