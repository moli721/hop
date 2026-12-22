import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { Ellipsis, type LucideIcon } from "lucide-react";

export interface MenuAction {
  label: string;
  icon: LucideIcon;
  onSelect: () => void;
  danger?: boolean;
}

/** The actions an item needs only now and then, behind one button. */
export function MoreMenu({ label, actions, disabled }: { label: string; actions: MenuAction[]; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  // Lists clip their overflow, so the menu hangs off the page and is placed by hand.
  useLayoutEffect(() => {
    if (!open || !button.current || !menu.current) return;
    const anchor = button.current.getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = menu.current;
    const below = anchor.bottom + 6;
    menu.current.style.left = `${Math.max(8, anchor.right - width)}px`;
    menu.current.style.top = `${below + height > window.innerHeight - 8 ? Math.max(8, anchor.top - 6 - height) : below}px`;
    menu.current.querySelector("button")?.focus({ preventScroll: true });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    const onPointer = (event: PointerEvent) => {
      if (!menu.current?.contains(event.target as Element) && !button.current?.contains(event.target as Element)) close();
    };
    document.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    window.addEventListener("blur", close);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("blur", close);
    };
  }, [open]);

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Escape" || event.key === "Tab") {
      event.preventDefault();
      setOpen(false);
      button.current?.focus();
      return;
    }
    const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const items = Array.from(menu.current?.querySelectorAll("button") ?? []);
    items[(items.indexOf(document.activeElement as HTMLButtonElement) + step + items.length) % items.length]?.focus();
  }

  return <>
    <button ref={button} type="button" className="btn sm more-btn" aria-haspopup="menu" aria-expanded={open} aria-label={label} disabled={disabled} onClick={() => setOpen(!open)}>
      <Ellipsis size={15} />更多
    </button>
    {open && createPortal(
      <div ref={menu} className="more-menu" role="menu" aria-label={label} onKeyDown={onKeyDown} onClick={(event) => event.stopPropagation()}>
        {actions.map(({ label: text, icon: Icon, onSelect, danger }) => (
          <button key={text} type="button" role="menuitem" className={danger ? "danger" : ""} onClick={() => { setOpen(false); onSelect(); }}>
            <Icon size={15} />{text}
          </button>
        ))}
      </div>,
      document.body,
    )}
  </>;
}
