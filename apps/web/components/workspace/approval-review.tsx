"use client";

import { createContext, type ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";

type ReviewRequest = { id: string; title: string; target: HTMLElement };
const ReviewQueue = createContext<((request: ReviewRequest) => () => void) | null>(null);

export function ApprovalReview({ children }: { children: ReactNode }) {
  const [requests, setRequests] = useState<ReviewRequest[]>([]);
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [selected, setSelected] = useState("");
  const add = useCallback((request: ReviewRequest) => {
    setRequests(items => [...items.filter(item => item.id !== request.id), request]);
    return () => setRequests(items => items.filter(item => item.target !== request.target));
  }, []);
  const request = requests.find(item => item.id === selected) ?? requests.find(item => !dismissed.includes(item.id));

  function close() {
    if (!request) return;
    setDismissed(ids => ids.includes(request.id) ? ids : [...ids, request.id]);
    setSelected("");
  }

  function openReview() {
    if (!request) return;
    close();
    const target = request.target;
    if (target instanceof HTMLDetailsElement) target.open = true;
    else target.querySelector("details")?.setAttribute("open", "");
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center" });
  }

  return <ReviewQueue.Provider value={add}>
    {children}
    {requests.length > 0 && <div className="approval-links" aria-label="Pending approvals">
      {requests.map(item => <button className="ghost" type="button" key={item.id} onClick={() => setSelected(item.id)}>
        Review {item.title}
      </button>)}
    </div>}
    {request && <aside className="approval-popup" role="dialog" aria-label="Approval required"
      onKeyDown={event => { if (event.key === "Escape") close(); }}>
      <div className="stack" role="status">
        <strong>Approval required</strong>
        <p>{request.title}</p>
      </div>
      <div className="row">
        <button type="button" className="primary" onClick={openReview}>Review proposal</button>
        <button type="button" className="ghost" onClick={close}>Later</button>
      </div>
    </aside>}
  </ReviewQueue.Provider>;
}

export function ApprovalMarker({ id, title }: { id: string; title: string }) {
  const add = useContext(ReviewQueue);
  const marker = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const target = marker.current?.closest<HTMLElement>("article, details");
    if (target && add) return add({ id, title, target });
  }, [add, id, title]);
  return <span ref={marker} hidden />;
}
