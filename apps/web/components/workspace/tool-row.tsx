import type { ReactNode } from "react";
import { AppLogo } from "./app-logo";

/** One connector as a row: what it is, its state, its buttons. Details appear underneath only when there are any. */
export function ToolRow({ testId, logo, mark, name, about, state, tone, actions, children }: {
  testId?: string; logo?: string; mark: string; name: string; about: string; state?: string;
  tone?: "success" | "warn" | "info"; actions?: ReactNode; children?: ReactNode;
}) {
  return <div className="tool-row" data-testid={testId}>
    <span className={`tool-mark${logo ? " logo" : ""}`} aria-hidden="true">{logo ? <AppLogo id={logo} /> : mark}</span>
    <div className="tool-text">
      <div className="tool-title"><h3>{name}</h3>
        {state && <span role="status" className={`pill ${tone ?? ""}`}>{state}</span>}</div>
      <p>{about}</p>
    </div>
    {actions && <div className="tool-actions">{actions}</div>}
    {children && <div className="tool-body">{children}</div>}
  </div>;
}
