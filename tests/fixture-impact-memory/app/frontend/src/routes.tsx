import { DetectorList } from './pages/DetectorList';
import { DetectorDetail } from './pages/DetectorDetail';
import { CameraList } from './pages/CameraList';

// traffic-ui's field devices module.
export const routes = [
  { path: '/detectors', element: <DetectorList /> },
  { path: '/detectors/detail', element: <DetectorDetail /> },
  { path: '/cameras', element: <CameraList /> },
];
