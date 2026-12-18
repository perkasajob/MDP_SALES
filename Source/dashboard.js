// Session token comes from the local server, not the static JavaScript.
const token = document.querySelector('meta[name="local-token"]').content;
let model = {},
  initialized = false,
  queueRows = [],
  chosenSource = null,
  chosenCandidate = null,
  kind = "outlet",
  queueStatus = "";
const months = [
  "Januari",
  "Februari",
  "Maret",
  "April",
  "Mei",
  "Juni",
  "Juli",
  "Agustus",
  "September",
  "Oktober",
  "November",
  "Desember",
];
months.forEach((m, i) => {
  let o = document.createElement("option");
  o.value = i + 1;
  o.textContent = m;
  document.getElementById("month").append(o);
});
const $ = (id) => document.getElementById(id);
const idText = (v) => String(v ?? "").replace(/\.0+$/, "");

function showError(s) {
  $("error").textContent = s || "";
  $("error").style.display = s ? "block" : "none";
}
// Send authenticated UI actions to Python; business rules stay in the worker.
async function api(action, data = {}) {
  return requestDashboardAction(action, { year: Number($("year").value), month: Number($("month").value), ...data });
}
// Read cached progress without sharing database handles across browser requests.
let savingTP = false;
let lastBackgroundErrorId = null;
async function poll() {
  if (window.closing) return;
  try {
    const wasProcessing = model.busy || model.status === 'RUNNING';
    model = await (await fetch("/api/status", { headers: { "X-Local-Token": token } })).json();
    // An already-running request can return after the close button was clicked.
    if (window.closing) return;
    // Keep navigation, folder access, and progress visible while a report is prepared.
    for (const section of document.querySelectorAll("main section")) {
      if (!section.contains($("phase"))) section.inert = !!model.busy;
    }
    const state = model.status || "",
      pending = !["READY", "COMPLETE", "STARTING"].includes(state);
    if (!initialized && model.period) {
      $("month").value = model.period.month;
      $("year").value = model.period.year;
      $("folder").value = model.period.output_folder;
      initialized = true;
    }
    ["month", "year", "folder"].forEach((x) => ($(x).disabled = model.busy));
    $("run").disabled = !!model.busy || state === "STARTING";
    $("closeApplication").disabled = !!model.busy || state === "STARTING";
    const tpEditable = !model.busy && state !== "STARTING";
    $("loadTp").disabled = !tpEditable;
    $("regenerateReports").disabled = !tpEditable;
    $("saveTP").disabled = savingTP || !tpEditable || !selectedTPSource || !selectedTP;
    if (wasProcessing && !model.busy && panelSource) updatePanelBalance();
    if (typeof updateOutletTpControls === "function") updateOutletTpControls();

    // A failed run can restart in a different selected month. Make that
    // action explicit instead of promising to resume its old checkpoint.
    const changedFailedPeriod =
      state === "FAILED" &&
      model.period &&
      (Number($("year").value) !== Number(model.period.year) ||
        Number($("month").value) !== Number(model.period.month));
    $("run").textContent = model.busy
      ? "Proses sedang berjalan..."
      : state.startsWith("WAITING_")
        ? "Lanjutkan setelah matching"
        : state === "FAILED"
          ? changedFailedPeriod
            ? "Mulai ulang untuk periode dipilih"
            : "Lanjutkan dari langkah tersimpan"
          : "Jalankan seluruh proses";
    if (state === "WAITING_TENDER" && !model.busy)
      $("run").textContent = "Lanjutkan setelah keputusan TENDER";
    $("phase").textContent =
      state === "COMPLETE"
        ? "Laporan terakhir selesai"
        : state === "READY"
          ? "Siap diproses"
          : model.phase || state;
    $("detail").textContent = model.detail || "Pilih periode dan folder hasil.";
    $("bar").style.width =
      (state === "COMPLETE"
        ? 100
        : Math.min(
            100,
            (100 * (model.step || 0)) / (model.summary?.total_steps || 382),
          )) + "%";
    if (model.busy && state !== "RUNNING") {
      $("phase").textContent = model.activity || "Menyiapkan data";
      const elapsed = model.elapsed_seconds || 0;
      const minutes = Math.floor(elapsed / 60);
      const seconds = String(elapsed % 60).padStart(2, "0");
      $("detail").textContent = minutes + ":" + seconds +
        " berlalu. Formulir akan aktif kembali setelah proses selesai.";
      $("bar").style.width = "0%";
    }
    if (model.summary) {
      for (let n of ["apl", "sales", "report"])
        $(n).textContent = model.summary.counts[n] ?? " - ";
      $("version").textContent =
        "Quantum Laboriatories Internasional PT . " +
        "Python " +
        model.summary.python;
    }
    let boundaries = [71, 111, 210, 383, 399, 426];
    boundaries.forEach((x, i) =>
      $("stage" + (i + 1)).classList.toggle("done", (!model.busy || state === "RUNNING") && (model.step || 0) >= x),
    );
    if (model.error) showError(model.error);
    const failure = model.background_error;
    if (failure && failure.id !== lastBackgroundErrorId) {
      console.error("QuantumSalesV2 background process\n" + failure.traceback);
      lastBackgroundErrorId = failure.id;
    }
    if (model.busy) {
      queueStatus = "";
      tenderPanelState = "";
      $("matching").style.display = "none";
      $("tenderReview").style.display = "none";
      return;
    }
    if (initialized && state !== "STARTING" && (!pendingPeriod || wasProcessing)) {
      void refreshPendingChanges();
    }
    if (regenerating && state === "COMPLETE" && !model.error) {
      if (!wasProcessing) void refreshPendingChanges();
      regenerating = false;
      clearReportSelections();
      $("tpStatus").textContent = "Laporan selesai dibuat. Cari kembali untuk melihat sisa Outlet Blanks.";
      $("panelStatus").textContent = "Laporan selesai dibuat.";
    }
    if (model.error) regenerating = false;
    await updateTenderReview(state);
    if (state.startsWith("WAITING_") && state !== "WAITING_TENDER") {
      $("matching").style.display = "block";
      if (queueStatus !== state) {
        queueStatus = state;
        await refreshQueue();
      }
    } else {
      $("matching").style.display = "none";
      queueStatus = "";
    }
  } catch (e) {
    if (!window.closing) console.error("QuantumSalesV2 status", e);
    if (!window.closing)
      showError(
        "Aplikasi lokal tidak dapat dihubungi. Buka SalesQuantumPython kembali.",
      );
  }
}
async function runWorkflow() {
  try {
    showError("");
    await api("run", {
      month: Number($("month").value),
      year: Number($("year").value),
      output_folder: $("folder").value,
    });
    await poll();
  } catch (e) {
    showError(e.message);
  }
}

