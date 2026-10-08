// Close an album or playlist panel left open with nobody using it, so whoever picks up the app next
// starts at the wall. Now playing stays up: it's worth glancing at. Timers stall while the app is in
// the background, so this compares timestamps and also checks the moment the app comes back.
const IDLE_MS = 3 * 60 * 1000;
const detail = document.getElementById("detail");
let lastActive = Date.now();

for (const type of ["pointerdown", "keydown", "wheel", "touchmove"]) {
  document.addEventListener(type, () => { lastActive = Date.now(); }, { passive: true, capture: true });
}

function closeIfIdle() {
  if (Date.now() - lastActive < IDLE_MS || !detail.querySelector("[data-idle-close]")) return;
  detail.innerHTML = "";
  document.getElementById("art-full").classList.remove("open");  // its full-screen cover, if showing
}

setInterval(closeIfIdle, 15000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") closeIfIdle(); });
