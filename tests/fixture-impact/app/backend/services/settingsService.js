// Each agency's display settings. An agency that never chose keeps the default.
const LABEL_CHOICES = ['Pattern', 'Plan', 'Program'];
const store = new Map();

const get = agency => ({ agency, patternLabel: 'Pattern', ...store.get(agency) });
const set = (agency, values) => {
  store.set(agency, { ...store.get(agency), ...values });
  return get(agency);
};

module.exports = { LABEL_CHOICES, get, set };
