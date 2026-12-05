// Light, dark, or follow the system. Stored per browser; applied as data-theme on
// <html>, which selects the token set in style.css.
import { ref, watch } from "vue";

export type ThemeChoice = "system" | "dark" | "light";

const stored = localStorage.getItem("fcs.theme");
export const themeChoice = ref<ThemeChoice>(stored === "dark" || stored === "light" ? stored : "system");

const media = window.matchMedia("(prefers-color-scheme: light)");

function apply(): void {
  const theme = themeChoice.value === "system" ? (media.matches ? "light" : "dark") : themeChoice.value;
  document.documentElement.dataset.theme = theme;
}

watch(themeChoice, (choice) => {
  if (choice === "system") localStorage.removeItem("fcs.theme");
  else localStorage.setItem("fcs.theme", choice);
  apply();
});
media.addEventListener("change", apply);
apply();

/** Cycle system → dark → light, for the one-button switch. */
export function cycleTheme(): void {
  const order: ThemeChoice[] = ["system", "dark", "light"];
  themeChoice.value = order[(order.indexOf(themeChoice.value) + 1) % order.length];
}

export const themeLabel = (c: ThemeChoice) => ({ system: "System theme", dark: "Dark theme", light: "Light theme" })[c];
export const themeIcon = (c: ThemeChoice) => ({ system: "◐", dark: "☾", light: "☀" })[c];
