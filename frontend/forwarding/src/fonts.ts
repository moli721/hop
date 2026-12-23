import regular from "@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2?url";
import medium from "@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-500-normal.woff2?url";

// A shadow root ignores @font-face rules of its own, so the document gets the fonts. They load on first use.
for (const [weight, url] of [["400", regular], ["500", medium]]) {
  document.fonts.add(new FontFace("IBM Plex Mono", `url(${url})`, { weight, display: "swap" }));
}
