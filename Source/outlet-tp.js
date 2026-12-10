// Global outlet/TP editor. No completed report or selected period is required.
let outletTpOptions = null;
let outletTpSelected = null;
let outletTpSaving = false;
let outletTpHistoryPage = 1;

function outletTpLabel(person) {
  return String(person.person_id) + " · " + person.person_name;
}

function outletTpName(id) {
  if (!id || String(id) === "0") return "TP kosong (0)";
  const person = outletTpOptions?.people.find((p) => String(p.person_id) === String(id));
  return person ? outletTpLabel(person) : String(id) + " · TP tidak tersedia";
}

async function ensureOutletTpOptions() {
  if (outletTpOptions) return;
  outletTpOptions = await api("outlet_tp_options");
  for (const company of outletTpOptions.companies) {
    const option = document.createElement("option");
    option.value = company.comid;
    option.textContent = company.nama_comid + " · " + company.comid;
    $("outletTpCompany").append(option);
  }
  for (const person of outletTpOptions.people) {
    const option = document.createElement("option");
    option.value = outletTpLabel(person);
    $("outletTpPeople").append(option);
  }
}

function updateOutletTpControls() {
  $("outletTpFields").disabled = !outletTpSelected || outletTpSaving || !!model.busy;
}

async function searchOutletTpAssignments(keepSelection = false) {
  try {
    await ensureOutletTpOptions();
    const old = keepSelection ? outletTpSelected : null;
    outletTpSelected = null;
    updateOutletTpControls();
    $("outletTpSelected").textContent = "Pilih outlet terlebih dahulu.";
    $("outletTpStatus").textContent = "Mencari outlet…";
    const result = await api("outlet_tp_search", {
      search: $("outletTpSearch").value,
      company: $("outletTpCompany").value,
      unassigned: $("outletTpUnassigned").checked,
    });
    $("outletTpResults").replaceChildren();
    $("outletTpHistoryRows").textContent = "Pilih outlet untuk melihat riwayat.";
    $("outletTpResultCount").textContent = result.rows.length + " outlet" +
      (result.more ? " · Maksimum 50 ditampilkan; persempit pencarian." : "");
    for (const row of result.rows) {
      const button = document.createElement("button");
      button.className = "item secondary";
      const title = document.createElement("strong");
      title.textContent = row.outlet + " · " + row.comid + "/" + row.outid;
      const detail = document.createElement("small");
      detail.textContent = row.mappings.length
        ? row.mappings.map((m) => m.division + ": " + outletTpName(m.tpid)).join(" | ")
        : "Belum memiliki assignment";
      button.append(title, detail);
      button.onclick = () => selectOutletTp(row);
      $("outletTpResults").append(button);
    }
    if (!result.rows.length) $("outletTpResults").textContent = "Tidak ada outlet yang cocok.";
    if (old) {
      const row = result.rows.find((r) => String(r.comid) === String(old.comid) && String(r.outid) === String(old.outid));
      if (row) selectOutletTp(row, $("outletTpDivision").value);
    }
    $("outletTpStatus").textContent = "";
  } catch (error) {
    $("outletTpStatus").textContent = error.message;
  }
}

function selectOutletTp(row, division = null) {
  outletTpSelected = row;
  $("outletTpSelected").textContent = row.outlet + " · Perusahaan " + row.comid +
    " · Outlet " + row.outid + "\n" + (row.address || "") + " · " + (row.city || "");
  $("outletTpDivision").replaceChildren();
  for (const name of outletTpOptions.divisions) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    $("outletTpDivision").append(option);
  }
  $("outletTpDivision").value = division || row.mappings[0]?.division ||
    (outletTpOptions.divisions.includes("LINE2") ? "LINE2" : outletTpOptions.divisions[0]);
  showOutletTpDivision();
  updateOutletTpControls();
  if ($("outletTpHistory").open) loadOutletTpHistory(1);
}

function currentOutletTpMapping() {
  return outletTpSelected?.mappings.find((m) =>
    m.division.trim().toUpperCase() === $("outletTpDivision").value);
}

function showOutletTpDivision() {
  const mapping = currentOutletTpMapping();
  const person = outletTpOptions.people.find((p) => String(p.person_id) === String(mapping?.tpid));
  $("outletTpCurrent").textContent = mapping
    ? "Saat ini: " + outletTpName(mapping.tpid) + " · Diubah " + mapping.modified
    : "Belum ada assignment untuk divisi ini.";
  $("outletTpPerson").value = person ? outletTpLabel(person) : "";
  $("outletTpReason").value = "";
}

function clearOutletTpPerson() {
  $("outletTpPerson").value = "";
  $("outletTpPerson").focus();
}

async function saveOutletTpAssignment() {
  if (!outletTpSelected || outletTpSaving) return;
  try {
    const typed = $("outletTpPerson").value.trim();
    const person = outletTpOptions.people.find((p) => outletTpLabel(p) === typed);
    if (typed && !person) throw Error("Pilih TP dari saran pencarian, atau kosongkan field TP.");
    if (!$("outletTpReason").value.trim()) throw Error("Isi alasan perubahan.");
    outletTpSaving = true;
    updateOutletTpControls();
    const result = await api("outlet_tp_save", {
      comid: String(outletTpSelected.comid), outid: String(outletTpSelected.outid),
      division: $("outletTpDivision").value, tpid: person ? String(person.person_id) : "0",
      version: currentOutletTpMapping()?.version || null,
      reason: $("outletTpReason").value,
    });
    await searchOutletTpAssignments(true);
    $("outletTpStatus").textContent = result.message;
  } catch (error) {
    $("outletTpStatus").textContent = error.message;
  } finally {
    outletTpSaving = false;
    updateOutletTpControls();
  }
}

async function loadOutletTpHistory(page = 1) {
  if (!outletTpSelected) return;
  const selected = outletTpSelected;
  try {
    const result = await api("outlet_tp_history", {
      comid: String(selected.comid), outid: String(selected.outid), page,
    });
    if (outletTpSelected !== selected) return; // Ignore a delayed previous outlet.
    outletTpHistoryPage = result.page;
    $("outletTpHistoryRows").replaceChildren();
    for (const row of result.rows) {
      const entry = document.createElement("div");
      entry.className = "item";
      const title = document.createElement("strong");
      title.textContent = row.created + " · " + row.division + " · " +
        (row.old_tpid === null ? "Belum ada assignment" : outletTpName(row.old_tpid)) + " → " + outletTpName(row.new_tpid);
      const detail = document.createElement("small");
      detail.textContent = row.reason + " · " + row.source_user + " / " + row.source_pc;
      entry.append(title, detail);
      $("outletTpHistoryRows").append(entry);
    }
    if (!result.rows.length) $("outletTpHistoryRows").textContent = "Belum ada perubahan dari editor ini.";
    $("outletTpHistoryPage").textContent = result.page + " / " + result.pages + " · " + result.total + " perubahan";
    $("outletTpHistoryPrevious").disabled = result.page <= 1;
    $("outletTpHistoryNext").disabled = result.page >= result.pages;
  } catch (error) {
    $("outletTpHistoryRows").textContent = error.message;
  }
}
