import { parseHash } from "/static/js/route.js";
import { eq } from "./assert.js";

export const tests = [
  ["the tabs", () => {
    eq(parseHash(""), { tab: "live", pin: null });
    eq(parseHash("#live"), { tab: "live", pin: null });
    eq(parseHash("#game"), { tab: "game", pin: null });
    eq(parseHash("#elsewhere"), { tab: "live", pin: null });
  }],

  ["the QR's link carries the PIN to the Game tab", () => {
    eq(parseHash("#game&pin=123456"), { tab: "game", pin: "123456" });
    eq(parseHash("#live&pin=012345"), { tab: "game", pin: "012345" });
  }],

  ["only six digits count as a PIN", () => {
    for (const bad of ["12345", "1234567", "12a456", "", "123 456", "１２３４５６"]) {
      eq(parseHash(`#game&pin=${bad}`), { tab: "game", pin: null }, `pin ${bad}`);
    }
    eq(parseHash("#game&nick=Ayla"), { tab: "game", pin: null });
  }],
];
