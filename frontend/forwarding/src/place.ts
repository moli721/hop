/** Where the pages run: in a shadow root inside the admin, or as Telegram's Mini App. */
export interface Place {
  telegram: boolean;
  /** Goes before every API path. */
  api: string;
  /** The Mini App's session; the admin's is a cookie. */
  token: string;
  root: Document | ShadowRoot;
  /** Holds dialogs, menus and pickers, clear of the page's own containers. */
  layer: HTMLElement;
  /** Hop's address as other devices reach it. */
  publicOrigin: () => string;
  tell: (message: string, isError?: boolean) => void;
  openView: (view: string) => void;
  onUnauthorized: () => void;
}

export let place = {} as Place;

export function setPlace(next: Partial<Place>) {
  place = { ...place, ...next };
}

/** Draws the empty frame the pages live in and makes it the current place. */
export function settle(parent: HTMLElement | ShadowRoot, rest: Omit<Place, "root" | "layer" | "token">) {
  const [app, page, layer] = ["app", "page", "layer"].map((name) => {
    const el = document.createElement("div");
    el.className = name;
    return el;
  });
  app.append(page, layer);
  parent.append(app);
  setPlace({ token: "", root: parent instanceof ShadowRoot ? parent : document, layer, ...rest });
  return { app, page };
}

/** Outside the shadow root an event only names its host, so ask for the element inside. */
export const targetOf = (event: Event) => event.composedPath()[0] as Element;

/** Scrolling inside a shadow root cannot be heard from outside it, so both sides are watched. */
export function onAnyScroll(run: () => void) {
  const sides = [document, place.root];
  sides.forEach((side) => side.addEventListener("scroll", run, true));
  return () => sides.forEach((side) => side.removeEventListener("scroll", run, true));
}