function renderItem(parent, title, subtitle, selected, click) {
  let div = document.createElement("div");
  div.className = "item" + (selected ? " selected" : "");
  let strong = document.createElement("strong");
  strong.textContent = title;
  let small = document.createElement("small");
  small.textContent = subtitle;
  div.append(strong, small);
  if (click) div.onclick = click;
  parent.append(div);
}
// Matching suggestions never select an outlet or product automatically.
async function refreshQueue() {
  let data = await api("queue");
  kind = data.kind;
  queueRows = data.rows;
  chosenSource = null;
  chosenCandidate = null;
  $("queue").replaceChildren();
  $("candidates").replaceChildren();
  $("saveMatch").disabled = true;
  $("newOutlet").disabled = true;
  $("newOutlet").style.display = kind === "outlet" ? "block" : "none";
  $("matchTitle").textContent =
    kind === "outlet" ? "Cocokkan outlet" : "Cocokkan produk";
  $("candidateLabel").textContent =
    kind === "outlet" ? "Cari nama dan alamat outlet" : "Cari produk yang sesuai";
  $("search").placeholder = kind === "outlet"
    ? "Contoh: Apotek Sehat Sudirman"
    : "Ketik sebagian nama produk…";
  if (!queueRows.length) {
    renderItem(
      $("queue"),
      "Semua baris sudah cocok",
      "Klik Lanjutkan untuk meneruskan proses.",
      false,
      null,
    );
    return;
  }
  queueRows.forEach((row, i) =>
    renderItem(
      $("queue"),
      row.nama || row.KODEPROD || "Tanpa nama",
      "Perusahaan " +
        idText(row.comid) +
        "· Kode " +
        (row.kode || row.KODEPROD),
      false,
      () => selectSource(i),
    ),
  );
}

