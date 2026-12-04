import { routes } from './routes';
import { loadSettings } from './state/settingsStore';
import { TermsProvider } from './state/terms';
import { render } from './render';

// The agency's settings load once, before any page renders.
loadSettings().then(() => <TermsProvider>{render(routes, location.pathname)}</TermsProvider>);
