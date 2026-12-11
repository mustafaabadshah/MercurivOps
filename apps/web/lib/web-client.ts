import { apiOrigin, workspaceFetch } from "./workspace-api";
import { createClient } from "./client";

// Web composition of the shared client: cookie auth + API origin.
export const webClient = createClient({
  baseUrl: apiOrigin + "/api/v1",
  credentials: "include",
  fetchImpl: workspaceFetch,
});
