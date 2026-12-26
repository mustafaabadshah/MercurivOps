"use client";

import Image from "next/image";
import { FormEvent, useEffect, useState } from "react";
import { apiOrigin, failureMessage, load, post, workspaceTransportKind } from "../../lib/workspace-api";
import { forgetSeenRepositories } from "./github-app-repositories";

export function Brand() {
  return <span className="product-brand">
    <span className="product-mark"><Image src="/mercurivops-logo.webp" alt="" width={1600} height={533} unoptimized /></span>
    <strong>MercurivOps</strong>
  </span>;
}

export function SignIn({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [register, setRegister] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [methods, setMethods] = useState<{ password: boolean; github: boolean; oidc: boolean }>();
  const [optionsError, setOptionsError] = useState(false);
  const native = workspaceTransportKind() === "native";
  // Whoever signs in next must not see the last person's repository names.
  useEffect(() => forgetSeenRepositories(), []);
  useEffect(() => {
    const abort = new AbortController();
    void load<{ password: boolean; github: boolean; oidc: boolean }>("/auth/methods", abort.signal)
      .then(options => {
        if ([options.password, options.github, options.oidc].some(value => typeof value !== "boolean")) {
          throw new Error("Sign-in options are unavailable.");
        }
        setMethods(options);
      }).catch(() => { if (!abort.signal.aborted) setOptionsError(true); });
    return () => abort.abort();
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await post(register ? "/auth/register" : "/auth/login", {
        email: form.get("email"), password: form.get("password"),
      });
      await onSignedIn();
    } catch (error) {
      setError(failureMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return <main className="auth-shell">
    <section className="auth-card">
      <Brand />
      <h1>{register ? "Create your account" : "Sign in"}</h1>
      {error && <p className="banner error" role="alert">{error}</p>}
      {!methods && !optionsError && <p role="status">Loading sign-in options…</p>}
      {optionsError && <p role="alert">Sign-in options are unavailable. <button className="ghost" onClick={() => window.location.reload()}>Try again</button></p>}
      {methods?.password && <><form className="stack" onSubmit={submit}>
        <label>Work email<input name="email" type="email" autoComplete="email" required /></label>
        <label>Password<input name="password" type="password" minLength={12}
          autoComplete={register ? "new-password" : "current-password"} required /></label>
        <button className="primary" disabled={busy}>{register ? "Create account" : "Sign in"}</button>
      </form>
      <button className="ghost" type="button" onClick={() => { setRegister(!register); setError(""); }}>
        {register ? "Already have an account? Sign in" : "New here? Create an account"}
      </button></>}
      {methods?.github && !native && <a className="auth-provider" href={apiOrigin + "/auth/github"}>Continue with GitHub App</a>}
      {methods?.oidc && !native && <form action={apiOrigin + "/api/v1/auth/oidc/start"} method="post">
        <button className="auth-provider" type="submit">Continue with organization sign-in</button>
      </form>}
      {methods && !methods.password && native && <p>Use the web workspace to sign in. Desktop sign-in is not enabled for this server.</p>}
    </section>
  </main>;
}
