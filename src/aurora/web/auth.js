const registering = window.location.pathname.endsWith("/register");
const form = document.querySelector("#auth-form");
const submit = form.querySelector("button");
const status = document.querySelector("#auth-status");
const password = document.querySelector("#password");
const switchPage = document.querySelector("#auth-switch");
const panel = document.querySelector(".auth-panel");

if (registering) {
  document.querySelector("#auth-heading").textContent = "注册";
  submit.textContent = "注册";
  password.autocomplete = "new-password";
  password.minLength = 8;
  switchPage.href = "login";
  switchPage.textContent = "返回登录";
}

switchPage.addEventListener("click", async (event) => {
  if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches || !panel.animate) return;
  event.preventDefault();
  if (panel.inert) return;
  panel.inert = true;
  const exit = panel.animate([
    { opacity: 1, transform: "translateX(0)" },
    { opacity: 0, transform: "translateX(-28px)" },
  ], { duration: 180, easing: "ease-in", fill: "forwards" });
  try {
    await exit.finished;
  } finally {
    window.location.assign(switchPage.href);
  }
});

window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  panel.getAnimations().forEach((animation) => animation.cancel());
  panel.inert = false;
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  submit.disabled = true;
  status.textContent = "";
  try {
    const action = registering ? "register" : "login";
    const response = await fetch(`api/v1/auth/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    if (!response.ok) {
      status.textContent = (await response.json()).error.message;
      return;
    }
    window.location.replace("./");
  } catch {
    status.textContent = registering ? "注册请求失败，请重试" : "登录请求失败，请重试";
  } finally {
    submit.disabled = false;
  }
});