function selectSource(i) {
  chosenSource = queueRows[i];
  chosenCandidate = null;
  [...$("queue").children].forEach((e, n) =>
    e.classList.toggle("selected", n === i),
  );
  $("sourceInfo").textContent =
    (chosenSource.nama || "") +
    "· " +
    (chosenSource.keterangan || "") +
    "· " +
    (chosenSource.kode_pos || "");
  $("search").value = "";
  $("saveMatch").disabled = true;
  $("newOutlet").disabled = false;
  searchCandidates();
}
async function searchCandidates() {
  if (!chosenSource) return;
  try {
    const source = chosenSource;
    const query = $("search").value;
    const rows = await api("search", {
      kind,
      company: chosenSource.comid,
      search: $("search").value,
    });
    if (chosenSource !== source || $("search").value !== query) return;
    chosenCandidate = null;
    $("saveMatch").disabled = true;
    $("candidates").replaceChildren();
    if (!rows.length)
      renderItem(
        $("candidates"),
        "Tidak ada kandidat",
        "Coba nama yang lebih singkat atau periksa data sumber.",
        false,
        null,
      );
    rows.forEach((row, i) =>
      renderItem(
        $("candidates"),
        row.nama || "Tanpa nama",
        kind === "outlet"
          ? (row.alamat_ktr || "") +
              "· " +
              (row.kodepos || "") +
              "· ID " +
              idText(row.outid)
          : "ID produk " + idText(row.proid),
        false,
        () => {
          chosenCandidate = row;
          [...$("candidates").children].forEach((e, n) =>
            e.classList.toggle("selected", n === i),
          );
          $("saveMatch").disabled = false;
        },
      ),
    );
  } catch (e) {
    showError(e.message);
  }
}

function selectedPayload() {
  return {
    kind,
    company: chosenSource.comid,
    distributor: chosenSource.disid,
    code: chosenSource.kode || chosenSource.KODEPROD,
    name: chosenSource.nama || "",
    selected_id: chosenCandidate
      ? (chosenCandidate.outid ?? chosenCandidate.proid)
      : null,
  };
}
async function saveMatch() {
  if (!chosenSource || !chosenCandidate) return;
  try {
    await api("match", selectedPayload());
    await refreshQueue();
    await poll();
  } catch (e) {
    showError(e.message);
  }
}
async function createOutlet() {
  if (!chosenSource) return;
  try {
    await api("new_outlet", selectedPayload());
    await refreshQueue();
    await poll();
  } catch (e) {
    showError(e.message);
  }
}
async function openOutput() {
  try {
    await api("open_output", { output_folder: $("folder").value });
    showError("");
  } catch (e) {
    showError(e.message);
  }
}
async function closeApplication() {
  if (window.closing) return;
  window.closing = true;
  clearInterval(pollTimer);
  $("closeApplication").disabled = true;
  $("closeApplication").textContent = "Menutup aplikasi…";
  try {
    const result = await api("shutdown");
    if (!result.closed) throw Error("Penutupan aplikasi belum selesai.");
    // Keep hidden controls intact so other in-flight UI callbacks cannot write
    // to removed elements. Polling has stopped and the worker is fully closed.
    document.body.classList.add("application-closed");
    const p = document.createElement("p");
    p.className = "closed-message";
    p.textContent = "Aplikasi ditutup. Tab ini dapat ditutup.";
    document.body.append(p);
  } catch (e) {
    window.closing = false;
    $("closeApplication").disabled = false;
    $("closeApplication").textContent = "Tutup aplikasi";
    pollTimer = setInterval(poll, 1500);
    showError(e.message);
  }
}

