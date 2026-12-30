"use client";

import { RefObject, useCallback, useEffect, useRef, useState } from "react";

const below = () => document.documentElement.scrollHeight - window.scrollY - window.innerHeight;
const toEnd = () => window.scrollTo({ top: document.documentElement.scrollHeight });

/** A chat opens at its newest message and follows it until the person looks elsewhere.
 * It also tells the page how tall the message box is, so nothing is scrolled to a place behind it. */
export function useLatest(conversation: RefObject<HTMLElement | null>, id: string | null, busy: boolean) {
  const pinned = useRef(true);
  const [away, setAway] = useState(false);
  const jump = useCallback(() => { pinned.current = true; toEnd(); }, []);
  const release = useCallback(() => { pinned.current = false; }, []);
  useEffect(() => { pinned.current = true; }, [id]);
  useEffect(() => { if (busy) pinned.current = true; }, [busy]);
  useEffect(() => {
    const root = conversation.current;
    const box = root?.querySelector<HTMLElement>(".conversation-composer");
    if (!root || !box) return;
    const started = () => root.dataset.empty !== "true";
    const look = () => setAway(started() && below() > 240);
    // Cards that load late move the end away without the person doing anything, so only a move upwards on a page
    // of the same height lets go. That covers the scroll bar, which sends no other sign.
    let height = document.documentElement.scrollHeight, top = window.scrollY;
    const scrolled = () => {
      const tall = document.documentElement.scrollHeight;
      if (below() < 80) pinned.current = true;
      else if (window.scrollY < top && tall === height) pinned.current = false;
      height = tall; top = window.scrollY;
      look();
    };
    // Scrolling up, or opening something to read it, also lets go. Typing and sending do not.
    const reading = (event: Event) => {
      if (event instanceof WheelEvent && event.deltaY >= 0) return;
      if (!(event.target as Element).closest?.("textarea, .composer-send")) pinned.current = false;
    };
    const acts = ["wheel", "touchmove", "pointerdown", "keydown"];
    const watch = new ResizeObserver(() => {
      document.documentElement.style.setProperty("--composer-height", `${box.offsetHeight}px`);
      if (pinned.current && started()) toEnd();
      height = document.documentElement.scrollHeight;
      look();
    });
    watch.observe(root);
    watch.observe(box);
    window.addEventListener("scroll", scrolled, { passive: true });
    acts.forEach(name => window.addEventListener(name, reading, { capture: true, passive: true }));
    return () => {
      watch.disconnect();
      window.removeEventListener("scroll", scrolled);
      acts.forEach(name => window.removeEventListener(name, reading, { capture: true }));
      document.documentElement.style.removeProperty("--composer-height");
    };
  }, [conversation]);
  return { away, jump, release };
}
