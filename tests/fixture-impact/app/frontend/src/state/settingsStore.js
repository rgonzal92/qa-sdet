import { getAgencySettings } from '../api/agencySettings';

let current = { patternLabel: 'Pattern' };

export async function loadSettings() {
  current = await getAgencySettings();
}

export const currentSettings = () => current;