// Tender quantity triggers a question. It never automatically decides Yes.
let tenderPanelState = "";
async function updateTenderReview(state) {
  $("tenderReview").style.display =
    state === "WAITING_TENDER" ? "block" : "none";
  if (state !== "WAITING_TENDER") {
    tenderPanelState = "";
    return;
  }
  if (tenderPanelState === state) return;
  tenderPanelState = state;
  await refreshTenderRows();
}
async function refreshTenderRows() {
  const result = await api("queue");
  const container = $("tenderRows");
  container.replaceChildren();
  for (const row of result.rows) {
    const item = document.createElement("div");
    item.className = "item";
    const description = document.createElement("p");
    description.textContent =
      "Faktur: " +
      row.nomor_faktur +
      "· Produk: " +
      row.proid +
      "· " +
      (row.product || "") +
      "· KODE_PROD: " +
      row.KODE_PROD +
      "· Qty: " +
      row.sold_quantity;
    item.append(description);
    for (const [label, decision] of [
      ["Ya, TENDER", true],
      ["Tidak", false],
    ]) {
      const button = document.createElement("button");
      button.textContent = label;
      button.className = decision ? "" : "secondary";
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          await api("tender", {
            company: idText(row.comid),
            distributor: idText(row.disid),
            invoice: String(row.nomor_faktur),
            product: idText(row.proid),
            is_tender: decision,
          });
          await refreshTenderRows();
        } catch (error) {
          showError(error.message);
          button.disabled = false;
        }
      });
      item.append(button);
    }
    container.append(item);
  }
  if (!result.rows.length)
    container.textContent =
      "Semua keputusan tersimpan. Klik Lanjutkan untuk melanjutkan proses.";
}
// Explicit import prevents a stale input file on another PC overwriting shared APL.
async function importSharedAPL() {
  try {
    showError("");
    const count = await api("import_apl");
    $("detail").textContent =
      count +
      " baris APL diperbarui di database bersama. Jalankan proses untuk membuat laporan.";
  } catch (error) {
    showError(error.message);
  }
}
// TP choices are explicit. Show the complete master chain before saving.
let missingTPRows = [],
  selectedTPSource = null,
  selectedTP = null;

// Pending choices live in MySQL. Ignore replies from an earlier period or request.
let pendingPeriod = "", pendingRequest = 0, regenerating = false;
async function refreshPendingChanges() {
  const request = ++pendingRequest;
  const period = $("year").value + "-" + $("month").value;
  if (pendingPeriod !== period) $("pendingChanges").hidden = true;
  pendingPeriod = period;
  try {
    const changes = await api("pending_changes");
    if (request !== pendingRequest) return;
    const outlets = changes.filter((row) => row.kind === "TP").length;
    $("pendingCounts").textContent =
      "Belum diterapkan · " + outlets + " outlet · " +
      (changes.length - outlets) + " baris Panel";
    $("pendingList").replaceChildren(...changes.map((row) => {
      const item = document.createElement("li");
      item.textContent = (row.kind === "TP" ? "Outlet" : "Panel") + " · " + row.description;
      return item;
    }));
    $("pendingChanges").hidden = !changes.length;
  } catch (error) {
    if (request === pendingRequest) showError(error.message);
  }
}

async function refreshMissingTP() {
  try {
    showError("");
    missingTPRows = await api("tp_queue");
    selectedTPSource = null;
    selectedTP = null;
    $("saveTP").disabled = true;
    $("tpHierarchy").textContent =
      "Rantai struktur akan ditampilkan sebelum disimpan.";
    $("tpCandidates").replaceChildren();
    renderMissingTP();
    const count = missingTPRows.reduce((sum, row) => sum + row.rows, 0);
    $("tpStatus").textContent = count
      ? count +
        " baris dalam " +
        missingTPRows.length +
        " outlet belum memiliki TP. Pilih outlet dan TP, simpan, lalu klik Buat ulang laporan."
      : "Semua TP sudah terisi. Klik Buat ulang laporan untuk memperbarui file Excel.";
  } catch (error) {
    showError(error.message);
  }
}

