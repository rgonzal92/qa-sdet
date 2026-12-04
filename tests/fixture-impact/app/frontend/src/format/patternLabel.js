import { currentSettings } from '../state/settingsStore';
import { labelFor } from '../i18n/labelFor';

// "Plan 3": a timing pattern's number, in the words the agency chose.
export const patternName = n => `${labelFor('pattern', currentSettings())} ${n}`;
