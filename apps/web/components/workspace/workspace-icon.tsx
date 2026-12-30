const paths = {
  chat: "M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H9l-5 4v-4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h1Z",
  projects: "M3 7a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z",
  apps: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  connectors: "M8 3v5m8-5v5M6 8h12v3a6 6 0 0 1-6 6 6 6 0 0 1-6-6zm6 9v4",
  history: "M15.5 15.5l5 5 M10.8 17.6a6.8 6.8 0 1 1 0-13.6 6.8 6.8 0 0 1 0 13.6Z",
  activity: "M3 12h4l3-6 4 12 3-6h4",
  automation: "M13 3 5 14h6l-1 7 9-12h-6z",
  signout: "M14 4H5v16h9 M10 12h11 M17 8l4 4-4 4",
  knowledge: "M4 5h6a2 2 0 0 1 2 2v13a4 4 0 0 0-4-3H4z M20 5h-6a2 2 0 0 0-2 2v13a4 4 0 0 1 4-3h4z",
  plus: "M12 5v14 M5 12h14",
  rail: "M3 5h18v14H3z M9 5v14",
  settings: "M4 7h16 M4 17h16 M8 4v6 M16 14v6",
  arrow: "M12 19V5 M6 11l6-6 6 6",
  next: "m9 5 7 7-7 7",
  more: "M5 12h.1 M12 12h.1 M19 12h.1",
} as const;

export function WorkspaceIcon({ name }: { name: keyof typeof paths }) {
  return <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]} />
  </svg>;
}