function renderMissingTP() {
  const search = $("tpSourceSearch").value.toLowerCase();
  $("tpQueue").replaceChildren();
  const visible = missingTPRows.filter((row) =>
    [row.outlet, row.outid, row.alamat, row.distributor]
      .join(" ")
      .toLowerCase()
      .includes(search),
  );
  for (const row of visible) {
    renderItem(
      $("tpQueue"),
      row.outlet || "Tanpa nama outlet",
      "Outlet " +
        row.outid +
        " · " +
        (row.distributor || "") +
        " · " +
        row.rows +
        " baris · " +
        row.bulan +
        "/" +
        row.tahun +
        " · " +
        (row.alamat || ""),
      selectedTPSource?.key === row.key,
      () => {
        selectedTPSource = row;
        selectedTP = null;
        $("saveTP").disabled = true;
        $("tpHierarchy").textContent =
          "Pilih TP untuk outlet " + (row.outlet || row.outid) + ".";
        renderMissingTP();
        searchTP();
      },
    );
  }
  if (!visible.length)
    renderItem(
      $("tpQueue"),
      "Tidak ada baris",
      "Tidak ada TPID 0 yang cocok dengan pencarian.",
      false,
    );
}

async function searchTP() {
  if (!selectedTPSource) return;
  try {
    const candidates = await api("tp_search", { search: $("tpSearch").value });
    $("tpCandidates").replaceChildren();
    selectedTP = null;
    $("saveTP").disabled = true;
    for (const row of candidates) {
      renderItem(
        $("tpCandidates"),
        row.MRNAME || "Tanpa nama TP",
        "TPID " + idText(row.MRID) + " · DM " + (row.DMNAME || "—"),
        false,
        () => {
          selectedTP = row;
          for (const child of $("tpCandidates").children)
            child.classList.remove("selected");
          const index = candidates.indexOf(row);
          $("tpCandidates").children[index].classList.add("selected");
          $("tpHierarchy").textContent = ["MR", "DM", "SM"]
            .map(
              (level) =>
                (level === "MR" ? "TP" : level) +
                ": " +
                (row[level + "NAME"] || "Tidak tercantum di master"),
            )
            .join("\n");
          $("saveTP").disabled = savingTP || !!model.busy;
        },
      );
    }
    if (!candidates.length)
      renderItem(
        $("tpCandidates"),
        "TP tidak ditemukan",
        "Coba nama atau wilayah lain.",
        false,
      );
  } catch (error) {
    showError(error.message);
  }
}

async function saveTPAssignment() {
  if (savingTP || !selectedTPSource || !selectedTP) return;
  const source = selectedTPSource;
  const period = $("year").value + "-" + $("month").value;
  savingTP = true;
  showError("");
  $("tpStatus").textContent = "Menyimpan pilihan TP…";
  $("saveTP").disabled = true;
  try {
    const result = await api("tp_save", {
      assignment_key: source.key,
      hierarchy_key: selectedTP.hierarchy_key,
    });
    if (period !== $("year").value + "-" + $("month").value) return;
    missingTPRows = missingTPRows.filter((row) => row.key !== source.key);
    selectedTPSource = selectedTP = null;
    $("tpCandidates").replaceChildren();
    $("tpHierarchy").textContent = "Pilih outlet berikutnya.";
    renderMissingTP();
    $("tpStatus").textContent =
      "Pilihan TP tersimpan untuk " + result.rows_saved + " baris. Sisa " +
      missingTPRows.length + " outlet. Buat ulang laporan setelah selesai.";
    void refreshPendingChanges();
  } catch (error) {
    $("tpStatus").textContent = error.message;
    showError(error.message);
  } finally {
    savingTP = false;
    $("saveTP").disabled = !!model.busy || !selectedTPSource || !selectedTP;
  }
}

