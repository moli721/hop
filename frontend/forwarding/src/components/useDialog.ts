import { useEffect, useEffectEvent, useInsertionEffect, useRef, type RefObject } from "react";
import { place } from "../place";

/** What a dialog in the layer owes the keyboard: Escape closes the topmost one, Tab stays inside it,
 *  and closing hands focus back to where it was. */
export function useDialog(backdrop: RefObject<HTMLElement | null>, open: boolean, onClose: () => void) {
  const close = useEffectEvent(onClose);
  const before = useRef<HTMLElement | null>(null);

  // Any later, and a field with autoFocus already has the focus.
  useInsertionEffect(() => {
    if (open) before.current = place.root.activeElement as HTMLElement | null;
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (Array.from(place.layer.querySelectorAll(":scope > .modal-backdrop")).pop() !== backdrop.current) return;
      if (event.key === "Escape") close();
      if (event.key !== "Tab") return;
      const stops = Array.from(backdrop.current!.querySelectorAll<HTMLElement>("a[href], button, input, select, textarea, summary"))
        .filter((el) => !el.matches(":disabled, [tabindex='-1']") && el.offsetParent);
      const at = stops.indexOf(place.root.activeElement as HTMLElement);
      const next = event.shiftKey ? at - 1 : at + 1;
      if (at >= 0 && stops[next]) return;
      event.preventDefault();
      stops.at(event.shiftKey ? -1 : 0)?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      if (before.current?.isConnected) before.current.focus({ preventScroll: true });
    };
  }, [open]);
}
