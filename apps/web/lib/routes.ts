/** Page addresses. The names inside the app are older than the ones people now read in the address bar. */
export type View = "chat" | "repositories" | "integrations" | "history" | "plans" | "knowledge" | "operations" | "settings" | "connectors" | "project";

const ADDRESS: Record<View, Record<string, string>> = {
  chat: {}, history: { view: "search" }, repositories: { view: "projects" }, plans: { view: "activity" },
  operations: { view: "automations" }, integrations: { view: "connectors", tab: "browse" },
  connectors: { view: "connectors" }, knowledge: { view: "knowledge" }, settings: { view: "settings" },
  project: { view: "status" },
};
const NAMES: Record<string, View> = {
  chat: "chat", search: "history", history: "history", projects: "repositories", repositories: "repositories",
  activity: "plans", plans: "plans", executions: "plans", automations: "operations", operations: "operations",
  connectors: "connectors", integrations: "integrations", knowledge: "knowledge", settings: "settings",
  infrastructure: "settings", readiness: "settings", ecosystem: "settings", status: "project",
};

/** The page an address asks for, or ``null`` when there is no such page. */
export function readView(search: string): View | null {
  const params = new URLSearchParams(search);
  const name = params.get("view");
  if (!name) return "chat";
  const view = Object.hasOwn(NAMES, name) ? NAMES[name] : null;
  return view === "connectors" && params.get("tab") === "browse" ? "integrations" : view;
}

/** The same address for a page, keeping what else the address carries, such as the open conversation. */
export function viewAddress(view: View, current: string): string {
  const params = new URLSearchParams(current);
  params.delete("view");
  params.delete("tab");
  for (const [key, value] of Object.entries(ADDRESS[view])) params.set(key, value);
  const query = params.toString();
  return query ? `/?${query}` : "/";
}
