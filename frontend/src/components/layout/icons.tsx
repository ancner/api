import type { SVGProps } from 'react';

// Minimal stroke icons (24x24) so the shell needs no icon dependency.
const paths = {
  dashboard: 'M3 3h7v9H3zM14 3h7v5h-7zM14 12h7v9h-7zM3 16h7v5H3z',
  model:
    'M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6',
  data: 'M4 5h16M4 10h16M4 15h16M4 20h16M9 5v15',
  publish: 'M12 3v12M7 8l5-5 5 5M5 21h14',
  claim: 'M5 12l4 4L19 6M4 20h16',
  device: 'M4 5h16v10H4zM9 19h6M12 15v4',
  users:
    'M16 20v-1a4 4 0 00-4-4H7a4 4 0 00-4 4v1M9.5 11a3.5 3.5 0 100-7 3.5 3.5 0 000 7zM21 20v-1a4 4 0 00-3-3.9M16 4.1a3.5 3.5 0 010 6.8',
  token: 'M15 7a4 4 0 11-3.9 5H3v-2h2v-2h2v2h4.1A4 4 0 0115 7zM15 9h.01',
  session: 'M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l3 2',
  audit: 'M9 12l2 2 4-4M12 3l8 3v6c0 5-3.4 8-8 9-4.6-1-8-4-8-9V6z',
  profile: 'M12 12a4 4 0 100-8 4 4 0 000 8zM4 21a8 8 0 0116 0',
  password: 'M6 11V8a6 6 0 1112 0v3M5 11h14v10H5zM12 15v2',
  menu: 'M4 6h16M4 12h16M4 18h16',
  close: 'M6 6l12 12M18 6L6 18',
  plus: 'M12 5v14M5 12h14',
  upload: 'M12 16V4M7 9l5-5 5 5M4 20h16',
  search: 'M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-4.3-4.3',
  refresh: 'M20 11a8 8 0 10-.7 4M20 4v7h-7',
  logout: 'M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 100 6 3 3 0 000-6z',
  copy: 'M9 9h11v11H9zM5 15V4h11',
  download: 'M12 4v12M7 11l5 5 5-5M4 20h16',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
} as const;
export type IconName = keyof typeof paths;

export function Icon({
  name,
  className = 'size-4',
  ...props
}: { name: IconName } & SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
      {...props}
    >
      <path d={paths[name]} />
    </svg>
  );
}
