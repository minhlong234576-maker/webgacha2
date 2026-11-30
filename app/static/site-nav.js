const navGroup = document.querySelector("[data-nav-group]");

if (navGroup) {
  const trigger = navGroup.querySelector("[data-nav-trigger]");
  const menu = navGroup.querySelector("[data-nav-menu]");

  if (trigger && menu) {
    const setOpen = (open) => {
      trigger.setAttribute("aria-expanded", String(open));
      menu.hidden = !open;
    };

    trigger.addEventListener("click", () => {
      setOpen(trigger.getAttribute("aria-expanded") !== "true");
    });

    navGroup.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && trigger.getAttribute("aria-expanded") === "true") {
        setOpen(false);
        trigger.focus();
      }
    });

    navGroup.addEventListener("focusout", (event) => {
      if (!navGroup.contains(event.relatedTarget)) setOpen(false);
    });

    document.addEventListener("pointerdown", (event) => {
      if (!navGroup.contains(event.target)) setOpen(false);
    });
  }
}
