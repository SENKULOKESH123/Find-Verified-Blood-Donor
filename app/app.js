const bloodGroups = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"];
const dialog = document.querySelector("#auth-dialog");
const authForm = document.querySelector("#auth-form");
const authMessage = document.querySelector("#auth-message");
const authButton = document.querySelector("#auth-button");
const signoutButton = document.querySelector("#signout-button");
let authMode = "register";
let currentUser = null;
let currentHospital = null;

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

function numberOrNull(value) {
  const text = String(value ?? "").trim();
  if (!text) return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) ? parsed : null;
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

// ---------------------------------------------------------------- auth dialog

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
  updateRoleFields();
}

function updateRoleFields() {
  const role = document.querySelector("#auth-role").value;
  const register = authMode === "register";
  const showHospital = register && role === "hospital";
  const showDonor = register && role === "donor";
  document.querySelector(".hospital-fields").classList.toggle("d-none", !showHospital);
  document.querySelector(".donor-fields").classList.toggle("d-none", !showDonor);
  document.querySelectorAll(".hospital-fields input, .hospital-fields select").forEach((field) => {
    field.required = showHospital && field.id !== "auth-institution-type";
  });
  ["#auth-group", "#auth-city", "#auth-phone"].forEach((selector) => {
    document.querySelector(selector).required = showDonor;
  });
}

function openAuth(mode = "register") {
  setAuthMode(mode);
  if (!dialog.open) dialog.showModal();
}

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = {
    email: document.querySelector("#auth-email").value.trim(),
    password: document.querySelector("#auth-password").value,
  };
  if (authMode === "register") {
    data.name = document.querySelector("#auth-name").value.trim();
    data.role = document.querySelector("#auth-role").value;
    if (data.role === "hospital") {
      data.institution_name = document.querySelector("#auth-institution").value.trim();
      data.institution_type = document.querySelector("#auth-institution-type").value;
      data.license_number = document.querySelector("#auth-license").value.trim();
      data.contact_phone = document.querySelector("#auth-hospital-phone").value.trim();
      data.address = document.querySelector("#auth-address").value.trim();
      data.city = document.querySelector("#auth-hospital-city").value.trim();
      data.state = document.querySelector("#auth-hospital-state").value.trim();
    } else {
      data.blood_group = document.querySelector("#auth-group").value;
      data.city = document.querySelector("#auth-city").value.trim();
      data.phone = document.querySelector("#auth-phone").value.trim();
      data.sms_opt_in = document.querySelector("#auth-consent").checked;
      data.ivr_opt_in = document.querySelector("#auth-ivr-consent").checked;
    }
  }
  const endpoint = authMode === "register" && data.role === "hospital" ? "/api/hospitals/register" : `/api/${authMode}`;
  try {
    await api(endpoint, { method: "POST", body: JSON.stringify(data) });
    dialog.close();
    await checkSession();
    if (data.role === "hospital" && authMode === "register") {
      showMessage(document.querySelector("#hospital-message"), "Registration submitted. An administrator will verify your credentials.", true);
    }
  } catch (error) {
    showMessage(authMessage, error.message);
  }
});

document.querySelectorAll(".auth-tabs button").forEach((tab) => {
  tab.addEventListener("click", () => setAuthMode(tab.dataset.mode));
});
document.querySelector(".dialog-close").addEventListener("click", () => dialog.close());
document.querySelector("#auth-role").addEventListener("change", updateRoleFields);
document.querySelector("#hospital-signin").addEventListener("click", () => openAuth("login"));
document.querySelector("#donor-join").addEventListener("click", () => {
  openAuth("register");
  document.querySelector("#auth-role").value = "donor";
  updateRoleFields();
});
authButton.addEventListener("click", () => {
  if (!currentUser) {
    openAuth("login");
    return;
  }
  document.querySelector("#dashboard").scrollIntoView({ behavior: "smooth" });
});

signoutButton.addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST", body: "{}" });
    await checkSession();
  } catch (error) {
    window.alert(error.message);
  }
});

// ------------------------------------------------------------------- session

function setVisible(selector, visible) {
  document.querySelector(selector).classList.toggle("d-none", !visible);
}

