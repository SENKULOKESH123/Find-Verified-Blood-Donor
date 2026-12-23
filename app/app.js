const bloodGroups = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"];
const dialog = document.querySelector("#auth-dialog");
const authForm = document.querySelector("#auth-form");
const authMessage = document.querySelector("#auth-message");
const authButton = document.querySelector("#auth-button");
const signoutButton = document.querySelector("#signout-button");
let authMode = "register";
let currentUser = null;

function fillBloodGroups(select) {
  bloodGroups.forEach((group) => {
    const option = document.createElement("option");
    option.value = group;
    option.textContent = group;
    select.append(option);
  });
}

document.querySelectorAll("#search-group, #request-group, #auth-group, #profile-group").forEach(fillBloodGroups);

function showMessage(element, message, success = false) {
  element.textContent = message;
  element.classList.toggle("text-success", success);
  element.classList.toggle("text-danger", !success);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  let payload = {};
  try { payload = await response.json(); } catch { /* Non-JSON errors are handled below. */ }
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
  return payload;
}

function setAuthMode(mode) {
  authMode = mode;
  authForm.reset();
  authMessage.textContent = "";
  document.querySelectorAll(".auth-tabs button").forEach((tab) => {
    const active = tab.dataset.mode === mode;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".register-field").forEach((field) => {
    field.classList.toggle("d-none", mode === "login");
  });
  document.querySelector("#auth-password").autocomplete = mode === "login" ? "current-password" : "new-password";
  document.querySelector("#auth-password").minLength = mode === "login" ? 1 : 12;
  document.querySelector("#auth-submit").textContent = mode === "login" ? "Sign in" : "Create account";
  updateDonorFields();
}

function updateDonorFields() {
  const role = document.querySelector("#auth-role").value;
  const show = authMode === "register" && ["donor", "both"].includes(role);
  document.querySelector(".donor-fields").classList.toggle("d-none", !show);
  ["#auth-group", "#auth-city", "#auth-phone"].forEach((selector) => {
    document.querySelector(selector).required = show;
  });
}

function openAuth(mode = "register") {
  setAuthMode(mode);
  if (!dialog.open) dialog.showModal();
}

async function checkSession() {
  try {
    const response = await api("/api/me");
    currentUser = response.user;
    authButton.textContent = `Hi, ${currentUser.name.split(" ")[0]}`;
    authButton.onclick = () => document.querySelector("#dashboard").scrollIntoView({ behavior: "smooth" });
    signoutButton.classList.remove("d-none");
    document.querySelector("#dashboard").classList.remove("d-none");
    const profileForm = document.querySelector("#donor-settings");
    profileForm.classList.toggle("d-none", !response.donor);
    document.querySelector("#donor-matches").classList.toggle("d-none", !response.donor);
    if (response.donor) {
      document.querySelector("#profile-group").value = response.donor.blood_group;
      document.querySelector("#profile-city").value = response.donor.city;
      document.querySelector("#profile-phone").value = response.donor.phone;
      document.querySelector("#profile-available").checked = Boolean(response.donor.available);
      document.querySelector("#profile-consent").checked = Boolean(response.donor.sms_opt_in);
      if (response.donor.available) await loadMatches();
    }
    await loadRequests();
  } catch {
    currentUser = null;
    authButton.textContent = "Sign in";
    authButton.onclick = () => openAuth("login");
    signoutButton.classList.add("d-none");
    document.querySelector("#dashboard").classList.add("d-none");
  }
}

document.querySelectorAll(".auth-tabs button").forEach((tab) => {
  tab.addEventListener("click", () => setAuthMode(tab.dataset.mode));
});
document.querySelector(".dialog-close").addEventListener("click", () => dialog.close());
document.querySelector("#auth-role").addEventListener("change", updateDonorFields);
authButton.addEventListener("click", () => openAuth(currentUser ? "register" : "login"));
document.querySelector("#donor-join").addEventListener("click", () => {
  openAuth("register");
  document.querySelector("#auth-role").value = "donor";
  updateDonorFields();
});

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = {
    email: document.querySelector("#auth-email").value.trim(),
    password: document.querySelector("#auth-password").value,
  };
  if (authMode === "register") {
    data.name = document.querySelector("#auth-name").value.trim();
    data.role = document.querySelector("#auth-role").value;
    if (["donor", "both"].includes(data.role)) {
      data.donor = {
        blood_group: document.querySelector("#auth-group").value,
        city: document.querySelector("#auth-city").value.trim(),
        phone: document.querySelector("#auth-phone").value.trim(),
        sms_opt_in: document.querySelector("#auth-consent").checked,
      };
    }
  }
  try {
    await api(`/api/${authMode}`, { method: "POST", body: JSON.stringify(data) });
    dialog.close();
    await checkSession();
  } catch (error) {
    showMessage(authMessage, error.message);
  }
});

