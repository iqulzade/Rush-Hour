// The page's address after the "#": the tab, and the PIN when the link came from the QR
// ("#game&pin=123456"). The fragment never reaches a server or its logs; the page removes
// the PIN from the address bar once it has read it.

export const TABS = ["live", "game"];

/** {tab, pin}: pin six digits or null; with a PIN the tab is "game", else the named tab or "live". */
export function parseHash(hash) {
  const parts = String(hash || "").replace(/^#/, "").split("&");
  let pin = null;
  for (const part of parts.slice(1)) {
    const [key, value] = part.split("=");
    if (key === "pin" && /^\d{6}$/.test(value || "")) pin = value;
  }
  if (pin) return { tab: "game", pin };
  return { tab: TABS.includes(parts[0]) ? parts[0] : "live", pin: null };
}
