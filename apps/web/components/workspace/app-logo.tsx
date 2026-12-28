/** File name in public/logos and colour, by connector id. Apps without a logo show their initials. */
const LOGOS: Record<string, [file: string, colour: string]> = {
  github: ["github", "light-dark(#181717, #f5f5f5)"], gitlab: ["gitlab", "#fc6d26"],
  gcp: ["googlecloud", "#4285f4"], google_drive: ["googledrive", "#4285f4"],
  jenkins: ["jenkins", "#d24939"], kubernetes: ["kubernetes", "#326ce5"],
  slack: ["slack", "light-dark(#4a154b, #e9b7ea)"], notion: ["notion", "light-dark(#000000, #f5f5f5)"],
  grafana: ["grafana", "#f46800"], prometheus: ["prometheus", "#e6522c"], mlflow: ["mlflow", "#0194e2"],
  mcp: ["modelcontextprotocol", "light-dark(#181717, #f5f5f5)"],
};

export function hasLogo(id: string) { return id in LOGOS; }

export function AppLogo({ id }: { id: string }) {
  const [file, colour] = LOGOS[id];
  return <span className="app-logo" style={{ color: colour, maskImage: `url(/logos/${file}.svg)` }} />;
}
