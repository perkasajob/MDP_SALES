// Read-only global history. Keep a server snapshot while paging; refresh resets it.
const historyElement = (id) => document.getElementById(id);
let globalHistoryPage = 1;
let globalHistorySnapshot = null;
let globalHistoryQuery = 0;
let globalHistoryFilters = {};

async function historyApi(action, data) {
  const response = await fetch("/api/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json",
      "X-Local-Token": document.querySelector('meta[name="local-token"]').content },
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "Riwayat tidak dapat dibaca.");
  return result;
}

function readHistoryFilters() {
  return {
    source: historyElement("globalHistorySource").value,
    search: historyElement("globalHistorySearch").value,
    date_from: historyElement("globalHistoryFrom").value,
    date_to: historyElement("globalHistoryTo").value,
    errors_only: historyElement("globalHistoryErrors").checked,
  };
}

function historyText(tag, text, className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function showHistoryDetails(row, container) {
  container.textContent = "Membaca rincian…";
  try {
    const result = await historyApi("global_history_detail", { source: row.source, event_id: row.event_id });
    container.replaceChildren();
    const labels = { before_json: "Sebelum", after_json: "Sesudah", summary_json: "Rincian impor",
      decision_json: "Keputusan Panel", identity_json: "Identitas transaksi" };
    const metadata = {};
    for (const [field, value] of Object.entries(result.record)) {
      if (field in labels) {
        let content = value;
        try { content = value ? JSON.parse(value) : null; } catch { /* Preserve legacy text. */ }
        container.append(historyText("h3", labels[field]), historyText("pre", JSON.stringify(content, null, 2)));
      } else metadata[field] = value;
    }
    container.append(historyText("h3", "Rincian catatan"), historyText("pre", JSON.stringify(metadata, null, 2)));
    if (result.latest_only) container.prepend(historyText("p", "Ini kondisi terakhir yang tersimpan, bukan riwayat seluruh versi."));
  } catch (error) {
    container.textContent = error.message;
    // Closing and reopening the details retries a temporary connection failure.
    container.dataset.loaded = "";
  }
}

function renderHistoryRows(rows) {
  const container = historyElement("globalHistoryRows");
  container.replaceChildren();
  const events = { START: "Mulai langkah", DONE: "Langkah selesai", FAILED: "Proses gagal",
    SOURCE_FAILED: "Pembacaan sumber gagal", MATCH: "Matching outlet", INPUT_RECONCILE: "Pemeriksaan data" };
  for (const row of rows) {
    const entry = document.createElement("article");
    entry.className = "history-entry" + (row.severity === "error" ? " history-error" : "");
    entry.append(historyText("p", String(row.occurred_at).replace("T", " ") + " WIB · " + row.source_label),
      historyText("h2", events[row.event] || row.event), historyText("p", row.reference || ""),
      historyText("p", row.summary || "", "history-summary"));
    if (row.source_user || row.source_pc) entry.append(historyText("p", [row.source_user, row.source_pc].filter(Boolean).join(" · ")));
    const details = document.createElement("details");
    const content = document.createElement("div");
    details.append(historyText("summary", "Lihat rincian"), content);
    details.ontoggle = () => {
      if (details.open && !content.dataset.loaded) {
        content.dataset.loaded = "true";
        showHistoryDetails(row, content);
      }
    };
    entry.append(details);
    container.append(entry);
  }
  if (!rows.length) container.textContent = "Tidak ada catatan yang sesuai dengan filter.";
}

async function loadGlobalHistory(page = 1, refresh = false) {
  const request = ++globalHistoryQuery;
  if (refresh) {
    globalHistoryFilters = readHistoryFilters();
    globalHistorySnapshot = null;
  }
  historyElement("globalHistoryPrevious").disabled = true;
  historyElement("globalHistoryNext").disabled = true;
  historyElement("globalHistoryStatus").textContent = "Membaca riwayat…";
  try {
    const result = await historyApi("global_history", {
      ...globalHistoryFilters, page, as_of: globalHistorySnapshot,
    });
    if (request !== globalHistoryQuery) return;
    globalHistoryPage = result.page;
    globalHistorySnapshot = result.as_of;
    const select = historyElement("globalHistorySource");
    if (select.options.length === 1) {
      for (const source of result.sources) {
        const option = document.createElement("option");
        option.value = source.key;
        option.textContent = source.label;
        select.append(option);
      }
    }
    renderHistoryRows(result.rows);
    historyElement("globalHistoryPage").textContent = result.page + " / " + result.pages;
    historyElement("globalHistoryStatus").textContent = result.total.toLocaleString("id-ID") +
      " catatan · 20 per halaman · Snapshot " + result.as_of.replace("T", " ") + " WIB";
    historyElement("globalHistoryPrevious").disabled = result.page <= 1;
    historyElement("globalHistoryNext").disabled = result.page >= result.pages;
  } catch (error) {
    if (request === globalHistoryQuery) historyElement("globalHistoryStatus").textContent = error.message;
  }
}

historyElement("globalHistoryFilters").onsubmit = (event) => { event.preventDefault(); loadGlobalHistory(1, true); };
historyElement("globalHistoryReset").onclick = () => { historyElement("globalHistoryFilters").reset(); loadGlobalHistory(1, true); };
historyElement("globalHistoryPrevious").onclick = () => loadGlobalHistory(globalHistoryPage - 1);
historyElement("globalHistoryNext").onclick = () => loadGlobalHistory(globalHistoryPage + 1);
loadGlobalHistory(1, true);
