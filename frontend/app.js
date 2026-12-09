"use strict";

const API_BASE_URL = "http://localhost:8000";
const STORAGE_KEYS = {
  token: "nuam_idp_token",
  role: "nuam_idp_role",
  user: "nuam_idp_user",
};
const VALID_ROLES = ["Corredor", "Analista", "Administrador"];
const ROLE_CREDENTIALS = {
  Corredor: { email: "corredor@nuam.cl", password: "Pass1234!" },
  Analista: { email: "analista@nuam.cl", password: "Pass1234!" },
  Administrador: { email: "admin@nuam.cl", password: "Pass1234!" },
};
const FIELD_NAMES = [
  "pais",
  "emisor",
  "identificador_tributario",
  "periodo_tributario",
  "monto_total",
  "tipo_certificado",
];
const FACTOR_INDICES = Array.from({ length: 12 }, (_, index) => index + 8);
const VIEW_LABELS = {
  dashboard: "Dashboard",
  upload: "Carga de documentos",
  qualifications: "Calificaciones tributarias",
  exceptions: "Panel de excepciones",
};

const state = {
  token: null,
  role: null,
  user: null,
  currentView: "dashboard",
  certificates: [],
  exceptions: [],
  selectedException: null,
  selectedFile: null,
  pdfObjectUrl: null,
  uploadPreviewUrl: null,
  qualifications: [],
  qualificationMode: "factor",
  editingQualification: null,
  qualificationSaving: false,
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

class ApiError extends Error {
  constructor(message, statusCode) {
    super(message);
    this.name = "ApiError";
    this.statusCode = statusCode;
  }
}

async function apiRequest(path, options = {}) {
  const { responseType, ...fetchOptions } = options;
  const headers = new Headers(fetchOptions.headers || {});
  if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
  if (fetchOptions.body && !(fetchOptions.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { ...fetchOptions, headers });
  } catch (error) {
    throw new ApiError(
      `No se pudo conectar con la API en ${API_BASE_URL}. Verifica que FastAPI esté iniciado.`,
      0,
    );
  }

  const contentType = response.headers.get("content-type") || "";
  if (!response.ok) {
    const rawError = contentType.includes("application/json")
      ? await response.json()
      : await response.text();
    const message = typeof rawError === "object" && rawError !== null
      ? rawError.detail || rawError.message || `Error HTTP ${response.status}`
      : rawError || `Error HTTP ${response.status}`;
    throw new ApiError(String(message), response.status);
  }
  return responseType === "blob"
    ? response.blob()
    : contentType.includes("application/json")
      ? response.json()
      : response.text();
}

function showToast(message, type = "success", duration = 4200) {
  const toast = document.createElement("div");
  toast.className = `toast${type === "error" ? " toast-error" : type === "warning" ? " toast-warning" : ""}`;
  const icon = document.createElement("i");
  icon.className = `fa-solid ${type === "error" ? "fa-circle-exclamation" : type === "warning" ? "fa-triangle-exclamation" : "fa-circle-check"}`;
  icon.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  text.textContent = message;
  toast.append(icon, text);
  $("#toast-region").append(toast);
  window.setTimeout(() => toast.remove(), duration);
}

function setInlineError(element, message = "") {
  element.textContent = message;
  element.hidden = !message;
}

function safeText(value, fallback = "—") {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

function formatNumber(value, maximumFractionDigits = 2) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return new Intl.NumberFormat("es-CL", { maximumFractionDigits }).format(number);
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("es-CL", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function getCertificatePayload(certificate) {
  return certificate?.payload || {};
}

function getExtractedData(certificate) {
  return getCertificatePayload(certificate).datos_extraidos_ia || certificate?.datos_extraidos || {};
}

function createStatusBadge(status) {
  const badge = document.createElement("span");
  const config = {
    APROBADO_AUTOMATICO: { className: "status-approved", icon: "fa-circle-check", label: "Aprobado auto." },
    PENDIENTE_EXCEPCION: { className: "status-pending", icon: "fa-circle-exclamation", label: "Pendiente" },
    APROBADO_MANUAL: { className: "status-manual", icon: "fa-user-check", label: "Aprobado manual" },
  }[status] || { className: "status-manual", icon: "fa-circle-question", label: safeText(status, "Sin estado") };
  badge.className = `status-badge ${config.className}`;
  const icon = document.createElement("i");
  icon.className = `fa-solid ${config.icon}`;
  icon.setAttribute("aria-hidden", "true");
  badge.append(icon, document.createTextNode(config.label));
  return badge;
}

function setScoreBadge(element, score) {
  const numericScore = Number(score);
  element.className = `score-pill ${Number.isFinite(numericScore) && numericScore >= 90 ? "score-good" : "score-low"}`;
  const icon = document.createElement("i");
  icon.className = "fa-solid fa-bullseye";
  icon.setAttribute("aria-hidden", "true");
  element.replaceChildren(icon, document.createTextNode(` Confianza ${Number.isFinite(numericScore) ? formatNumber(numericScore, 0) : "—"}%`));
}

function userCanAccess(view) {
  if (view === "dashboard") return VALID_ROLES.includes(state.role);
  if (view === "upload") return ["Corredor", "Administrador"].includes(state.role);
  if (view === "qualifications") return state.role === "Corredor";
  if (view === "exceptions") return ["Analista", "Administrador"].includes(state.role);
  return false;
}

function applyRoleVisibility() {
  $$("[data-roles]").forEach((element) => {
    const allowedRoles = element.dataset.roles.split(",").map((role) => role.trim());
    element.hidden = !allowedRoles.includes(state.role);
  });
}

function renderUserIdentity() {
  const displayName = state.user?.nombre || state.user?.email || "Usuario";
  $("#user-name").textContent = displayName;
  $("#user-role").textContent = state.role || "";
  $("#user-avatar").textContent = displayName
    .split(/[\s@._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("") || "NU";
}

function setView(view) {
  if (!userCanAccess(view)) {
    showToast("Tu rol no tiene acceso a esta sección.", "warning");
    return false;
  }
  state.currentView = view;
  $$(".view-section").forEach((section) => {
    section.hidden = section.id !== `view-${view}`;
  });
  $$(".nav-link").forEach((link) => {
    link.classList.toggle("active", link.dataset.view === view);
  });
  $("#current-section-label").textContent = VIEW_LABELS[view];
  return true;
}

async function navigateTo(view, selectedCertificateId = null) {
  if (!setView(view)) return;
  if (view === "dashboard") await loadDashboard();
  if (view === "qualifications") await loadQualifications();
  if (view === "exceptions") await loadExceptions(selectedCertificateId);
}

function showApplication() {
  $("#login-screen").hidden = true;
  $("#application").hidden = false;
  applyRoleVisibility();
  renderUserIdentity();
}

function clearSession() {
  state.token = null;
  state.role = null;
  state.user = null;
  state.selectedFile = null;
  state.qualifications = [];
  localStorage.removeItem(STORAGE_KEYS.token);
  localStorage.removeItem(STORAGE_KEYS.role);
  localStorage.removeItem(STORAGE_KEYS.user);
  releasePdfUrl();
  releaseUploadPreview();
  $("#pdf-input").value = "";
  $("#selected-file").hidden = true;
  $("#upload-submit").disabled = true;
  $("#application").hidden = true;
  $("#login-screen").hidden = false;
  $("#login-form").reset();
  setInlineError($("#login-error"));
}

function loadSavedSession() {
  const token = localStorage.getItem(STORAGE_KEYS.token);
  const role = localStorage.getItem(STORAGE_KEYS.role);
  if (!token || !VALID_ROLES.includes(role)) return false;
  state.token = token;
  state.role = role;
  try {
    state.user = JSON.parse(localStorage.getItem(STORAGE_KEYS.user) || "{}");
  } catch {
    state.user = {};
  }
  return true;
}

async function restoreSession() {
  if (!loadSavedSession()) return;
  try {
    state.user = await apiRequest("/api/auth/me");
    localStorage.setItem(STORAGE_KEYS.user, JSON.stringify(state.user));
  } catch (error) {
    if (error.statusCode === 401) {
      clearSession();
      return;
    }
    showToast(error.message, "error", 6500);
  }
  showApplication();
  await navigateTo("dashboard");
}

async function handleLogin(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $("#login-submit");
  const email = $("#login-email").value.trim();
  const password = $("#login-password").value;
  setInlineError($("#login-error"));
  button.disabled = true;
  button.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin" aria-hidden="true"></i><span>Verificando acceso...</span>';

  try {
    const result = await apiRequest("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    if (!VALID_ROLES.includes(result.rol)) {
      throw new ApiError("El usuario tiene un rol no reconocido por esta interfaz.", 403);
    }
    state.token = result.access_token;
    state.role = result.rol;
    state.user = { email };
    localStorage.setItem(STORAGE_KEYS.token, state.token);
    localStorage.setItem(STORAGE_KEYS.role, state.role);
    localStorage.setItem(STORAGE_KEYS.user, JSON.stringify(state.user));

    try {
      state.user = await apiRequest("/api/auth/me");
      localStorage.setItem(STORAGE_KEYS.user, JSON.stringify(state.user));
    } catch (profileError) {
      if (profileError.statusCode === 401) throw profileError;
      showToast("Sesión iniciada. No se pudo cargar el perfil, se mostrará el correo.", "warning");
    }
    form.reset();
    showApplication();
    await navigateTo("dashboard");
  } catch (error) {
    if (error.statusCode === 401) {
      clearSession();
      setInlineError($("#login-error"), error.message || "Correo o contraseña incorrectos.");
    } else {
      setInlineError($("#login-error"), error.message);
    }
  } finally {
    button.disabled = false;
    button.innerHTML = '<span>Iniciar sesión</span><i class="fa-solid fa-arrow-right" aria-hidden="true"></i>';
  }
}

function fillDemoCredentials(role) {
  const credentials = ROLE_CREDENTIALS[role];
  if (!credentials) return;
  $("#login-email").value = credentials.email;
  $("#login-password").value = credentials.password;
  $("#login-password").type = "password";
  $("#toggle-password").setAttribute("aria-label", "Mostrar contraseña");
  $("#toggle-password i").className = "fa-regular fa-eye";
  setInlineError($("#login-error"));
  $("#login-password").focus();
}

async function loadDashboard() {
  const total = $("#kpi-total");
  const precision = $("#kpi-precision");
  const time = $("#kpi-time");
  const pending = $("#kpi-pending");
  total.textContent = "…";
  precision.textContent = "…";
  time.textContent = "…";
  pending.textContent = "…";
  try {
    const [metrics, certificates] = await Promise.all([
      apiRequest("/api/dashboard/metricas"),
      apiRequest("/api/certificados/"),
    ]);
    state.certificates = Array.isArray(certificates) ? certificates : [];
    const pendingCount = state.certificates.filter((certificate) => certificate.estado === "PENDIENTE_EXCEPCION").length;
    total.textContent = formatNumber(metrics.total_procesados, 0);
    precision.textContent = formatNumber(metrics.precision_promedio);
    time.textContent = formatNumber(metrics.tiempo_promedio_procesamiento_seg, 3);
    pending.textContent = formatNumber(pendingCount, 0);
    updatePendingCount(pendingCount);
    renderCertificatesTable(state.certificates.slice(0, 8));
  } catch (error) {
    total.textContent = "—";
    precision.textContent = "—";
    time.textContent = "—";
    pending.textContent = "—";
    $("#certificates-table-body").replaceChildren(makeTableMessage(error.message));
    $("#certificates-table-wrap").hidden = false;
    $("#dashboard-empty").hidden = true;
    showToast(error.message, "error", 6500);
  }
}

function makeTableMessage(message, colSpan = 6) {
  const row = document.createElement("tr");
  const cell = document.createElement("td");
  cell.colSpan = colSpan;
  cell.className = "table-empty";
  cell.textContent = message;
  row.append(cell);
  return row;
}

function renderCertificatesTable(certificates) {
  const body = $("#certificates-table-body");
  body.replaceChildren();
  $("#recent-total").textContent = `${formatNumber(state.certificates.length, 0)} registros`;
  if (!certificates.length) {
    $("#certificates-table-wrap").hidden = true;
    $("#dashboard-empty").hidden = false;
    return;
  }
  $("#certificates-table-wrap").hidden = false;
  $("#dashboard-empty").hidden = true;
  certificates.forEach((certificate) => {
    const data = getExtractedData(certificate);
    const payload = getCertificatePayload(certificate);
    const row = document.createElement("tr");

    const emitterCell = document.createElement("td");
    const emitter = document.createElement("div");
    emitter.className = "table-emitter";
    const emitterName = document.createElement("strong");
    emitterName.textContent = safeText(certificate.emisor || data.emisor, "Emisor no identificado");
    const identifier = document.createElement("small");
    identifier.textContent = safeText(data.identificador_tributario, "Sin identificador tributario");
    emitter.append(emitterName, identifier);
    emitterCell.append(emitter);

    const countryCell = document.createElement("td");
    countryCell.textContent = safeText(certificate.pais || data.pais);
    const dateCell = document.createElement("td");
    dateCell.textContent = formatDate(certificate.fecha_subida);
    const statusCell = document.createElement("td");
    statusCell.append(createStatusBadge(certificate.estado));
    const scoreCell = document.createElement("td");
    const score = document.createElement("span");
    score.className = "score-value";
    score.textContent = `${formatNumber(payload.score_confianza, 0)}%`;
    scoreCell.append(score);
    const actionCell = document.createElement("td");
    const jsonButton = document.createElement("button");
    jsonButton.type = "button";
    jsonButton.className = "json-button";
    jsonButton.textContent = "Auditoría";
    jsonButton.addEventListener("click", () => openJsonDialog(certificate));
    actionCell.append(jsonButton);

    row.append(emitterCell, countryCell, dateCell, statusCell, scoreCell, actionCell);
    body.append(row);
  });
}

function openJsonDialog(certificate) {
  const data = getExtractedData(certificate);
  const payload = getCertificatePayload(certificate);
  const json = {
    id_certificado: certificate.id_certificado,
    estado: certificate.estado,
    score_confianza: payload.score_confianza ?? null,
    datos_extraidos_ia: data,
    validado_por: payload.validado_por ?? null,
  };
  $("#json-dialog-subtitle").textContent = safeText(certificate.emisor || data.emisor, certificate.id_certificado);
  $("#json-content").textContent = JSON.stringify(json, null, 2);
  $(".technical-payload", $("#json-dialog")).open = false;
  setScoreBadge($("#json-score"), payload.score_confianza);
  $("#json-dialog").showModal();
}

async function copyJson() {
  try {
    await navigator.clipboard.writeText($("#json-content").textContent);
    showToast("JSON copiado al portapapeles.");
  } catch {
    showToast("No se pudo acceder al portapapeles.", "warning");
  }
}

function qualificationFactorValues() {
  return FACTOR_INDICES.map((index) => Number(
    $("#qualification-factor-grid").querySelector(`[name="factor_${index}"]`).value,
  ));
}

function qualificationAmountValues() {
  return FACTOR_INDICES.map((index) => Number(
    $("#qualification-amount-grid").querySelector(`[name="monto_${index}"]`).value,
  ));
}

function qualificationSum(values) {
  return values.reduce((sum, value) => sum + value, 0);
}

function renderQualificationFactorInputs() {
  const factorGrid = $("#qualification-factor-grid");
  const amountGrid = $("#qualification-amount-grid");
  FACTOR_INDICES.forEach((index) => {
    const factorLabel = makeElement("label", "form-field factor-field");
    factorLabel.append(makeElement("span", "", `Factor ${index}`));
    const factorInput = document.createElement("input");
    factorInput.type = "number";
    factorInput.name = `factor_${index}`;
    factorInput.min = "0";
    factorInput.step = "any";
    factorInput.value = "0";
    factorInput.setAttribute("value", "0");
    factorLabel.append(factorInput);
    factorGrid.append(factorLabel);

    const amountLabel = makeElement("label", "form-field factor-field");
    amountLabel.append(makeElement("span", "", `Monto ${index}`));
    const amountInput = document.createElement("input");
    amountInput.type = "number";
    amountInput.name = `monto_${index}`;
    amountInput.min = "0";
    amountInput.step = "any";
    amountInput.value = "0";
    amountInput.setAttribute("value", "0");
    amountLabel.append(amountInput);
    amountGrid.append(amountLabel);
  });
}

function setQualificationMode(mode, { preserveValues = true } = {}) {
  const previousMode = state.qualificationMode;
  const total = Number($("#qualification-total").value);
  if (preserveValues && Number.isFinite(total) && total > 0) {
    if (mode === "monto" && previousMode !== "monto") {
      const factors = qualificationFactorValues();
      FACTOR_INDICES.forEach((index, offset) => {
        $("#qualification-amount-grid").querySelector(`[name="monto_${index}"]`).value =
          String(Math.round(factors[offset] * total * 1e8) / 1e8);
      });
    } else if (mode !== "monto" && previousMode === "monto") {
      const amounts = qualificationAmountValues();
      FACTOR_INDICES.forEach((index, offset) => {
        $("#qualification-factor-grid").querySelector(`[name="factor_${index}"]`).value =
          String(Math.round((amounts[offset] / total) * 1e8) / 1e8);
      });
    }
  }

  state.qualificationMode = mode;
  $$("[data-qualification-mode]").forEach((tab) => {
    const active = tab.dataset.qualificationMode === mode;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });
  const bulk = mode === "bulk";
  $("#qualification-fields").hidden = bulk;
  $("#qualification-bulk-panel").hidden = !bulk;
  $("#qualification-factor-panel").hidden = mode === "monto";
  $("#qualification-amount-panel").hidden = mode !== "monto";
  $("#qualification-factor-preview").hidden = mode !== "monto";
  $("#qualification-save span").textContent = bulk
    ? "Procesar carga masiva"
    : state.editingQualification
      ? "Guardar cambios"
      : "Guardar calificación";
  updateQualificationValidity();
}

function updateQualificationValidity() {
  const saveButton = $("#qualification-save");
  if (state.qualificationMode === "bulk") {
    const valid = Boolean($("#qualification-bulk-file").files?.[0]);
    saveButton.disabled = state.qualificationSaving || !valid;
    return { valid, factors: [] };
  }

  const emitter = $("#qualification-emitter").value.trim();
  const folio = $("#qualification-folio").value.trim();
  const total = Number($("#qualification-total").value);
  const amountMode = state.qualificationMode === "monto";
  const inputs = amountMode
    ? $$("#qualification-amount-grid input")
    : $$("#qualification-factor-grid input");
  const numbers = inputs.map((input) => input.value.trim() === "" ? Number.NaN : Number(input.value));
  const numbersValid = numbers.every((value) => Number.isFinite(value) && value >= 0);
  const totalValid = Number.isFinite(total) && total > 0;
  const factors = amountMode && totalValid
    ? numbers.map((amount) => Math.round((amount / total) * 1e8) / 1e8)
    : numbers;
  const sum = numbersValid && totalValid ? qualificationSum(factors) : Number.NaN;
  const sumValid = Number.isFinite(sum) && sum <= 1;
  const valid = Boolean(emitter && folio && totalValid && numbersValid && sumValid);
  const badge = $("#qualification-sum-badge");
  badge.classList.toggle("is-valid", valid);
  badge.classList.toggle("is-invalid", !valid);
  if (Number.isFinite(sum) && sum > 1) {
    badge.textContent = "Error: La suma de factores 8 al 19 supera 1.0";
  } else if (valid) {
    badge.textContent = `Suma Factores: ${sum.toFixed(8)} / 1.0000 - Válido`;
  } else {
    badge.textContent = "Completa los datos y verifica montos y factores.";
  }

  const factorPreview = $("#qualification-factor-preview");
  factorPreview.replaceChildren();
  if (amountMode && numbersValid && totalValid) {
    FACTOR_INDICES.forEach((index, offset) => {
      const item = makeElement("span", "calculated-factor");
      item.append(
        makeElement("small", "", `Factor ${index}`),
        makeElement("strong", "", factors[offset].toFixed(8)),
      );
      factorPreview.append(item);
    });
  }
  saveButton.disabled = state.qualificationSaving || !valid;
  return { valid, factors };
}

async function loadQualifications() {
  const body = $("#qualifications-table-body");
  body.replaceChildren(makeTableMessage("Cargando calificaciones tributarias...", 18));
  $("#qualifications-empty").hidden = true;
  $(".qualification-table-wrap").hidden = false;
  try {
    const records = await apiRequest("/api/calificaciones-tributarias");
    state.qualifications = Array.isArray(records) ? records : [];
    renderQualificationsTable();
  } catch (error) {
    body.replaceChildren(makeTableMessage(error.message, 18));
    showToast(error.message, "error", 6500);
  }
}

function renderQualificationsTable() {
  const body = $("#qualifications-table-body");
  body.replaceChildren();
  if (!state.qualifications.length) {
    $(".qualification-table-wrap").hidden = true;
    $("#qualifications-empty").hidden = false;
    return;
  }
  $(".qualification-table-wrap").hidden = false;
  $("#qualifications-empty").hidden = true;
  state.qualifications.forEach((record) => {
    const row = document.createElement("tr");
    const folio = makeElement("td", "qualification-folio", safeText(record.folio));
    const emitter = makeElement("td", "qualification-emitter", safeText(record.emisor));
    const statusCell = document.createElement("td");
    const status = makeElement(
      "span",
      `status-badge ${record.es_no_inscrita ? "status-pending" : "status-approved"}`,
      record.es_no_inscrita ? "No inscrita" : "Inscrita",
    );
    statusCell.append(status);
    const total = makeElement("td", "numeric-cell", formatNumber(record.monto_total, 2));
    const factorValues = FACTOR_INDICES.map((index) => {
      const value = Number(record[`factor_${index}`] || 0);
      return Number.isFinite(value) ? value : 0;
    });
    factorValues.forEach((value) => row.append(makeElement("td", "numeric-cell", value.toFixed(8))));
    const sumCell = makeElement("td", "numeric-cell factor-total-cell", qualificationSum(factorValues).toFixed(8));
    const actions = document.createElement("td");
    const edit = makeElement("button", "button button-secondary qualification-edit-button", "Editar");
    edit.type = "button";
    edit.addEventListener("click", () => editQualification(record));
    actions.append(edit);
    row.prepend(folio, emitter, statusCell, total);
    row.append(sumCell, actions);
    body.append(row);
  });
}

function editQualification(record) {
  state.editingQualification = record;
  $("#qualification-form-title").textContent = `Editar calificación · ${safeText(record.folio)}`;
  $("#cancel-qualification-edit").hidden = false;
  $("#qualification-folio").value = record.folio || "";
  $("#qualification-emitter").value = record.emisor || "";
  $("#qualification-total").value = record.monto_total ?? "";
  renderQualificationInputsFromRecord(record);
  const mode = record.es_no_inscrita
    ? "no-inscrita"
    : record.tipo_ingreso === "monto"
      ? "monto"
      : "factor";
  setQualificationMode(mode, { preserveValues: false });
  $("#qualification-editor").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderQualificationInputsFromRecord(record) {
  FACTOR_INDICES.forEach((index) => {
    const factor = Number(record[`factor_${index}`] || 0);
    const amount = Number(
      record[`monto_${index}`] ?? factor * Number(record.monto_total || 0),
    );
    $("#qualification-factor-grid").querySelector(`[name="factor_${index}"]`).value = String(factor);
    $("#qualification-amount-grid").querySelector(`[name="monto_${index}"]`).value = String(amount);
  });
}

function resetQualificationForm() {
  $("#qualification-form").reset();
  $("#qualification-bulk-file").value = "";
  $("#qualification-bulk-result").hidden = true;
  $("#qualification-bulk-result").replaceChildren();
  $("#qualification-form-title").textContent = "Nueva calificación";
  $("#cancel-qualification-edit").hidden = true;
  state.editingQualification = null;
  setInlineError($("#qualification-error"));
  setQualificationMode("factor", { preserveValues: false });
  $("#qualification-editor").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function handleQualificationSubmit(event) {
  event.preventDefault();
  setInlineError($("#qualification-error"));
  if (state.qualificationMode === "bulk") {
    await handleQualificationBulkUpload();
    return;
  }
  const { valid } = updateQualificationValidity();
  if (!valid) return;

  const amountMode = state.qualificationMode === "monto";
  const byMode = amountMode ? "monto" : "factor";
  const qualification = {
    emisor: $("#qualification-emitter").value.trim(),
    folio: $("#qualification-folio").value.trim(),
    es_no_inscrita: state.qualificationMode === "no-inscrita",
    monto_total: Number($("#qualification-total").value),
  };
  FACTOR_INDICES.forEach((index) => {
    const inputName = amountMode ? `monto_${index}` : `factor_${index}`;
    const grid = amountMode ? "#qualification-amount-grid" : "#qualification-factor-grid";
    qualification[inputName] = Number($(grid).querySelector(`[name="${inputName}"]`).value);
  });

  const editing = state.editingQualification;
  const path = editing
    ? `/api/calificaciones-tributarias/${encodeURIComponent(editing.id_calificacion)}/${amountMode ? "montos" : "factores"}`
    : `/api/calificaciones-tributarias/${amountMode ? "montos" : "factores"}`;
  const button = $("#qualification-save");
  state.qualificationSaving = true;
  button.disabled = true;
  button.querySelector("span").textContent = editing ? "Guardando cambios..." : "Guardando...";
  try {
    await apiRequest(path, {
      method: editing ? "PUT" : "POST",
      body: JSON.stringify(qualification),
    });
    showToast(editing ? "Calificación actualizada." : "Calificación creada.");
    resetQualificationForm();
    await loadQualifications();
  } catch (error) {
    setInlineError($("#qualification-error"), error.message);
  } finally {
    state.qualificationSaving = false;
    updateQualificationValidity();
  }
}

async function handleQualificationBulkUpload() {
  const file = $("#qualification-bulk-file").files?.[0];
  if (!file) {
    setInlineError($("#qualification-error"), "Selecciona un archivo CSV o JSON.");
    return;
  }
  const mode = $("#qualification-bulk-mode").value;
  const button = $("#qualification-save");
  state.qualificationSaving = true;
  button.disabled = true;
  button.querySelector("span").textContent = "Procesando filas...";
  setInlineError($("#qualification-error"));

  try {
    let response;
    if (file.name.toLowerCase().endsWith(".json")) {
      let payload;
      try {
        payload = JSON.parse(await file.text());
      } catch {
        throw new ApiError("El archivo JSON no contiene datos válidos.", 400);
      }
      if (mode && Array.isArray(payload)) payload = { modo: mode, registros: payload };
      else if (mode && payload && typeof payload === "object" && Array.isArray(payload.registros)) {
        payload = { ...payload, modo: mode };
      }
      response = await apiRequest("/api/calificaciones-tributarias/carga-masiva", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    } else if (file.name.toLowerCase().endsWith(".csv")) {
      const formData = new FormData();
      formData.append("file", file, file.name);
      const query = mode ? `?modo=${encodeURIComponent(mode)}` : "";
      response = await apiRequest(`/api/calificaciones-tributarias/carga-masiva${query}`, {
        method: "POST",
        body: formData,
      });
    } else {
      throw new ApiError("Selecciona un archivo con extensión .csv o .json.", 415);
    }

    const summary = $("#qualification-bulk-result");
    summary.replaceChildren(
      makeElement(
        "strong",
        "",
        `Creados: ${response.creados} · Actualizados: ${response.actualizados} · Rechazados: ${response.rechazados}`,
      ),
    );
    if (Array.isArray(response.errores) && response.errores.length) {
      const list = document.createElement("ul");
      response.errores.forEach((error) => {
        list.append(makeElement("li", "", `Fila ${error.fila}: ${error.error}`));
      });
      summary.append(list);
    }
    summary.hidden = false;
    showToast("Carga masiva procesada.");
    await loadQualifications();
  } catch (error) {
    setInlineError($("#qualification-error"), error.message);
  } finally {
    state.qualificationSaving = false;
    button.querySelector("span").textContent = "Procesar carga masiva";
    updateQualificationValidity();
  }
}

function updatePendingCount(count) {
  const badge = $("#sidebar-pending-count");
  badge.textContent = formatNumber(count, 0);
  badge.hidden = count < 1;
  $("#exceptions-count-chip span").textContent = `${formatNumber(count, 0)} pendiente${count === 1 ? "" : "s"}`;
}

function selectFile(file) {
  setInlineError($("#upload-error"));
  state.selectedFile = null;
  releaseUploadPreview();
  $("#selected-file").hidden = true;
  $("#upload-submit").disabled = true;
  if (!file) return;

  const extension = file.name.toLowerCase().slice(file.name.lastIndexOf("."));
  const supportedTypes = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
  };
  if (!supportedTypes[extension]) {
    setInlineError($("#upload-error"), "Selecciona un PDF, PNG, JPG, JPEG o WEBP.");
    $("#pdf-input").value = "";
    return;
  }
  if (file.type !== supportedTypes[extension]) {
    setInlineError($("#upload-error"), "El tipo MIME no coincide con la extensión del archivo.");
    $("#pdf-input").value = "";
    return;
  }
  if (file.size > 25 * 1024 * 1024) {
    setInlineError($("#upload-error"), "El archivo supera el límite permitido de 25 MB.");
    $("#pdf-input").value = "";
    return;
  }
  if (file.size === 0) {
    setInlineError($("#upload-error"), "El archivo está vacío.");
    $("#pdf-input").value = "";
    return;
  }

  state.selectedFile = file;
  const selectedFile = $("#selected-file");
  selectedFile.textContent = `${file.name} · ${formatNumber(file.size / 1024 / 1024, 2)} MB`;
  selectedFile.hidden = false;
  state.uploadPreviewUrl = URL.createObjectURL(file);
  $("#upload-preview-name").textContent = file.name;
  $("#upload-preview").hidden = false;
  if (extension === ".pdf") {
    $("#upload-pdf-preview").src = state.uploadPreviewUrl;
    $("#upload-pdf-preview").hidden = false;
    $("#upload-image-preview").hidden = true;
    $("#upload-image-preview").removeAttribute("src");
  } else {
    $("#upload-image-preview").src = state.uploadPreviewUrl;
    $("#upload-image-preview").hidden = false;
    $("#upload-pdf-preview").hidden = true;
    $("#upload-pdf-preview").removeAttribute("src");
  }
  $("#upload-submit").disabled = false;
}

function releaseUploadPreview() {
  if (state.uploadPreviewUrl) {
    URL.revokeObjectURL(state.uploadPreviewUrl);
    state.uploadPreviewUrl = null;
  }
  const pdfPreview = $("#upload-pdf-preview");
  if (pdfPreview) {
    pdfPreview.removeAttribute("src");
    pdfPreview.hidden = true;
  }
  const imagePreview = $("#upload-image-preview");
  if (imagePreview) {
    imagePreview.removeAttribute("src");
    imagePreview.hidden = true;
  }
  const preview = $("#upload-preview");
  if (preview) preview.hidden = true;
}

async function verifyPdfSignature(file) {
  const header = new Uint8Array(await file.slice(0, 1024).arrayBuffer());
  const signature = new TextDecoder().decode(header);
  return signature.includes("%PDF-");
}

async function handleUpload(event) {
  event.preventDefault();
  setInlineError($("#upload-error"));
  if (!state.selectedFile) {
    setInlineError($("#upload-error"), "Selecciona un PDF o imagen para continuar.");
    return;
  }

  const submitButton = $("#upload-submit");
  submitButton.disabled = true;
  $("#processing-state").hidden = false;
  $("#upload-result").hidden = true;
  try {
    if (
      state.selectedFile.name.toLowerCase().endsWith(".pdf")
      && !(await verifyPdfSignature(state.selectedFile))
    ) {
      throw new ApiError("El contenido del archivo no parece ser un PDF válido.", 400);
    }
    const formData = new FormData();
    formData.append("file", state.selectedFile, state.selectedFile.name);
    const result = await apiRequest("/api/certificados/upload", {
      method: "POST",
      body: formData,
    });
    renderUploadResult(result);
    showToast("Certificado procesado correctamente.");
    state.selectedFile = null;
    $("#pdf-input").value = "";
    $("#selected-file").hidden = true;
    await refreshDashboardInBackground();
  } catch (error) {
    setInlineError($("#upload-error"), error.message);
  } finally {
    $("#processing-state").hidden = true;
    submitButton.disabled = !state.selectedFile;
  }
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderUploadResult(result) {
  const section = $("#upload-result");
  section.replaceChildren();
  section.hidden = false;
  const data = result.datos_extraidos || {};
  const approved = result.estado === "APROBADO_AUTOMATICO";

  const heading = makeElement("div", "result-heading");
  const headingCopy = document.createElement("div");
  headingCopy.append(makeElement("span", "eyebrow", "RESULTADO DEL PROCESAMIENTO"));
  headingCopy.append(makeElement("h2", "", approved ? "Certificado aprobado automáticamente" : "Certificado derivado a revisión"));
  headingCopy.append(makeElement("p", "", `ID: ${safeText(result.id_certificado)}`));
  heading.append(headingCopy, createStatusBadge(result.estado));
  section.append(heading);

  const metrics = makeElement("div", "result-summary");
  [
    ["Tiempo de procesamiento", `${formatNumber(result.tiempo_procesamiento_seg, 6)} s`],
    ["Score de confianza", `${formatNumber(result.score_confianza, 0)}%`],
  ].forEach(([label, value]) => {
    const metric = makeElement("div", "result-metric");
    metric.append(makeElement("span", "", label), makeElement("strong", "", value));
    metrics.append(metric);
  });
  section.append(metrics);

  const decision = makeElement("div", `result-decision ${approved ? "is-approved" : "is-pending"}`);
  const decisionIcon = document.createElement("i");
  decisionIcon.className = `fa-solid ${approved ? "fa-circle-check" : "fa-circle-exclamation"}`;
  decisionIcon.setAttribute("aria-hidden", "true");
  const decisionCopy = document.createElement("div");
  decisionCopy.append(makeElement("strong", "", approved
    ? "Aprobado y guardado automáticamente"
    : "Derivado al Panel de Excepciones para revisión manual"));
  decisionCopy.append(makeElement("span", "", approved
    ? "La confianza alcanzó el umbral requerido de 90%."
    : "El score está bajo 90%; los datos requieren validación de un Analista o Administrador."));
  decision.append(decisionIcon, decisionCopy);
  section.append(decision);

  if (!approved && userCanAccess("exceptions")) {
    const reviewButton = makeElement("button", "button button-secondary", "Ir al panel de revisión");
    reviewButton.type = "button";
    reviewButton.prepend(Object.assign(document.createElement("i"), { className: "fa-solid fa-arrow-right" }));
    reviewButton.addEventListener("click", () => navigateTo("exceptions", result.id_certificado));
    section.append(reviewButton);
  } else if (!approved) {
    section.append(makeElement("p", "form-intro", "El documento ya está en la bandeja de revisión, disponible para Analistas y Administradores."));
  }

  section.append(makeElement("h3", "result-json-title", "Datos tributarios extraídos"));
  const extractedSummary = makeElement("div", "extracted-summary-grid");
  [
    ["Folio", data.folio],
    ["Emisor", data.emisor],
    ["Estado", data.es_no_inscrita ? "No inscrita" : "Inscrita"],
    ["Monto total", formatNumber(data.monto_total, 2)],
  ].forEach(([label, value]) => {
    const item = makeElement("div", "extracted-summary-item");
    item.append(makeElement("span", "", label), makeElement("strong", "", safeText(value)));
    extractedSummary.append(item);
  });
  section.append(extractedSummary);
  const factors = makeElement("div", "result-factor-grid");
  FACTOR_INDICES.forEach((index) => {
    const item = makeElement("div", "result-factor-item");
    const value = Number(data[`factor_${index}`] || 0);
    item.append(
      makeElement("span", "", `Factor ${index}`),
      makeElement("strong", "", Number.isFinite(value) ? value.toFixed(8) : "—"),
    );
    factors.append(item);
  });
  section.append(factors);

  const technicalDetails = document.createElement("details");
  technicalDetails.className = "technical-payload result-technical-payload";
  technicalDetails.append(makeElement("summary", "", "Ver payload técnico (Auditoría)"));
  technicalDetails.append(makeElement("pre", "json-content", JSON.stringify(data, null, 2)));
  section.append(technicalDetails);
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function refreshDashboardInBackground() {
  try {
    const [metrics, certificates] = await Promise.all([
      apiRequest("/api/dashboard/metricas"),
      apiRequest("/api/certificados/"),
    ]);
    state.certificates = Array.isArray(certificates) ? certificates : [];
    const pendingCount = state.certificates.filter((certificate) => certificate.estado === "PENDIENTE_EXCEPCION").length;
    $("#kpi-total").textContent = formatNumber(metrics.total_procesados, 0);
    $("#kpi-precision").textContent = formatNumber(metrics.precision_promedio);
    $("#kpi-time").textContent = formatNumber(metrics.tiempo_promedio_procesamiento_seg, 3);
    $("#kpi-pending").textContent = formatNumber(pendingCount, 0);
    updatePendingCount(pendingCount);
    if (state.currentView === "dashboard") renderCertificatesTable(state.certificates.slice(0, 8));
  } catch (error) {
    showToast(error.message, "warning");
  }
}

async function loadExceptions(selectedCertificateId = state.selectedException?.id_certificado ?? null) {
  const list = $("#exception-list");
  list.replaceChildren(makeElement("div", "queue-loading", "Cargando excepciones..."));
  $("#exceptions-empty").hidden = true;
  $("#exception-list").hidden = false;
  try {
    const exceptions = await apiRequest("/api/certificados/?estado=PENDIENTE_EXCEPCION");
    state.exceptions = Array.isArray(exceptions) ? exceptions : [];
    updatePendingCount(state.exceptions.length);
    list.replaceChildren();
    if (!state.exceptions.length) {
      $("#exception-list").hidden = true;
      $("#exceptions-empty").hidden = false;
      state.selectedException = null;
      showExceptionPlaceholder();
      return;
    }
    state.exceptions.forEach((certificate) => {
      const data = getExtractedData(certificate);
      const item = makeElement("button", "exception-item");
      item.type = "button";
      item.dataset.certificateId = certificate.id_certificado;
      item.classList.toggle("selected", certificate.id_certificado === selectedCertificateId);
      const top = makeElement("div", "exception-item-top");
      top.append(
        makeElement("strong", "", safeText(certificate.emisor || data.emisor, "Emisor no identificado")),
        makeElement("span", "exception-item-score", `${formatNumber(getCertificatePayload(certificate).score_confianza, 0)}%`),
      );
      const meta = makeElement("div", "exception-item-meta");
      meta.append(
        makeElement("span", "", safeText(data.identificador_tributario, "Sin identificador")),
        makeElement("span", "", formatDate(certificate.fecha_subida)),
      );
      item.append(top, meta);
      item.addEventListener("click", () => displayException(certificate));
      list.append(item);
    });
    const selected = state.exceptions.find((certificate) => certificate.id_certificado === selectedCertificateId);
    if (selected) {
      await displayException(selected);
    } else if (!state.selectedException || !state.exceptions.some((certificate) => certificate.id_certificado === state.selectedException.id_certificado)) {
      state.selectedException = null;
      showExceptionPlaceholder();
    }
  } catch (error) {
    list.replaceChildren(makeElement("div", "queue-loading", error.message));
    showToast(error.message, "error", 6500);
  }
}

function showExceptionPlaceholder() {
  releasePdfUrl();
  $("#exception-editor").hidden = true;
  $("#exception-placeholder").hidden = false;
}

function releasePdfUrl() {
  if (state.pdfObjectUrl) {
    URL.revokeObjectURL(state.pdfObjectUrl);
    state.pdfObjectUrl = null;
  }
  const viewer = $("#pdf-viewer");
  if (viewer) {
    viewer.removeAttribute("src");
    viewer.hidden = true;
  }
  const openLink = $("#open-pdf-link");
  if (openLink) openLink.href = "#";
}

async function displayException(certificate) {
  state.selectedException = certificate;
  $$(".exception-item").forEach((item) => {
    item.classList.toggle("selected", item.dataset.certificateId === certificate.id_certificado);
  });
  $("#exception-placeholder").hidden = true;
  $("#exception-editor").hidden = false;
  $("#pdf-loading").hidden = false;
  $("#pdf-error").hidden = true;
  $("#pdf-viewer").hidden = true;

  const payload = getCertificatePayload(certificate);
  const data = getExtractedData(certificate);
  const score = Number(payload.score_confianza);
  $("#editor-title").textContent = safeText(certificate.emisor || data.emisor, "Emisor no identificado");
  $("#editor-subtitle").textContent = `${safeText(certificate.pais || data.pais)} · ${safeText(data.identificador_tributario, "Sin identificador")} · ${formatDate(certificate.fecha_subida)}`;
  setScoreBadge($("#editor-score"), score);
  $("#field-review-message").textContent = Number.isFinite(score) && score < 90
    ? "El score global es menor a 90%; revisa todos los campos resaltados antes de aprobar."
    : "Los campos vacíos requieren revisión antes de aprobar.";

  const form = $("#approval-form");
  FIELD_NAMES.forEach((field) => {
    const input = form.elements.namedItem(field);
    input.value = data[field] === null || data[field] === undefined ? "" : data[field];
    input.closest(".review-field").classList.toggle("needs-review", !String(input.value).trim() || (Number.isFinite(score) && score < 90));
  });
  $("#validator-info").hidden = true;
  setInlineError($("#approval-error"));
  await loadExceptionPdf(certificate.id_certificado);
}

async function loadExceptionPdf(certificateId) {
  releasePdfUrl();
  $("#pdf-loading").hidden = false;
  $("#pdf-error").hidden = true;
  const selectedId = certificateId;
  try {
    const blob = await apiRequest(`/api/certificados/${encodeURIComponent(certificateId)}/archivo`, {
      responseType: "blob",
    });
    if (state.selectedException?.id_certificado !== selectedId) return;
    state.pdfObjectUrl = URL.createObjectURL(blob);
    $("#pdf-viewer").src = state.pdfObjectUrl;
    $("#pdf-viewer").hidden = false;
    $("#open-pdf-link").href = state.pdfObjectUrl;
    $("#pdf-loading").hidden = true;
  } catch (error) {
    if (state.selectedException?.id_certificado !== selectedId) return;
    $("#pdf-loading").hidden = true;
    $("#pdf-error span").textContent = error.message || "No se pudo cargar el documento.";
    $("#pdf-error").hidden = false;
  }
}

async function handleApproval(event) {
  event.preventDefault();
  const certificate = state.selectedException;
  if (!certificate) return;
  const form = event.currentTarget;
  const corrections = {};
  FIELD_NAMES.forEach((field) => {
    const value = String(form.elements.namedItem(field).value).trim();
    if (!value) return;
    corrections[field] = field === "periodo_tributario" || field === "monto_total"
      ? Number(value)
      : value;
  });
  if (!Object.keys(corrections).length) {
    setInlineError($("#approval-error"), "Ingresa o corrige al menos un campo antes de aprobar.");
    return;
  }
  if (Object.values(corrections).some((value) => typeof value === "number" && !Number.isFinite(value))) {
    setInlineError($("#approval-error"), "Revisa los valores numéricos ingresados.");
    return;
  }

  const button = $("#approve-button");
  setInlineError($("#approval-error"));
  button.disabled = true;
  button.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin" aria-hidden="true"></i><span>Guardando validación...</span>';
  try {
    await apiRequest(`/api/certificados/${encodeURIComponent(certificate.id_certificado)}/aprobar`, {
      method: "PUT",
      body: JSON.stringify(corrections),
    });
    showToast("Datos corregidos y certificado aprobado manualmente.");
    state.selectedException = null;
    await loadExceptions();
    await refreshDashboardInBackground();
  } catch (error) {
    setInlineError($("#approval-error"), error.message);
  } finally {
    button.disabled = false;
    button.innerHTML = '<i class="fa-solid fa-check" aria-hidden="true"></i><span>Corregir y aprobar datos</span>';
  }
}

function bindEvents() {
  renderQualificationFactorInputs();
  $("#qualification-form").noValidate = true;
  $("#login-form").addEventListener("submit", handleLogin);
  $$("[data-demo-role]").forEach((button) => {
    button.addEventListener("click", () => fillDemoCredentials(button.dataset.demoRole));
  });
  $("#toggle-password").addEventListener("click", () => {
    const input = $("#login-password");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    $("#toggle-password").setAttribute("aria-label", show ? "Ocultar contraseña" : "Mostrar contraseña");
    $("#toggle-password i").className = `fa-regular ${show ? "fa-eye-slash" : "fa-eye"}`;
  });
  $("#logout-button").addEventListener("click", clearSession);
  $$(".nav-link").forEach((button) => {
    button.addEventListener("click", () => navigateTo(button.dataset.view));
  });
  $$("[data-go-view]").forEach((button) => {
    button.addEventListener("click", () => navigateTo(button.dataset.goView));
  });
  $("#refresh-dashboard").addEventListener("click", loadDashboard);
  $("#refresh-exceptions").addEventListener("click", () => loadExceptions());
  $("#refresh-qualifications").addEventListener("click", loadQualifications);
  $("#new-qualification").addEventListener("click", resetQualificationForm);
  $("#cancel-qualification-edit").addEventListener("click", resetQualificationForm);
  $$(".qualification-tab").forEach((tab) => {
    tab.addEventListener("click", () => setQualificationMode(tab.dataset.qualificationMode));
  });
  $("#qualification-form").addEventListener("submit", handleQualificationSubmit);
  $("#qualification-bulk-file").addEventListener("change", () => {
    $("#qualification-bulk-result").hidden = true;
    setInlineError($("#qualification-error"));
    updateQualificationValidity();
  });
  [
    "#qualification-folio",
    "#qualification-emitter",
    "#qualification-total",
    "#qualification-factor-grid",
    "#qualification-amount-grid",
  ].forEach((selector) => {
    $(selector).addEventListener("input", updateQualificationValidity);
  });
  $("#close-json-dialog").addEventListener("click", () => $("#json-dialog").close());
  $("#json-dialog").addEventListener("click", (event) => {
    if (event.target === $("#json-dialog")) $("#json-dialog").close();
  });
  $("#copy-json").addEventListener("click", copyJson);

  const fileInput = $("#pdf-input");
  const dropZone = $("#drop-zone");
  fileInput.addEventListener("change", () => selectFile(fileInput.files?.[0]));
  $("#upload-image-preview").addEventListener("error", () => {
    if (!state.selectedFile || state.selectedFile.name.toLowerCase().endsWith(".pdf")) return;
    state.selectedFile = null;
    releaseUploadPreview();
    $("#selected-file").hidden = true;
    $("#upload-submit").disabled = true;
    fileInput.value = "";
    setInlineError($("#upload-error"), "No se pudo abrir la imagen seleccionada.");
  });
  $("#browse-file").addEventListener("click", (event) => {
    event.stopPropagation();
    fileInput.click();
  });
  dropZone.addEventListener("click", () => fileInput.click());
  dropZone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      fileInput.click();
    }
  });
  ["dragenter", "dragover"].forEach((name) => {
    dropZone.addEventListener(name, (event) => {
      event.preventDefault();
      dropZone.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    dropZone.addEventListener(name, (event) => {
      event.preventDefault();
      dropZone.classList.remove("drag-over");
    });
  });
  dropZone.addEventListener("drop", (event) => selectFile(event.dataTransfer?.files?.[0]));
  $("#upload-form").addEventListener("submit", handleUpload);
  $("#approval-form").addEventListener("submit", handleApproval);
  $$(".review-field input").forEach((input) => {
    input.addEventListener("input", () => {
      if (String(input.value).trim()) input.closest(".review-field").classList.remove("needs-review");
      else input.closest(".review-field").classList.add("needs-review");
    });
  });
  setQualificationMode("factor", { preserveValues: false });
}

document.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  await restoreSession();
});