async function regenerateReports() {
  try {
    showError("");
    await api("regenerate_reports");
    regenerating = true;
    $("tpStatus").textContent =
      "Membuat ulang laporan dari hasil dan pilihan TP yang tersimpan…";
    await poll();
  } catch (error) {
    showError(error.message);
  }
}

// Panel edits never change the source invoice: each product keeps its original total.
let panelRows = [],
  panelSource = null,
  panelTPs = [];
async function searchPanelSales() {
  try {
    if (model.busy) throw Error("Tunggu proses berjalan selesai.");
    panelRows = await api("panel_search", {
      field: $("panelField").value,
      search: $("panelSearch").value,
    });
    panelTPs = await api("tp_search");
    renderPanelResults();
  } catch (error) {
    showError(error.message);
  }
}
function renderPanelResults() {
  $("panelSelected").textContent = "";
  $("panelResults").replaceChildren();
  panelSource = null;
  $("panelShares").replaceChildren();
  updatePanelBalance();
  for (const row of panelRows)
    renderItem(
      $("panelResults"),
      row.outlet + " · " + row.nomor_faktur,
      row.product +
        " · Qty " +
        row.quantity +
        (row.allocations.length
          ? " · Panel " + row.allocations.map((share) => {
              const tp = panelTPs.find((item) => item.hierarchy_key === share.hierarchy_key);
              return (tp?.MRNAME || "Periksa TP") + " × " + share.quantity;
            }).join(", ")
          : " · TP " + (row.TP || "Belum terisi")),
      false,
      () => selectPanelSource(row),
    );
  if (!panelRows.length) $("panelResults").textContent = "Tidak ada hasil.";
}

