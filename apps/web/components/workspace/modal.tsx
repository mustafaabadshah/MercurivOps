"use client";

import { useEffect, useRef, type ReactNode } from "react";

/** A pop-up over the page, so connecting an app happens where it was clicked. */
export function Modal({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    if (!dialog.open) dialog.showModal();
    dialog.querySelector<HTMLElement>(".connect-popup-body input:not([readonly]), .connect-popup-body select")?.focus();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} className="connect-popup" aria-label={label}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="connect-popup-body">
      <button type="button" className="ghost connect-popup-close" aria-label="Close" onClick={onClose}>×</button>
      {children}
    </div>
  </dialog>;
}
