import { createContext, useContext } from 'react';
import { currentSettings } from './settingsStore';
import { labelFor } from '../i18n/labelFor';

const TermsContext = createContext(null);

// The agency's own words for things, numbered: terms.detector(4) is "Detector 4" or "Loop 4".
export function TermsProvider({ children }) {
  const s = currentSettings();
  const value = {
    detector: n => `${labelFor('detector', s)} ${n}`,
    corridor: n => `${labelFor('corridor', s)} ${n}`,
    timing: n => `${labelFor('pattern', s)} ${n}`,
  };
  return <TermsContext.Provider value={value}>{children}</TermsContext.Provider>;
}

export const useTerms = () => useContext(TermsContext);
