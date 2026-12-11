import assert from "node:assert/strict";
import { test } from "node:test";
import { nativeSessionFetch } from "../src/native-auth.ts";

const api = "http://127.0.0.1:8100";
const requestPath = "/api/v1/auth/native-session";

test("desktop registration, shared requests and logout use the native session", async () => {
  const calls: Request[] = [];
  const transport = nativeSessionFetch(api, async input => {
    assert.ok(input instanceof Request);
    calls.push(input);
    return input.url.endsWith("/register")
      ? Response.json({ token: "fixture-bearer", name: "Fixture" }, { status: 201 })
      : Response.json({});
  });
  const registration = await transport(api + "/api/v1/auth/register", { method: "POST", body: "{}" });
  assert.equal(registration.status, 201);
  assert.deepEqual(await registration.json(), { name: "Fixture" });
  assert.equal(calls[0].url, api + requestPath + "/register");
  await transport(api + "/api/v1/workspaces", { credentials: "include" });
  assert.equal(calls[1].credentials, "omit");
  assert.equal(calls[1].redirect, "error");
  assert.equal(calls[1].headers.get("Authorization"), "Bearer fixture-bearer");
  await transport(api + "/api/v1/auth/logout", { method: "POST" });
  assert.equal(calls[2].method, "DELETE");
  assert.equal(calls[2].url, api + requestPath);
  assert.equal(calls[2].headers.get("Authorization"), "Bearer fixture-bearer");
  await transport(api + "/api/v1/me");
  assert.equal(calls[3].headers.get("Authorization"), null);
});

test("foreign origins receive no native bearer and unsafe backend URLs are rejected", async () => {
  const observed: Request[] = [];
  const transport = nativeSessionFetch(api, async input => {
    assert.ok(input instanceof Request);
    observed.push(input);
    return Response.json({ token: "fixture-bearer" });
  });
  await transport(api + "/api/v1/auth/login", { method: "POST", body: "{}" });
  await transport("https://unrelated.example.test/api/v1/me");
  await transport(api + "/health");
  assert.equal(observed[1].headers.get("Authorization"), null);
  assert.equal(observed[2].headers.get("Authorization"), null);
  assert.throws(() => nativeSessionFetch("http://unrelated.example.test"), /trusted HTTPS/);
});
