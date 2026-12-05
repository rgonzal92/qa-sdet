import { lazy, Suspense } from 'react';
import { useRoutes } from 'react-router-dom';
import { RequireRole } from './auth/RequireRole';

const ZoneGrid = lazy(() => import('./pages/ZoneGrid'));
const ZoneForm = lazy(() => import('./pages/ZoneForm'));
const ZoneImport = lazy(() => import('./pages/ZoneImport'));
const CorridorList = lazy(() => import('./pages/CorridorList'));

// traffic-ui's speed zone module.
export function AppRoutes() {
  return useRoutes([
    { path: '/zones', element: <Suspense fallback={null}><ZoneGrid /></Suspense> },
    { path: '/zones/new', element: <RequireRole role="editor"><Suspense fallback={null}><ZoneForm /></Suspense></RequireRole> },
    { path: '/zones/import', element: <RequireRole role="editor"><Suspense fallback={null}><ZoneImport /></Suspense></RequireRole> },
    { path: '/corridors', element: <Suspense fallback={null}><CorridorList /></Suspense> },
  ]);
}
