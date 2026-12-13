const PATHS: Record<string, string> = {
  live: 'M3 5h18v14H3z M10 9l5 3-5 3z',
  recordings: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M12 7v5l3 2',
  media: 'M4 5h16v14H4z M9 9.500l6 3-6 3z M4 9h16',
  events: 'M4 6h16 M4 12h16 M4 18h10',
  exports: 'M12 3v12 M7 10l5 5 5-5 M4 20h16',
  cameras: 'M4 8h3l2-3h6l2 3h3v11H4z M12 10a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z',
  users: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M2.5 20c.5-3.5 3-5.5 6.5-5.5s6 2 6.5 5.5 M17 5a3 3 0 0 1 0 6 M18 14.5c2 .5 3.200 2.300 3.500 5.500',
  settings: 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z M12 3v3 M12 18v3 M3 12h3 M18 12h3 M5.600 5.600l2.100 2.100 M16.300 16.300l2.100 2.100 M5.600 18.400l2.100-2.100 M16.300 7.700l2.100-2.100',
  menu: 'M3 5h18v14H3z M9 5v14',
  theme: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  system: 'M3 12h4l3-8 4 16 3-8h4',
  bell: 'M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.500a2 2 0 0 0 4 0',
  'bell-off': 'M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.500a2 2 0 0 0 4 0 M4 4l16 16',
};

export function Icon({ name }: { name: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="20"
      height="20"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      className="shrink-0"
    >
      <path d={PATHS[name] ?? PATHS.live} />
    </svg>
  );
}
