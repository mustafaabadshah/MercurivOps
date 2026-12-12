export function nativeSessionFetch(apiOrigin: string, transport: typeof fetch = fetch): typeof fetch {
  const backend = new URL(apiOrigin);
  const loopbackHttp = backend.protocol === "http:" && ["127.0.0.1", "[::1]", "localhost"].includes(backend.hostname);
  if ((!loopbackHttp && backend.protocol !== "https:") || backend.username || backend.password
      || backend.pathname !== "/" || backend.search || backend.hash) {
    throw new Error("Configure a trusted HTTPS or loopback backend origin.");
  }
  let token: string | undefined;

  return async (input, init) => {
    const request = input instanceof Request ? new Request(input, init) : new Request(new URL(input, backend), init);
    const url = new URL(request.url);
    if (url.origin !== backend.origin || !url.pathname.startsWith("/api/v1/")) {
      return transport(request);
    }

    const send = (target: URL | Request, options?: RequestInit) => transport(new Request(target, {
      credentials: "omit",
      redirect: "error",
      signal: request.signal,
      ...options,
    }));
    const headers = new Headers(request.headers);
    headers.delete("Authorization");
    const authPath = "/api/v1/auth/native-session";
    if (request.method === "POST" && ["/api/v1/auth/login", "/api/v1/auth/register"].includes(url.pathname)) {
      const path = url.pathname.endsWith("/register") ? authPath + "/register" : authPath;
      const response = await send(new URL(path, backend), { method: "POST", headers, body: await request.text() });
      if (!response.ok) return response;
      const result = await response.json() as { token?: string; name?: string };
      if (typeof result.token !== "string" || !result.token) throw new Error("Native session was not issued.");
      token = result.token;
      return Response.json({ name: result.name }, { status: response.status });
    }

    if (token) headers.set("Authorization", "Bearer " + token);
    if (request.method === "POST" && url.pathname === "/api/v1/auth/logout") {
      if (token) {
        const response = await send(new URL(authPath, backend), { method: "DELETE", headers });
        if (!response.ok && response.status !== 401) return response;
      }
      token = undefined;
      return Response.json({ signed_out: true });
    }
    const response = await send(request, { headers });
    if (response.status === 401) token = undefined;
    return response;
  };
}
