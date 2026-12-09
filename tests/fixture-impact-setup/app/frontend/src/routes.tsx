import { ProgramTable } from './pages/ProgramTable';
import { CommandDialog } from './pages/CommandDialog';
import { SchedulePage } from './pages/SchedulePage';
import { DeviceLog } from './pages/DeviceLog';

// traffic-ui's device module: a device's programs, the commands sent to it, its schedule and its log.
export const routes = [
  { path: '/devices/:id/programs', element: <ProgramTable /> },
  { path: '/devices/:id/commands', element: <CommandDialog /> },
  { path: '/devices/:id/schedule', element: <SchedulePage /> },
  { path: '/devices/:id/log', element: <DeviceLog /> },
];