async function checkSession() {
  try {
    const response = await api("/api/me");
    currentUser = response.user;
    currentHospital = response.hospital;
    authButton.textContent = `Hi, ${currentUser.name.split(" ")[0]}`;
    signoutButton.classList.remove("d-none");
    setVisible("#dashboard", true);

    const isDonor = currentUser.role === "donor";
    const isHospital = currentUser.role === "hospital";
    const isAdmin = currentUser.role === "admin";

    document.querySelector("#dashboard-title").textContent = isAdmin ? "Verification queue" : "Your requests";
    setVisible("#donor-settings", isDonor && Boolean(response.donor));
    setVisible("#donor-matches", isDonor && Boolean(response.donor));
    setVisible("#admin-panel", isAdmin);
    setVisible("#hospital-panel", isHospital && Boolean(response.hospital));
    setVisible("#stock-form", isHospital && response.hospital?.status === "approved");
    setVisible("#request-form", isHospital && response.hospital?.status === "approved");
    setVisible("#request-list", !isAdmin);

    if (isHospital && response.hospital) {
      renderHospitalStatus(response.hospital);
      if (response.hospital.status === "approved") await loadStock();
    }
    if (isHospital && response.hospital?.status === "approved") {
      document.querySelector("#request-city").value = response.hospital.city || "";
      document.querySelector("#request-lat").value = response.hospital.latitude ?? "";
      document.querySelector("#request-lng").value = response.hospital.longitude ?? "";
    }
    if (isDonor && response.donor) {
      document.querySelector("#profile-group").value = response.donor.blood_group;
      document.querySelector("#profile-city").value = response.donor.city;
      document.querySelector("#profile-phone").value = response.donor.phone;
      document.querySelector("#profile-lat").value = response.donor.latitude ?? "";
      document.querySelector("#profile-lng").value = response.donor.longitude ?? "";
      document.querySelector("#profile-last-donation").value = response.donor.last_donation_date || "";
      document.querySelector("#profile-available").checked = Boolean(response.donor.available);
      document.querySelector("#profile-sms").checked = Boolean(response.donor.sms_opt_in);
      document.querySelector("#profile-ivr").checked = Boolean(response.donor.ivr_opt_in);
      if (response.donor.available && response.donor.eligible) await loadMatches();
      else if (response.donor.available && !response.donor.eligible) {
        const list = document.querySelector("#match-list");
        list.replaceChildren();
        const note = document.createElement("p");
        note.className = "empty-state";
        note.textContent = `You are inside the 90-day post-donation cooldown (${response.donor.cooldown_remaining_days} day(s) remaining). You cannot be matched until it ends.`;
        list.append(note);
      }
    }
    if (isAdmin) await loadHospitals();
    if (!isAdmin) await loadRequests();
  } catch {
    currentUser = null;
    currentHospital = null;
    authButton.textContent = "Sign in";
    signoutButton.classList.add("d-none");
    ["#dashboard", "#donor-settings", "#donor-matches", "#admin-panel", "#hospital-panel", "#request-form", "#stock-form"].forEach((selector) => setVisible(selector, false));
  }
  document.querySelector("#hospital-form").classList.toggle("d-none", currentUser?.role === "hospital");
  document.querySelector("#hospital-onboarding-hint").classList.toggle("d-none", currentUser?.role === "hospital");
}

function buildStockGrid() {
  const grid = document.querySelector("#stock-grid");
  if (grid.childElementCount) return;
  bloodGroups.forEach((group) => {
    const field = document.createElement("label");
    field.className = "stock-field";
    const caption = document.createElement("span");
    caption.textContent = group;
    const input = document.createElement("input");
    input.type = "number";
    input.min = "0";
    input.max = "999";
    input.value = "0";
    input.id = `stock-${group.replace("+", "plus").replace("-", "minus")}`;
    input.className = "form-control";
    input.setAttribute("aria-label", `${group} units available`);
    field.append(caption, input);
    grid.append(field);
  });
}

function stockInput(group) {
  return document.querySelector(`#stock-${group.replace("+", "plus").replace("-", "minus")}`);
}

function renderStock(stock) {
  let total = 0;
  bloodGroups.forEach((group) => {
    const units = Number(stock?.[group] ?? 0);
    total += units;
    stockInput(group).value = String(units);
  });
  document.querySelector("#stock-total").textContent = `Total: ${total} units`;
}

async function loadStock() {
  try {
    buildStockGrid();
    const result = await api("/api/hospitals/stock");
    renderStock(result.stock);
  } catch {
    /* Stock is optional; a hospital that never used it simply has no rows. */
  }
}

document.querySelector("#stock-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#stock-message");
  buildStockGrid();
  const stock = {};
  bloodGroups.forEach((group) => {
    stock[group] = Number(stockInput(group).value || 0);
  });
  try {
    const result = await api("/api/hospitals/stock", {
      method: "POST",
      body: JSON.stringify({ stock }),
    });
    renderStock(result.stock);
    showMessage(message, "Blood stock updated.", true);
  } catch (error) {
    showMessage(message, error.message);
  }
});

