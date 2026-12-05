import { SignalTiming } from './pages/SignalTiming';
import { BulkTiming } from './pages/BulkTiming';
import { TimingHistory } from './pages/TimingHistory';

// traffic-ui's signal timing module.
export const routes = [
  { path: '/signals/timing', element: <SignalTiming /> },
  { path: '/signals/bulk', element: <BulkTiming /> },
  { path: '/signals/history', element: <TimingHistory /> },
];