signoutButton.addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST", body: "{}" });
    await checkSession();
  } catch (error) {
    window.alert(error.message);
  }
});

document.querySelector("#search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const results = document.querySelector("#donor-results");
  results.replaceChildren();
  if (!currentUser) {
    openAuth("login");
    showMessage(authMessage, "Sign in to search the donor directory.");
    return;
  }
  const query = new URLSearchParams();
  const group = document.querySelector("#search-group").value;
  const city = document.querySelector("#search-city").value.trim();
  if (group) query.set("blood_group", group);
  if (city) query.set("city", city);
  try {
    const response = await api(`/api/donors?${query}`);
    if (!response.donors.length) {
      results.textContent = "No available donor profiles matched those filters.";
      results.className = "results-list empty-state";
      return;
    }
    results.className = "results-list";
    response.donors.forEach((donor) => {
      const card = document.createElement("article");
      card.className = "donor-result";
      const badge = document.createElement("span");
      badge.className = "group-badge";
      badge.textContent = donor.blood_group;
      const details = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = donor.name;
      const location = document.createElement("p");
      location.textContent = donor.city;
      details.append(name, location);
      card.append(badge, details);
      results.append(card);
    });
  } catch (error) {
    results.className = "results-list empty-state";
    results.textContent = error.message;
  }
});

document.querySelector("#request-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#request-message");
  if (!currentUser) {
    openAuth("login");
    showMessage(authMessage, "Sign in or create an account to submit a blood request.");
    return;
  }
  const body = {
    blood_group: document.querySelector("#request-group").value,
    city: document.querySelector("#request-city").value.trim(),
    units: Number(document.querySelector("#request-units").value),
    urgency: document.querySelector("#request-urgency").value,
    notes: document.querySelector("#request-notes").value.trim(),
  };
  try {
    const result = await api("/api/requests", { method: "POST", body: JSON.stringify(body) });
    const delivery = result.notifications;
    showMessage(
      message,
      `Request ${result.request.tracking_code} created. ${delivery.matched_donors} opted-in matching donor(s); ${delivery.sent} SMS sent, ${delivery.failed} failed, ${delivery.not_configured} not configured.`,
      true,
    );
    await loadRequests();
  } catch (error) {
    showMessage(message, error.message);
  }
});