function renderHospitalStatus(hospital) {
  const banner = document.querySelector("#hospital-status");
  banner.className = `status-banner status-${hospital.status}`;
  banner.replaceChildren();
  const heading = document.createElement("strong");
  const body = document.createElement("p");
  if (hospital.status === "approved") {
    heading.textContent = `${hospital.institution_name} is verified.`;
    body.textContent = "You can submit emergency blood requests and dispatch SMS / IVR alerts to matched donors.";
  } else if (hospital.status === "pending") {
    heading.textContent = `${hospital.institution_name} is awaiting administrator verification.`;
    body.textContent = "Requests stay locked until an administrator approves your credentials. You will be notified by email.";
  } else {
    heading.textContent = `${hospital.institution_name} was not approved.`;
    body.textContent = hospital.decision_note || "Contact the platform administrator for details.";
  }
  banner.append(heading, body);
}

// -------------------------------------------------------- hospital onboarding

document.querySelector("#hospital-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#hospital-message");
  const body = {
    institution_name: document.querySelector("#hospital-name").value.trim(),
    institution_type: document.querySelector("#hospital-type").value,
    license_number: document.querySelector("#hospital-license").value.trim(),
    contact_phone: document.querySelector("#hospital-phone").value.trim(),
    address: document.querySelector("#hospital-address").value.trim(),
    city: document.querySelector("#hospital-city").value.trim(),
    state: document.querySelector("#hospital-state").value.trim(),
    latitude: numberOrNull(document.querySelector("#hospital-lat").value),
    longitude: numberOrNull(document.querySelector("#hospital-lng").value),
  };
  try {
    await api("/api/hospitals/register", { method: "POST", body: JSON.stringify(body) });
    showMessage(message, "Registration submitted for administrator verification.", true);
    document.querySelector("#hospital-form").reset();
  } catch (error) {
    showMessage(message, error.message);
  }
});

// ------------------------------------------------------- admin verification

async function loadHospitals() {
  const list = document.querySelector("#hospital-list");
  try {
    const result = await api("/api/admin/hospitals");
    list.replaceChildren();
    if (!result.hospitals.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "No hospital registrations yet.";
      list.append(empty);
      return;
    }
    result.hospitals.forEach((hospital) => list.append(hospitalCard(hospital)));
  } catch (error) {
    list.textContent = error.message;
  }
}

function hospitalCard(hospital) {
  const card = document.createElement("article");
  card.className = "request-item";
  const badge = document.createElement("span");
  badge.className = `group-badge status-chip status-${hospital.status}`;
  badge.textContent = hospital.status;
  const details = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = `${hospital.institution_name} · ${hospital.institution_type === "blood_bank" ? "Blood bank" : "Hospital"}`;
  const summary = document.createElement("p");
  summary.textContent = `License ${hospital.license_number} · ${hospital.city}, ${hospital.state} · ${hospital.contact_person} (${hospital.contact_email}) · ${hospital.contact_phone}`;
  const address = document.createElement("p");
  address.textContent = hospital.address;
  details.append(title, summary, address);
  card.append(badge, details);

  if (hospital.status === "pending") {
    const actions = document.createElement("div");
    actions.className = "request-actions ms-auto d-flex flex-wrap gap-2";
    [["approve", "Approve", "btn btn-sm btn-outline-success"], ["reject", "Reject", "btn btn-sm btn-outline-secondary"]].forEach(([decision, label, classes]) => {
      const button = document.createElement("button");
      button.className = classes;
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", async () => {
        const note = window.prompt(`${label} this registration. Optional note for the hospital:`);
        if (note === null) return;
        button.disabled = true;
        try {
          await api(`/api/admin/hospitals/${hospital.id}/verify`, {
            method: "PATCH",
            body: JSON.stringify({ decision, note: note.trim() }),
          });
          await loadHospitals();
        } catch (error) {
          button.disabled = false;
          window.alert(error.message);
        }
      });
      actions.append(button);
    });
    card.append(actions);
  }
  return card;
}

