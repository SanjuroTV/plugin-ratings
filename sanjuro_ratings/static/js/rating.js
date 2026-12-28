// Not for me, Like, Love (templates/ratings/_rating.html): post the rating without leaving the page, then press
// the chosen button (pressing it again clears it). Without this script the form posts and the page comes back.
(function () {
  function show(form, value, message) {
    for (const button of form.querySelectorAll("[data-rate]")) {
      const on = button.dataset.rate === value;
      button.setAttribute("aria-pressed", on ? "true" : "false");
      button.value = on ? "clear" : button.dataset.rate;
    }
    const status = form.querySelector("[data-rating-status]");
    if (status) status.textContent = message || "";
  }

  document.addEventListener("submit", async (event) => {
    const form = event.target.closest("form[data-rating]");
    if (!form || !event.submitter) return;
    event.preventDefault();
    const body = new FormData(form);
    body.set("value", event.submitter.value);
    const before = form.querySelector('[data-rate][aria-pressed="true"]')?.dataset.rate || null;
    // Pressed at once; put back if the server says no.
    show(form, event.submitter.value === "clear" ? null : event.submitter.value);
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: { "X-Fragment": "1" },
      });
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      show(form, data.value, data.message);
    } catch (_error) {
      show(form, before, "Couldn’t save your rating. Try again.");
    }
  });
})();