function selectPanelSource(row) {
  panelSource = row;
  $("panelSelected").textContent =
    row.outlet +
    " · Faktur " +
    row.nomor_faktur +
    " · " +
    row.product +
    " · Qty asli " +
    row.quantity;
  $("panelShares").replaceChildren();
  if (row.allocations.length) row.allocations.forEach(addPanelShare);
  else
    addPanelShare({
      quantity: row.quantity,
      hierarchy_key: panelTPs.find((tp) => idText(tp.MRID) === idText(row.TPID))
        ?.hierarchy_key,
    });
  updatePanelBalance();
}
function addPanelShare(allocation = {}) {
  if (!panelSource) return;
  const line = document.createElement("div");
  line.className = "panel-share";
  const tp = document.createElement("input");
  tp.type = "search";
  tp.setAttribute("aria-label", "TP penerima sales");
  tp.placeholder = "Ketik nama, TPID atau wilayah…";
  const list = document.createElement("datalist");
  list.id = "panel-tp-" + crypto.randomUUID();
  tp.setAttribute("list", list.id);
  panelTPs.forEach((person) => {
    const option = document.createElement("option");
    option.value = idText(person.MRID) + " · " + person.MRNAME;
    list.append(option);
  });
  const selected = panelTPs.find(
    (person) => person.hierarchy_key === allocation.hierarchy_key,
  );
  tp.value = selected ? idText(selected.MRID) + " · " + selected.MRNAME : "";
  tp.oninput = updatePanelBalance;
  const quantity = document.createElement("input");
  quantity.type = "number";
  quantity.step = "1";
  quantity.setAttribute("aria-label", "Quantity TP");
  quantity.value = allocation.quantity ?? 0;
  const remove = document.createElement("button");
  remove.className = "quiet";
  remove.textContent = "Hapus";
  remove.onclick = () => {
    line.remove();
    updatePanelBalance();
  };
  tp.onchange = updatePanelBalance;
  quantity.oninput = updatePanelBalance;
  line.append(tp, quantity, remove, list);
  $("panelShares").append(line);
  updatePanelBalance();
}
function panelAllocations() {
  return [...$("panelShares").children].map((line) => ({
    hierarchy_key:
      panelTPs.find(
        (tp) =>
          idText(tp.MRID) + " · " + tp.MRNAME ===
          line.querySelector('input[type="search"]').value,
      )?.hierarchy_key || "",
    quantity: line.querySelector('input[type="number"]').value,
  }));
}
function updatePanelBalance() {
  const allocations = panelAllocations();
  const total = allocations.reduce((sum, row) => sum + Number(row.quantity), 0);
  const original = Number(panelSource?.quantity || 0);
  const valid =
    panelSource &&
    allocations.length &&
    total === original &&
    allocations.every(
      (row) =>
        row.hierarchy_key &&
        Number.isInteger(Number(row.quantity)) &&
        Number(row.quantity) * original > 0,
    ) &&
    new Set(allocations.map((row) => row.hierarchy_key)).size ===
      allocations.length;
  $("panelBalance").textContent = panelSource
    ? "Asli: " +
      original +
      " · Dibagi: " +
      total +
      " · Sisa: " +
      (original - total)
    : "";
  $("savePanel").disabled = !valid || model.busy;
  $("savePanelInvoice").disabled =
    !valid || allocations.length !== 1 || model.busy;
}
let savingPanel = false;
async function savePanelSales(whole_invoice) {
  if (savingPanel || !panelSource) return;
  savingPanel = true;
  const source = panelSource;
  $("savePanel").disabled = $("savePanelInvoice").disabled = true;
  try {
    const result = await api("panel_save", {
      key: panelSource.key,
      allocations: panelAllocations(),
      whole_invoice,
    });
    if (panelSource !== source) return;
    for (const row of panelRows) {
      if (result.by_key[row.key]) row.allocations = result.by_key[row.key];
    }
    renderPanelResults();
    $("panelStatus").textContent =
      result.saved +
      " alokasi produk tersimpan. Klik Buat ulang laporan untuk menerapkan ke Excel.";
    void refreshPendingChanges();
  } catch (error) {
    showError(error.message);
  } finally {
    savingPanel = false;
    updatePanelBalance();
  }
}
// Period changes invalidate selections made against a different month.
function clearReportSelections() {
    panelSource = null;
    $("panelSelected").textContent = "";
    $("tpHierarchy").textContent = "";
    $("tpCandidates").replaceChildren();
    selectedTPSource = null;
    selectedTP = null;
    $("panelShares").replaceChildren();
    $("panelResults").textContent = "Cari data pada periode yang dipilih.";
    missingTPRows = [];
    renderMissingTP();
    updatePanelBalance();
}
["month", "year"].forEach((id) =>
  $(id).addEventListener("change", () => {
    clearReportSelections();
    $("tpStatus").textContent = "Cari Outlet Blanks pada periode yang dipilih.";
    $("panelStatus").textContent = "";
    void refreshPendingChanges();
  }),
);
poll();
let pollTimer = setInterval(poll, 1500);

$("structureLink").addEventListener("click", () => {
  $("structureLink").href =
    "/structure?year=" + $("year").value + "&month=" + $("month").value;
});

// Upload the untouched distributor export. Python validates all rows and totals.
let distributorUpload = null;
function resetCsvPreview() {
  distributorUpload = null;
  $("publishCsv").disabled = true;
  $("csvSummary").textContent =
    "Klik Upload & periksa CSV untuk memvalidasi file.";
}
async function previewDistributorCsv() {
  try {
    showError("");
    resetCsvPreview();
    const file = $("distributorCsv").files[0];
    if (!file) throw Error("Pilih file CSV distributor.");
    if (file.size > 20 * 1024 * 1024) throw Error("Maksimum file 20 MB.");
    $("previewCsv").disabled = true;
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = () => reject(Error("File tidak dapat dibaca."));
      reader.readAsDataURL(file);
    });
    distributorUpload = await api("csv_preview", {
      filename: file.name,
      content,
    });
    $("csvSummary").textContent =
      distributorUpload.filename +
      " · " +
      distributorUpload.rows +
      " baris · Latest Billing Date: " +
      distributorUpload.latest_billing_date +
      " · Qty: " +
      distributorUpload.totals.QUANTUM +
      " · Net: " +
      distributorUpload.totals.VALUE_NETT +
      ". Klik Gunakan data CSV untuk memasukan data bulan tsb.";
    $("publishCsv").disabled = false;
  } catch (error) {
    showError(error.message);
  } finally {
    $("previewCsv").disabled = false;
  }
}
async function publishDistributorCsv() {
  if (!distributorUpload) return;
  $("publishCsv").disabled = true;
  try {
    const result = await api("csv_import", {
      upload_id: distributorUpload.upload_id,
    });
    $("csvSummary").textContent =
      result.rows +
      " baris CSV tersimpan bersama untuk " +
      result.periods.join(", ") +
      ". Pilih bulan dan jalankan proses untuk memperbarui laporan.";
    distributorUpload = null;
  } catch (error) {
    showError(error.message);
    $("publishCsv").disabled = false;
  }
}

