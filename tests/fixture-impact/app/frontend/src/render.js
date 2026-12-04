import * as pages from './pages';

export function render(routes, path) {
  const route = routes.find(r => r.path === path) || routes[0];
  return pages[route.component]();
}
