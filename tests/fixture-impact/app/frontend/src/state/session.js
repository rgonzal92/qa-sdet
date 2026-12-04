export const currentRole = () => new URLSearchParams(location.search).get('role') || 'admin';