// Customer Details has its own schema and preview; no sales rows are imported.
let customerDetailsUpload=null;
function resetCustomerDetailsPreview(){showCustomerDetailConflicts({});customerDetailsUpload=null;$("customerDetailsImport").disabled=true;$("customerDetailsSummary").textContent="Klik Upload & periksa customer untuk memvalidasi file.";}
async function previewCustomerDetails(){
 try{
  showError("");resetCustomerDetailsPreview();const file=$("customerDetailsFile").files[0];
  if(!file)throw Error("Pilih CSV Customer Details.");if(file.size>20*1024*1024)throw Error("Maksimum file 20 MB.");
  $("customerDetailsPreview").disabled=true;
  const content=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(",")[1]);reader.onerror=()=>reject(Error("File tidak dapat dibaca."));reader.readAsDataURL(file);});
  customerDetailsUpload=await api("customer_details_preview",{filename:file.name,content});
  const result=customerDetailsUpload;
  showCustomerDetailConflicts(result);
  $("customerDetailsSummary").textContent=result.rows+" baris · "+result.customers+" customer · "+result.matched_customers+" cocok · "+result.unmatched_customers+" belum memiliki mapping · "+result.outlets_to_enrich+" outlet akan diperbarui. "+result.preserved_or_conflicting_fields+" field ambigu/tidak cocok dilewati; nilai jelas dari file baru menggantikan data lama. "+(result.ambiguous_customers||0)+" customer memiliki variasi data; field ambigu tidak ditimpa. Baris ganda/SA Group tetap disimpan.";
  $("customerDetailsImport").disabled=false;
 }catch(error){showError(error.message);}finally{$("customerDetailsPreview").disabled=false;}
}
async function importCustomerDetails(){
 if(!customerDetailsUpload)return;$("customerDetailsImport").disabled=true;
 try{
  const result=await api("customer_details_import",{upload_id:customerDetailsUpload.upload_id});
  $("customerDetailsSummary").textContent=result.customers+" profil customer tersimpan · "+result.outlets_to_enrich+" outlet diperbarui · "+result.unmatched_customers+" profil belum memiliki mapping. Jalankan seluruh proses untuk memakai detail baru dalam laporan.";
  customerDetailsUpload=null;
 }catch(error){showError(error.message);$("customerDetailsImport").disabled=false;}
}

// Conflicting source fields are reviewable; the importer does not pick a value.
function showCustomerDetailConflicts(result) {
  const panel=$("customerDetailsConflicts"), list=$("customerDetailsConflictRows");
  list.replaceChildren();
  const conflicts=result.conflict_details||[];
  panel.style.display=conflicts.length?"block":"none";
  for(const record of conflicts){
    const item=document.createElement("div");item.className="item";
    const heading=document.createElement("strong");heading.textContent=record.customer_code+" · "+(record.name||"Nama bervariasi");item.append(heading);
    for(const [field,values] of Object.entries(record.fields)){
      const text=document.createElement("p");const labels={name:"Nama",name2:"Nama tambahan",address1:"Alamat 1",address2:"Alamat 2",postcode:"Kode pos",city:"Kota",district:"Kecamatan/kelurahan"};text.textContent=(labels[field]||field)+": "+values.join(" / ");item.append(text);
    }
    list.append(item);
  }
}
