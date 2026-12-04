// Flags a detector whose counts break its usual weekly pattern (a stuck loop, a closed lane).
function unusual(counts, usual, tolerance = 0.4) {
  return counts.filter((c, i) => usual[i] && Math.abs(c - usual[i]) / usual[i] > tolerance).length > 3;
}

module.exports = { unusual };
