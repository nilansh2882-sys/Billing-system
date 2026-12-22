(() => {
  const root = document.documentElement;
  const toggle = document.getElementById("theme-toggle");
  const storageKey = "billing-system-theme";

  const systemTheme = () => window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  let theme = "light";
  try {
    const saved = localStorage.getItem(storageKey);
    theme = saved === "dark" || saved === "light" ? saved : systemTheme();
  } catch (_error) {
    theme = systemTheme();
  }

  const applyTheme = (value) => {
    root.dataset.theme = value;
    if (toggle) {
      const next = value === "dark" ? "light" : "dark";
      toggle.setAttribute("aria-label", `Switch to ${next} mode`);
      toggle.title = `Switch to ${next} mode`;
      const label = toggle.querySelector(".theme-label");
      if (label) label.textContent = value === "dark" ? "Dark" : "Light";
      const icon = toggle.querySelector(".theme-icon");
      if (icon) icon.textContent = value === "dark" ? "☾" : "☼";
    }
  };

  applyTheme(theme);
  toggle?.addEventListener("click", () => {
    theme = root.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(theme);
    try { localStorage.setItem(storageKey, theme); } catch (_error) { /* Theme still applies for this page. */ }
  });

  document.getElementById("category")?.addEventListener("change", (event) => {
    event.currentTarget.form?.requestSubmit();
  });

  document.querySelectorAll(".flash-close").forEach((button) => {
    button.addEventListener("click", () => button.closest(".flash")?.remove());
  });

  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  document.querySelectorAll("form[data-single-submit]").forEach((form) => {
    form.addEventListener("submit", () => {
      const button = form.querySelector("button[type='submit']");
      if (button) {
        button.disabled = true;
        button.dataset.originalText = button.textContent;
        button.textContent = "Saving invoice…";
      }
    });
  });

  const fileInput = document.getElementById("catalog-file");
  fileInput?.addEventListener("change", () => {
    const label = fileInput.closest(".upload-zone")?.querySelector("strong");
    if (label && fileInput.files?.length) label.textContent = fileInput.files[0].name;
  });

  const copyButton = document.getElementById("copy-key");
  copyButton?.addEventListener("click", async () => {
    const key = document.getElementById("issued-key")?.textContent?.trim();
    if (!key) return;
    try {
      await navigator.clipboard.writeText(key);
      copyButton.textContent = "Copied";
    } catch (_error) {
      const range = document.createRange();
      range.selectNodeContents(document.getElementById("issued-key"));
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      copyButton.textContent = "Select and copy";
    }
  });
})();
