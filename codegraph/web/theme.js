(() => {
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const key = "codegraph-theme";
  let preference;
  let pulse;
  try { preference = localStorage.getItem(key); } catch { /* Use the system preference. */ }

  function apply(interactive = false) {
    const theme = ["light", "dark"].includes(preference) ? preference : system.matches ? "dark" : "light";
    const previous = root.dataset.theme;
    root.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').content = theme === "dark" ? "#1c1b19" : "#eaeced";
    for (const button of document.querySelectorAll("[data-set-theme]")) {
      button.setAttribute("aria-pressed", String(button.dataset.setTheme === theme));
    }
    document.dispatchEvent(new Event("codegraph:theme"));
    if (interactive && previous !== theme && !reducedMotion.matches) {
      pulse?.cancel();
      pulse = document.querySelector(".theme-pulse").animate([
        { opacity: .84, transform: "scale(.8)" },
        { opacity: .48, transform: "scale(1)" },
        { opacity: 0, transform: "scale(1.22)" },
      ], { duration: 330, easing: "steps(6, end)" });
    }
  }

  apply();
  system.addEventListener("change", () => apply());
  reducedMotion.addEventListener("change", () => { if (reducedMotion.matches) pulse?.cancel(); });
  document.addEventListener("DOMContentLoaded", () => {
    for (const button of document.querySelectorAll("[data-set-theme]")) {
      button.addEventListener("click", () => {
        preference = button.dataset.setTheme;
        try { localStorage.setItem(key, preference); } catch { /* Keep the choice for this page. */ }
        apply(true);
      });
    }
    apply();
  });
})();