async function loadRequests() {
  const list = document.querySelector("#request-list");
  try {
    const result = await api("/api/requests");
    list.replaceChildren();
    if (!result.requests.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "Your blood requests will appear here.";
      list.append(empty);
      return;
    }
    result.requests.forEach((item) => {
      const card = document.createElement("article");
      card.className = "request-item";
      const badge = document.createElement("span");
      badge.className = "group-badge";
      badge.textContent = item.blood_group;
      const details = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = `${item.units} unit(s) · ${item.city}`;
      const summary = document.createElement("p");
      summary.textContent = `${item.urgency} · ${item.status} · Tracking ${item.tracking_code} · ${item.response_count} donor response(s) · ${new Date(item.created_at).toLocaleString()}`;
      details.append(title, summary);
      card.append(badge, details);
      const viewResponses = document.createElement("button");
      viewResponses.className = "btn btn-sm btn-outline-dark ms-auto";
      viewResponses.type = "button";
      viewResponses.textContent = "View responses";
      viewResponses.addEventListener("click", async () => {
        try {
          const result = await api(`/api/requests/${item.id}`);
          const panel = document.createElement("div");
          panel.className = "request-responses";
          if (result.responses.length) {
            const heading = document.createElement("strong");
            heading.textContent = "Donors who agreed to share contact details";
            panel.append(heading);
            result.responses.forEach((response) => {
              const entry = document.createElement("p");
              entry.textContent = `${response.name} · ${response.phone}`;
              panel.append(entry);
            });
          } else {
            panel.textContent = "No donors have responded yet.";
          }
          const existing = card.querySelector(".request-responses");
          if (existing) existing.replaceWith(panel);
          else card.append(panel);
        } catch (error) {
          window.alert(error.message);
        }
      });
      card.append(viewResponses);
      if (item.status === "open") {
        const actions = document.createElement("div");
        actions.className = "request-actions ms-auto d-flex flex-wrap gap-2";
        [["fulfilled", "Mark fulfilled"], ["cancelled", "Cancel"]].forEach(([status, label]) => {
          const button = document.createElement("button");
          button.className = status === "fulfilled" ? "btn btn-sm btn-outline-success" : "btn btn-sm btn-outline-secondary";
          button.type = "button";
          button.textContent = label;
          button.addEventListener("click", async () => {
            button.disabled = true;
            try {
              await api(`/api/requests/${item.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
              await loadRequests();
            } catch (error) {
              button.disabled = false;
              window.alert(error.message);
            }
          });
          actions.append(button);
        });
        card.append(actions);
      }
      list.append(card);
    });
  } catch (error) {
    list.textContent = error.message;
  }
}

async function loadMatches() {
  const list = document.querySelector("#match-list");
  try {
    const result = await api("/api/matches");
    list.replaceChildren();
    if (!result.matches.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "There are no open requests matching your profile right now.";
      list.append(empty);
      return;
    }
    result.matches.forEach((match) => {
      const card = document.createElement("article");
      card.className = "request-item";
      const badge = document.createElement("span");
      badge.className = "group-badge";
      badge.textContent = match.blood_group;
      const details = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = `${match.units} unit(s) · ${match.city}`;
      const summary = document.createElement("p");
      summary.textContent = `${match.urgency} · Tracking ${match.tracking_code} · ${new Date(match.created_at).toLocaleString()}`;
      details.append(title, summary);
      const respond = document.createElement("button");
      respond.className = "btn btn-sm btn-danger ms-auto";
      respond.type = "button";
      respond.textContent = "I can help — share my contact";
      respond.addEventListener("click", async () => {
        const consent = window.confirm("Share your name and phone number with the person who created this matching blood request?");
        if (!consent) return;
        respond.disabled = true;
        try {
          await api(`/api/requests/${match.id}/respond`, { method: "POST", body: "{}" });
          await loadMatches();
        } catch (error) {
          respond.disabled = false;
          window.alert(error.message);
        }
      });
      card.append(badge, details, respond);
      list.append(card);
    });
  } catch (error) {
    list.textContent = error.message;
  }
}

document.querySelector("#donor-settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#profile-message");
  const profile = {
    blood_group: document.querySelector("#profile-group").value,
    city: document.querySelector("#profile-city").value.trim(),
    phone: document.querySelector("#profile-phone").value.trim(),
    available: document.querySelector("#profile-available").checked,
    sms_opt_in: document.querySelector("#profile-consent").checked,
  };
  try {
    await api("/api/donors/me", { method: "PATCH", body: JSON.stringify(profile) });
    showMessage(message, "Your donor profile has been updated.", true);
    if (profile.available) await loadMatches();
    else document.querySelector("#match-list").replaceChildren();
  } catch (error) {
    showMessage(message, error.message);
  }
});

document.querySelector("#refresh-requests").addEventListener("click", loadRequests);
document.querySelector("#refresh-matches").addEventListener("click", loadMatches);
document.querySelector(".navbar-toggler").addEventListener("click", () => {
  const menu = document.querySelector(".navbar-collapse");
  const expanded = menu.classList.toggle("show");
  document.querySelector(".navbar-toggler").setAttribute("aria-expanded", String(expanded));
});
document.querySelectorAll(".navbar-nav a").forEach((link) => {
  link.addEventListener("click", () => {
    document.querySelector(".navbar-collapse").classList.remove("show");
    document.querySelector(".navbar-toggler").setAttribute("aria-expanded", "false");
  });
});
checkSession();
