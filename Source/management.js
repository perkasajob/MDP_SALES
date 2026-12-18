const el = id => document.getElementById(id);
const kind = location.pathname.slice(1);
const performancePage = kind === "performance";
const reports = kind === "reports" || performancePage;
const products = kind === "products";
const title = performancePage ? "Kinerja salesperson dan outlet" : reports ? "Ringkasan penjualan" : products ? "Master produk" : "Cabang distributor APL";
const fields = products ? {
  proid:"ID produk", nama:"Nama produk", kemasan:"Kemasan", isi:"Isi",
  satuan:"Satuan", hna:"HNA", prgid:"ID grup produk"
} : {
  COMID:"ID perusahaan", DISID:"ID cabang", KODE:"Kode cabang APL", NAMA:"Nama cabang",
  KOTA:"Kota", DIST_KOTA:"Kode mitra ERP", erp_city:"Kota ERP", ID_KOTA:"Kode kota",
  ALAMAT:"Alamat", CP:"Kontak", TELP:"Telepon (angka)", AREA:"Area", REGION:"Region",
  PULAU:"Pulau", ID_PROV:"Kode provinsi", URUT_KOTA:"Urutan kota",
  URUT_PROV:"Urutan provinsi", URUT_PROV2:"Urutan provinsi 2"
};
const visible = products ? ["proid","nama","kemasan","isi","satuan","hna"]
  : ["COMID","DISID","KODE","NAMA","KOTA","DIST_KOTA"];
const number = new Intl.NumberFormat("id-ID", {maximumFractionDigits: 5});
const months = Array.from({length:12}, (_,i) =>
  new Date(2026,i,1).toLocaleString("id-ID",{month:"long"}));
const pageSize = 20;
let master = [], rows = [], page = 1, selected = null, operation, report, request = 0;

document.title = el("title").textContent = title;
document.querySelector('nav a[href="' + location.pathname + '"]').setAttribute("aria-current","page");
function message(text, failed=false) {
  el("status").textContent = text;
  el("status").classList.toggle("failed", failed);
}
function button(label, style, handler) {
  const node = document.createElement("button");
  node.type = "button";
  node.className = style;
  node.textContent = label;
  node.onclick = handler;
  return node;
}
function display(headers, data) {
  page = 1;
  rows = data;
  const tr = document.createElement("tr");
  headers.forEach((name, index) => {
    const th = document.createElement("th");
    th.textContent = name;
    if (reports && index) th.className = "numeric";
    tr.append(th);
  });
  el("head").replaceChildren(tr);
  render();
}
function render() {
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  el("body").replaceChildren();
  for (const row of rows.slice((page-1)*pageSize, page*pageSize)) {
    const tr = el("body").insertRow();
    if (reports) {
      row.forEach((value,index) => {
        const cell = tr.insertCell();
        cell.textContent = value == null ? "—" : index ? number.format(value) : value;
        if (index) cell.className = "numeric";
      });
    } else {
      for (const field of visible) tr.insertCell().textContent = row[field] ?? "—";
      tr.insertCell().append(button("Edit","secondary",()=>edit(row,"update")),
        button("Hapus","danger",()=>edit(row,"delete")));
    }
  }
  el("page").textContent = "Halaman " + page + " / " + pages + " · " + rows.length + " baris";
  el("prev").disabled = page <= 1;
  el("next").disabled = page >= pages;
}
el("prev").onclick = () => { page--; render(); };
el("next").onclick = () => { page++; render(); };

function filterMaster() {
  const terms = el("search").value.toLowerCase().trim().split(/\s+/);
  const matches = master.filter(row => {
    const text = Object.keys(fields).map(key => row[key]).join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  });
  display([...visible.map(key => fields[key]), "Tindakan"], matches);
}
async function loadMaster(saved=false) {
  el("reload").disabled = true;
  message("Memuat data…");
  try {
    master = await requestDashboardAction("master_list", {kind});
    filterMaster();
    message(saved ? "Perubahan tersimpan di History / log. Jalankan seluruh proses untuk memperbarui laporan." :
      master.length + (products ? " produk" : " cabang APL"));
  } catch (err) {
    message((saved ? "Perubahan sudah disimpan. Muat ulang daftar. " : "") + err.message,true);
  } finally { el("reload").disabled = false; }
}
function edit(row, action) {
  selected = row;
  operation = action;
  const deleting = action === "delete";
  el("inputs").replaceChildren();
  el("error").textContent = el("reason").value = "";
  el("editTitle").textContent = ({create:"Tambah",update:"Edit",delete:"Hapus"})[action] +
    (products ? " produk" : " cabang APL");
  for (const [key,name] of Object.entries(fields)) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.name = key;
    input.value = row?.[key] ?? "";
    input.readOnly = deleting || (row && ["proid","COMID","DISID","KODE","DIST_KOTA"].includes(key))
      || (key === "erp_city" && row?.partners > 1);
    input.required = ["proid","nama","COMID","DISID","KODE","NAMA","KOTA","DIST_KOTA","erp_city"].includes(key);
    input.maxLength = ({kemasan:30,satuan:15,PULAU:45})[key] || 255;
    label.append(name + (input.required ? " *" : ""),input);
    el("inputs").append(label);
  }
  el("hint").textContent = deleting ? "Hapus data ini dari master bersama? Data yang masih digunakan tidak dapat dihapus." :
    row?.partners > 1 ? "Beberapa cabang menggunakan kode mitra ini. Kota ERP dikunci." :
    "Kolom bertanda * wajib diisi. Gunakan titik untuk desimal.";
  el("save").textContent = deleting ? "Ya, hapus" : "Simpan";
  el("save").className = deleting ? "danger" : "";
  el("dialog").showModal();
}
el("cancel").onclick = () => el("dialog").close();
el("dialog").oncancel = event => { if (el("save").disabled) event.preventDefault(); };
el("edit").onsubmit = async event => {
  event.preventDefault();
  if (el("save").disabled) return;
  el("save").disabled = el("cancel").disabled = true;
  try {
    await requestDashboardAction("master_save", {
      kind,operation,row_id:selected?._pj_row,version:selected?.version,
      values:Object.fromEntries(new FormData(event.target)),reason:el("reason").value
    });
    el("dialog").close();
    el("search").value = "";
    await loadMaster(true);
  } catch (err) { el("error").textContent = err.message; }
  finally { el("save").disabled = el("cancel").disabled = false; }
};

