import { DEFAULT_LABEL } from '../constants/labels';

const DEFAULTS = { pattern: DEFAULT_LABEL, detector: 'Detector', corridor: 'Corridor' };

// An agency may rename some of traffic-ui's nouns; its settings keep each one as `<kind>Label`.
export const labelFor = (kind, settings) => settings[`${kind}Label`] || DEFAULTS[kind];