// ------------------------------------------------------------------- searching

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
  query.set("blood_group", document.querySelector("#search-group").value);
  const city = document.querySelector("#search-city").value.trim();
  if (city) query.set("city", city);
  const latitude = numberOrNull(document.querySelector("#search-lat").value);
  const longitude = numberOrNull(document.querySelector("#search-lng").value);
  if (latitude !== null && longitude !== null) {
    query.set("latitude", String(latitude));
    query.set("longitude", String(longitude));
    query.set("radius_km", String(numberOrNull(document.querySelector("#search-radius").value) ?? 25));
  } else if (latitude !== null || longitude !== null) {
    results.className = "results-list empty-state";
    results.textContent = "Give both a latitude and a longitude, or neither.";
    return;
  }
  try {
    const response = await api(`/api/donors?${query}`);
    if (!response.donors.length) {
      results.className = "results-list empty-state";
      results.textContent = "No available donors matched those filters.";
      return;
    }
    results.className = "results-list";
    const header = document.createElement("p");
    header.className = "form-text";
    header.textContent = `Compatible donor groups for ${response.required_group}: ${response.compatible_donor_groups.join(", ")}. Phone numbers are never shown.`;
    results.append(header);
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
      const distance = donor.distance_km !== null ? ` · ${donor.distance_km} km away` : "";
      const channels = [donor.accepts_sms ? "SMS" : null, donor.accepts_ivr ? "IVR" : null].filter(Boolean);
      location.textContent = `${donor.city}${distance} · alerts: ${channels.length ? channels.join(" + ") : "portal only"}`;
      details.append(name, location);
      card.append(badge, details);
      results.append(card);
    });
  } catch (error) {
    results.className = "results-list empty-state";
    results.textContent = error.message;
  }
});

// ---------------------------------------------------------- emergency requests

document.querySelector("#request-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#request-message");
  const body = {
    blood_group: document.querySelector("#request-group").value,
    city: document.querySelector("#request-city").value.trim(),
    units: Number(document.querySelector("#request-units").value),
    urgency: document.querySelector("#request-urgency").value,
    notes: document.querySelector("#request-notes").value.trim(),
    patient_name: document.querySelector("#request-patient").value.trim(),
    radius_km: numberOrNull(document.querySelector("#request-radius").value),
  };
  const age = numberOrNull(document.querySelector("#request-age").value);
  if (age !== null) body.patient_age = age;
  const latitude = numberOrNull(document.querySelector("#request-lat").value);
  const longitude = numberOrNull(document.querySelector("#request-lng").value);
  if (latitude !== null && longitude !== null) {
    body.latitude = latitude;
    body.longitude = longitude;
  }
  try {
    const result = await api("/api/requests", { method: "POST", body: JSON.stringify(body) });
    const matching = result.matching;
    showMessage(
      message,
      `Request ${result.request.tracking_code} created. ${matching.matched_donors} compatible donor(s) matched (${matching.sms_ready} accept SMS, ${matching.ivr_ready} accept IVR). Dispatch alerts from the list below.`,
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
      empty.textContent = "Emergency requests will appear here.";
      list.append(empty);
      return;
    }
    result.requests.forEach((item) => list.append(requestCard(item)));
  } catch (error) {
    list.textContent = error.message;
  }
}