function showPerformance(headers, data) {
  el("performanceTools").hidden = false;
  const metric = el("rankMetric");
  metric.replaceChildren();
  headers.forEach((label, index) => {
    if (index) metric.add(new Option(label, index));
  });
  metric.value = headers.indexOf("Neto");
  el("findPerformance").value = "";
  el("direction").value = "desc";
  function rank() {
    const column = Number(metric.value);
    const sign = el("direction").value === "asc" ? 1 : -1;
    const search = el("findPerformance").value.trim().toLowerCase();
    const matches = data.filter(row => row[0].toLowerCase().includes(search));
    matches.sort((a, b) => {
      if (a[column] == null || b[column] == null)
        return Number(a[column] == null) - Number(b[column] == null);
      return sign * (a[column] - b[column]);
    });
    display(headers, matches);
  }
  el("findPerformance").oninput = rank;
  metric.onchange = el("direction").onchange = rank;
  rank();
}

function resetReport() {
  el("performanceTools").hidden = true;
  request++;
  el("monthLabel").hidden = el("mode").value === "year";
  el("download").disabled = true;
  el("metrics").replaceChildren();
  el("tabs").replaceChildren();
  display([],[]);
  message("Pilih periode lalu klik Buat ringkasan.");
}
async function generate(event) {
  event.preventDefault();
  resetReport();
  const seq = request;
  const params = {year:Number(el("year").value),month:el("monthLabel").hidden ? 0 : Number(el("month").value)};
  message("Menghitung penjualan…");
  try {
    params.performance = performancePage;
    const result = await requestDashboardAction("sales_summary",params);
    if (seq !== request) return;
    report = params;
    message("Periode " + result.period + " · Bulan terbit: " + result.months.map(m=>months[m-1]).join(", ") +
      ". Nilai dalam rupiah. Faktur dihitung sekali per kelompok.");
    if (performancePage) {
      el("status").textContent += " Total dan Excel mencakup seluruh periode. Pencarian hanya menyaring tabel.";
    }
    result.columns.forEach((name,i) => {
      const card = document.createElement("div");
      const amount = document.createElement("strong");
      amount.textContent = number.format(result.tables.Total[0][i+1]);
      card.append(name,amount);
      el("metrics").append(card);
    });
    for (const [label,data] of Object.entries(result.tables)) {
      if (label === "Total") continue;
      const tab = button(label,"secondary",()=>{
        for (const node of el("tabs").children) node.className = "secondary";
        tab.className = "";
        if (performancePage) showPerformance(result.headers[label], data);
        else display([label,...result.columns],data);
      });
      el("tabs").append(tab);
    }
    el("tabs").firstChild.click();
    el("download").disabled = false;
  } catch (err) { if (seq === request) message(err.message,true); }
}
el("download").onclick = async () => {
  const seq = request;
  el("download").disabled = true;
  try {
    const file = await requestDashboardAction("sales_summary",{...report,excel:true});
    if (seq !== request) return;
    const bytes = Uint8Array.from(atob(file.content), ch=>ch.charCodeAt(0));
    const link = document.createElement("a");
    link.download = file.filename;
    link.href = URL.createObjectURL(new Blob([bytes],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),60000);
  } catch (err) { if (seq === request) message(err.message,true); }
  finally { if (seq === request) el("download").disabled = false; }
};
if (reports) {
  el("filters").hidden = false;
  months.forEach((name,i)=>el("month").add(new Option(name,i+1)));
  const now = new Date();
  el("year").value = now.getFullYear();
  el("month").value = now.getMonth()+1;
  el("filters").oninput = resetReport;
  el("filters").onsubmit = generate;
  el("filters").requestSubmit();
} else {
  el("controls").hidden = el("add").hidden = false;
  el("search").placeholder = products ? "Nama atau ID produk" : "Kode, nama cabang, atau kota";
  el("search").oninput = filterMaster;
  el("add").textContent = products ? "Tambah produk" : "Tambah cabang";
  el("add").onclick = ()=>edit(null,"create");
  el("reload").onclick = ()=>loadMaster();
  loadMaster();
}
