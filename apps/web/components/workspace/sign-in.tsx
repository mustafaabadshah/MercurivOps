"use client";

import Image from "next/image";
import { FormEvent, useState } from "react";
import { apiOrigin, failureMessage, post } from "../../lib/workspace-api";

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
      <form className="stack" onSubmit={submit}>
        <label>Work email<input name="email" type="email" autoComplete="email" required /></label>
        <label>Password<input name="password" type="password" minLength={12}
          autoComplete={register ? "new-password" : "current-password"} required /></label>
        <button className="primary" disabled={busy}>{register ? "Create account" : "Sign in"}</button>
      </form>
      <button className="ghost" type="button" onClick={() => { setRegister(!register); setError(""); }}>
        {register ? "Already have an account? Sign in" : "New here? Create an account"}
      </button>
      <a className="auth-provider" href={apiOrigin + "/auth/github"}>Continue with GitHub App</a>
    </section>
  </main>;
}
