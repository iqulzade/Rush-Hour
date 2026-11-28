// Keeps the phone's screen on while a game runs (the Screen Wake Lock API, which the page's
// Permissions-Policy allows). The browser drops the lock whenever the page is hidden, so it is
// asked for again when the page shows. Where the API is missing or refuses (battery saver),
// nothing breaks: the phone may just dim.

export class Awake {
  constructor({ wakeLock = globalThis.navigator?.wakeLock, isHidden = () => document.hidden } = {}) {
    this.api = wakeLock;
    this.isHidden = isHidden;
    this.wanted = false;
    this.lock = null;
    this.asking = false;
  }

  get held() {
    return this.lock !== null;
  }

  /** Keep the screen on (true) or let it sleep (false). */
  set(wanted) {
    this.wanted = wanted;
    if (wanted) this.take();
    else this.drop();
  }

  /** Ask for the lock if it is wanted and not held; also called when the page shows again. */
  async take() {
    if (!this.wanted || this.lock || this.asking || !this.api || this.isHidden()) return;
    this.asking = true;
    try {
      const lock = await this.api.request("screen");
      if (this.wanted && !this.lock) {
        this.lock = lock;
        lock.addEventListener?.("release", () => {
          if (this.lock === lock) this.lock = null;
        });
      } else {
        lock.release().catch(() => {});        // no longer wanted while we asked
      }
    } catch {
      // refused: the screen may sleep, the game goes on
    } finally {
      this.asking = false;
    }
  }

  drop() {
    const lock = this.lock;
    this.lock = null;
    if (lock) lock.release().catch(() => {});
  }
}
