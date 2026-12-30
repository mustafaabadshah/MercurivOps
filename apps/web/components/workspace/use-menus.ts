"use client";

import { useEffect } from "react";

export const MENU_OPENED = "mercurivops-menu-opened";

const openMenus = () => [...document.querySelectorAll<HTMLDetailsElement>("details[data-menu][open]")];

export function closeMenus(keep?: Node | null) {
  for (const menu of openMenus()) if (!keep || !menu.contains(keep)) menu.open = false;
}

const items = (menu: HTMLElement) => [...menu.querySelectorAll<HTMLElement>("summary ~ * :is(button, a[href]):not(:disabled)")]
  .filter(item => item.offsetParent !== null);

/** One behaviour for every menu marked ``data-menu``: one open at a time, Escape and outside clicks close it,
 * focus goes back to the button that opened it, and the arrow keys move through it. */
export function useMenus(page: string) {
  useEffect(() => { closeMenus(); }, [page]);

  useEffect(() => {
    const trigger = (menu: HTMLDetailsElement) => menu.querySelector<HTMLElement>("summary");

    function opened(event: Event) {
      const menu = event.target;
      if (!(menu instanceof HTMLDetailsElement) || !menu.matches("[data-menu]") || !menu.open) return;
      closeMenus(menu);
      window.dispatchEvent(new Event(MENU_OPENED));
    }
    function outside(event: PointerEvent) { closeMenus(event.target as Node); }
    function chosen(event: MouseEvent) {
      const item = (event.target as Element).closest("button, a[href]");
      const menu = item?.closest<HTMLDetailsElement>("details[data-menu]");
      if (!item || !menu || item.closest("[data-keep-open]")) return;
      // After the item's own handler, which may open a popup and take the focus itself.
      window.setTimeout(() => {
        const held = menu.contains(document.activeElement) || document.activeElement === document.body;
        menu.open = false;
        if (held) trigger(menu)?.focus();
      });
    }
    function key(event: KeyboardEvent) {
      if (event.key === "Escape") {
        const menu = openMenus().at(-1);
        if (!menu) return;
        event.preventDefault();
        event.stopPropagation();
        menu.open = false;
        trigger(menu)?.focus();
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const target = event.target as HTMLElement;
      const menu = target.closest<HTMLDetailsElement>("details[data-menu]");
      // A list or a text box keeps the arrow keys for itself.
      if (!menu || target.matches("input, select, textarea")) return;
      const onTrigger = target === trigger(menu);
      if (onTrigger && !menu.open) {
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        menu.open = true;
      }
      const list = items(menu);
      if (!list.length) return;
      event.preventDefault();
      const at = list.indexOf(target);
      const next = event.key === "Home" ? 0 : event.key === "End" ? list.length - 1
        : event.key === "ArrowDown" ? (at + 1) % list.length : at <= 0 ? list.length - 1 : at - 1;
      list[next].focus();
    }

    // "toggle" does not bubble, so it is caught on the way down.
    document.addEventListener("toggle", opened, true);
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("click", chosen);
    document.addEventListener("keydown", key, true);
    return () => {
      document.removeEventListener("toggle", opened, true);
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("click", chosen);
      document.removeEventListener("keydown", key, true);
    };
  }, []);
}