function requestCard(item) {
  const card = document.createElement("article");
  card.className = "request-item";
  const badge = document.createElement("span");
  badge.className = "group-badge";
  badge.textContent = item.blood_group;
  const details = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = `${item.units} unit(s) · ${item.city}`;
  const summary = document.createElement("p");
  summary.textContent = `${item.urgency} · ${item.status} · Tracking ${item.tracking_code} · ${item.response_count} donor response(s) · ${item.alert_count || 0} alert(s) dispatched · ${new Date(item.created_at).toLocaleString()}`;
  details.append(title, summary);

  const viewResponses = document.createElement("button");
  viewResponses.className = "btn btn-sm btn-outline-dark";
  viewResponses.type = "button";
  viewResponses.textContent = "View responses";
  viewResponses.addEventListener("click", async () => {
    try {
      const result = await api(`/api/requests/${item.id}`);
      const panel = document.createElement("div");
      panel.className = "request-responses";
      const compatible = document.createElement("p");
      compatible.textContent = `Compatible donor groups: ${result.compatible_donor_groups.join(", ")}`;
      panel.append(compatible);
      if (result.responses.length) {
        const heading = document.createElement("strong");
        heading.textContent = "Donors who agreed to share contact details";
        panel.append(heading);
        result.responses.forEach((response) => {
          const entry = document.createElement("p");
          const via = response.source === "ivr" ? "via IVR call" : "via portal";
          entry.textContent = `${response.name} · ${response.blood_group} · ${response.city} · ${response.phone} (${via})`;
          panel.append(entry);
        });
      } else {
        const none = document.createElement("p");
        none.textContent = "No donors have responded yet.";
        panel.append(none);
      }
      const alertEntries = Object.entries(result.alerts || {});
      if (alertEntries.length) {
        const alertHeading = document.createElement("strong");
        alertHeading.textContent = "Alert outcomes";
        panel.append(alertHeading);
        alertEntries.forEach(([channel, outcomes]) => {
          const line = document.createElement("p");
          line.textContent = `${channel.toUpperCase()}: ${Object.entries(outcomes).map(([key, value]) => `${key} ${value}`).join(", ")}`;
          panel.append(line);
        });
      }
      const existing = card.querySelector(".request-responses");
      if (existing) existing.replaceWith(panel);
      else card.append(panel);
    } catch (error) {
      window.alert(error.message);
    }
  });
  card.append(badge, details);

  if (item.status === "open" && (currentUser?.role === "hospital" || currentUser?.role === "admin")) {
    const alertButton = document.createElement("button");
    alertButton.className = "btn btn-sm btn-danger";
    alertButton.type = "button";
    alertButton.textContent = "Send SMS + IVR alerts";
    alertButton.addEventListener("click", async () => {
      alertButton.disabled = true;
      try {
        const result = await api("/api/alerts/send", {
          method: "POST",
          body: JSON.stringify({ request_id: item.id, channels: ["sms", "ivr"] }),
        });
        const sms = result.channels.sms;
        const ivr = result.channels.ivr;
        window.alert(
          `Matched donors: ${result.matched_donors}\n` +
          `SMS — sent ${sms.sent}, failed ${sms.failed}, not configured ${sms.not_configured}, skipped ${sms.skipped}\n` +
          `IVR — sent ${ivr.sent}, failed ${ivr.failed}, not configured ${ivr.not_configured}, skipped ${ivr.skipped}`,
        );
        await loadRequests();
      } catch (error) {
        alertButton.disabled = false;
        window.alert(error.message);
      }
    });
    card.append(alertButton);
  }

  if (item.status === "open" && currentUser?.role === "hospital") {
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

  const actionRow = document.createElement("div");
  actionRow.className = "request-actions ms-auto d-flex flex-wrap gap-2";
  actionRow.append(viewResponses);
  card.append(actionRow);
  return card;
}

// -------------------------------------------------------------- donor matches

async function loadMatches() {
  const list = document.querySelector("#match-list");
  try {
    const result = await api("/api/matches");
    list.replaceChildren();
    if (!result.matches.length) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "There are no open compatible requests near you right now.";
      list.append(empty);
      return;
    }
    result.matches.forEach((match) => list.append(matchCard(match)));
  } catch (error) {
    list.textContent = error.message;
  }
}

function matchCard(match) {
  const card = document.createElement("article");
  card.className = "request-item";
  const badge = document.createElement("span");
  badge.className = "group-badge";
  badge.textContent = match.blood_group;
  const details = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = `${match.units} unit(s) · ${match.city}${match.distance_km !== null ? ` · ${match.distance_km} km` : ""}`;
  const summary = document.createElement("p");
  summary.textContent = `${match.institution_name} · ${match.urgency} · Tracking ${match.tracking_code} · ${new Date(match.created_at).toLocaleString()}`;
  details.append(title, summary);
  const respond = document.createElement("button");
  respond.className = "btn btn-sm btn-danger ms-auto";
  respond.type = "button";
  respond.textContent = "I can help — share my contact";
  respond.addEventListener("click", async () => {
    const consent = window.confirm("Share your name and phone number with the hospital that created this matching blood request?");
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
  return card;
}

document.querySelector("#donor-settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = document.querySelector("#profile-message");
  const profile = {
    blood_group: document.querySelector("#profile-group").value,
    city: document.querySelector("#profile-city").value.trim(),
    phone: document.querySelector("#profile-phone").value.trim(),
    latitude: numberOrNull(document.querySelector("#profile-lat").value),
    longitude: numberOrNull(document.querySelector("#profile-lng").value),
    available: document.querySelector("#profile-available").checked,
    sms_opt_in: document.querySelector("#profile-sms").checked,
    ivr_opt_in: document.querySelector("#profile-ivr").checked,
    last_donation_date: document.querySelector("#profile-last-donation").value || null,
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

document.querySelector("#refresh-requests").addEventListener("click", () => {
  if (currentUser?.role === "admin") loadHospitals();
  else loadRequests();
});
document.querySelector("#refresh-hospitals").addEventListener("click", loadHospitals);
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
