"use strict";

const $ = (id) => document.getElementById(id);
let csrf = null;
let action_id = null;
let poller = null;

function fromBase64url(value) {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "="));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function toBase64url(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function optionsForBrowser(options, registration) {
  options.challenge = fromBase64url(options.challenge);
  if (registration) {
    options.user.id = fromBase64url(options.user.id);
    for (const item of options.excludeCredentials || []) item.id = fromBase64url(item.id);
  } else {
    for (const item of options.allowCredentials || []) item.id = fromBase64url(item.id);
  }
  return options;
}

async function api(path, body, authenticated = true) {
  const headers = {"content-type": "application/json"};
  if (authenticated && csrf) headers["x-orchestrator-csrf"] = csrf;
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers, credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error("La solicitud local no está disponible.");
  return response.json();
}

async function enroll() {
  const started = await api("/api/enrollment/options", undefined, false);
  const credential = await navigator.credentials.create({
    publicKey: optionsForBrowser(started.options, true),
  });
  const result = await api("/api/enrollment/complete", {
    code: $("enrollment-code").value,
    challenge_id: started.challenge_id,
    response: credential.toJSON(),
  }, false);
  const credential_id = toBase64url(credential.rawId);
  localStorage.setItem("orchestrator_credential_id", credential_id);
  $("credential-id").value = credential_id;
  $("recovery-key").textContent = "Guarda esta clave de recuperación ahora: " + result.recovery_key;
}

async function login() {
  const credential_id = $("credential-id").value;
  const started = await api("/api/login/begin", {credential_id}, false);
  const credential = await navigator.credentials.get({
    publicKey: optionsForBrowser(started.options, false),
  });
  const result = await api("/api/login/complete", {
    challenge_id: started.challenge_id, response: credential.toJSON(),
  }, false);
  csrf = result.csrf;
  localStorage.setItem("orchestrator_credential_id", credential_id);
  $("message").textContent = "Sesión local iniciada.";
}

async function start() {
  const result = await api("/api/actions", {worker_id: $("worker-id").value});
  action_id = result.action_id;
  $("action-id").textContent = action_id;
  $("scope-worker-id").textContent = result.worker_id;
  $("request-state").textContent = result.state;
  $("result").textContent = "";
  if (poller) clearInterval(poller);
  poller = setInterval(poll, 500);
}

async function poll() {
  if (!action_id) return;
  try {
    const status = await api(`/api/actions/${action_id}`);
    $("request-state").textContent = status.state;
    if (status.result) $("result").textContent = JSON.stringify(status.result, null, 2);
    if (["COMPLETED", "FAILED", "RESULT_UNCERTAIN", "DENIED", "EXPIRED"].includes(status.state)) {
      clearInterval(poller);
      poller = null;
    }
  } catch {
    clearInterval(poller);
    poller = null;
    $("request-state").textContent = "RESULT_UNCERTAIN";
  }
}

async function approve() {
  if (!action_id) throw new Error("Selecciona una acción exacta.");
  const started = await api(`/api/actions/${action_id}/assertion`, {});
  const credential = await navigator.credentials.get({
    publicKey: optionsForBrowser(started.options, false),
  });
  await api(`/api/actions/${action_id}/approve`, {
    challenge_id: started.challenge_id, response: credential.toJSON(),
  });
  await poll();
}

async function deny() {
  if (!action_id) throw new Error("Selecciona una acción exacta.");
  await api(`/api/actions/${action_id}/deny`, {});
  await poll();
}

function bind(id, operation) {
  $(id).addEventListener("click", async () => {
    try {
      await operation();
    } catch {
      $("message").textContent = "La operación local no pudo completarse.";
    }
  });
}

$("credential-id").value = localStorage.getItem("orchestrator_credential_id") || "";
bind("enroll", enroll);
bind("login", login);
bind("start", start);
bind("approve", approve);
bind("deny", deny);
bind("logout", async () => {
  await api("/api/logout", {});
  csrf = null;
  action_id = null;
  if (poller) clearInterval(poller);
  $("message").textContent = "Sesión cerrada.";
});
