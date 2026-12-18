// Names are selected from a role-specific directory; IDs are never guessed.
const fields=["MRID","MRNAME","SP","SPVID","SPVNAME","DMID","DMNAME","AMID","AMNAME","RMID","RMNAME","SMID","SMNAME","GSMID","GSMNAME","divid","desc"];
const roles=["MR","SPV","DM","AM","RM","SM","GSM"];
const byId=id=>document.getElementById(id);
const idText=value=>String(value??"").replace(/\.0+$/,"");
let rows=[],directory=[],structureVersion=null,personVersion=null,personQuery=0,historyPage=1,historyRequest=0;
const today=new Date(),params=new URLSearchParams(location.search);
byId("structureYear").value=params.get("year")||today.getFullYear();
byId("structureMonth").value=params.get("month")||today.getMonth()+1;

async function api(action,data={}) {
  return requestDashboardAction(action, { year: Number(byId("structureYear").value), month: Number(byId("structureMonth").value), ...data });
}
function personLabel(person){return person.person_name+" · ID "+idText(person.person_id);}
fields.forEach(key=>{
 const label=document.createElement("label");label.textContent=key==="MRID"?"TPID":key==="MRNAME"?"Nama TP":key==="SP"?"Sales Person (wilayah ERP)":key;
 const input=document.createElement("input");input.id="field_"+key;input.type=key.endsWith("ID")?"number":"text";input.step="1";
 if(key.endsWith("ID"))input.readOnly=true;
 if(key.endsWith("NAME")) {
  const role=key.slice(0,-4),list=document.createElement("datalist");list.id="names_"+role;
  input.type="search";input.placeholder="Cari nama…";input.setAttribute("list",list.id);
  input.oninput=()=>{
   const person=directory.find(p=>p.role===role&&personLabel(p)===input.value);
   byId("field_"+role+"ID").value=person?idText(person.person_id):"";
  };
  label.append(list);
 }
 label.append(input);byId("structureFields").append(label);
});
function updateNameSuggestions(){roles.forEach(role=>{const list=byId("names_"+role);list.replaceChildren();directory.filter(p=>p.role===role).forEach(person=>{const option=document.createElement("option");option.value=personLabel(person);list.append(option);});});}
function edit(row){fields.forEach(key=>{
 const input=byId("field_"+key);let value=row[key]??"";
 if(key.endsWith("ID"))value=idText(value);
 if(key.endsWith("NAME")){const role=key.slice(0,-4);const person=directory.find(p=>p.role===role&&idText(p.person_id)===idText(row[role+"ID"]));value=person?personLabel(person):value;}
 input.value=value;
});byId("structureReason").value="";}
function render(){const query=byId("structureSearch").value.toLowerCase();byId("structureRows").replaceChildren();rows.filter(row=>(row.MRID+" "+row.MRNAME).toLowerCase().includes(query)).forEach(row=>{const option=document.createElement("option");option.value=idText(row.MRID);option.textContent=idText(row.MRID)+" · "+row.MRNAME;byId("structureRows").append(option);});edit(rows.find(row=>idText(row.MRID)===byId("structureRows").value)||{});}
async function load(){try{
 const result=await api("structure_load");rows=result.rows;structureVersion=result.version;
 directory=await api("salesperson_search");updateNameSuggestions();render();
 byId("structureStatus").textContent=result.copied_from?"Disalin dari "+result.copied_from:rows.length+" TP tersimpan untuk periode ini.";
 await searchPeople();await history();
}catch(error){byId("structureStatus").textContent=error.message;}}
byId("loadStructure").onclick=load;byId("structureSearch").oninput=render;
byId("structureRows").onchange=()=>edit(rows.find(row=>idText(row.MRID)===byId("structureRows").value)||{});
byId("newStructure").onclick=()=>edit({});
byId("structureForm").onsubmit=async event=>{event.preventDefault();try{
 const row=Object.fromEntries(fields.map(key=>[key,byId("field_"+key).value]));
 for(const role of roles){const id=row[role+"ID"];const person=directory.find(p=>p.role===role&&idText(p.person_id)===id);if(id&&!person)throw Error("Pilih nama "+role+" dari daftar.");if(person)row[role+"NAME"]=person.person_name;}
 await api("structure_save",{row,reason:byId("structureReason").value,version:structureVersion});historyPage=1;await load();byId("structureStatus").textContent="Struktur dan history tersimpan. Buat ulang laporan untuk menerapkan.";
}catch(error){byId("structureStatus").textContent=error.message;}};
roles.forEach(role=>{const option=document.createElement("option");option.value=role;option.textContent=role==="MR"?"TP":role;byId("personRole").append(option);});
function resetPerson(){selectIdChangePerson(null);personVersion=null;byId("personId").value="";byId("personId").readOnly=false;byId("personName").value="";byId("personReason").value="";}
async function searchPeople(){const sequence=++personQuery;try{
 const found=await api("salesperson_search",{role:byId("personRole").value,search:byId("personSearch").value});if(sequence!==personQuery)return;
 byId("personResults").replaceChildren();found.forEach(person=>{const button=document.createElement("button");button.type="button";button.className="item quiet";button.textContent=personLabel(person);button.onclick=()=>{selectIdChangePerson(person);personVersion=person.version;byId("personId").value=idText(person.person_id);byId("personId").readOnly=true;byId("personName").value=person.person_name;byId("personReason").value="";};byId("personResults").append(button);});
}catch(error){byId("personStatus").textContent=error.message;}}
byId("personSearch").oninput=searchPeople;byId("personRole").onchange=()=>{resetPerson();searchPeople();};byId("newPerson").onclick=resetPerson;
byId("personForm").onsubmit=async event=>{event.preventDefault();try{
 const result=await api("salesperson_save",{role:byId("personRole").value,person_id:byId("personId").value,person_name:byId("personName").value,version:personVersion,reason:byId("personReason").value,apply_month:byId("applyPersonMonth").checked});
 resetPerson();historyPage=1;await load();byId("personStatus").textContent="Nama dan history tersimpan. "+result.structure_rows_updated+" baris struktur diperbarui pada periode ini.";
}catch(error){byId("personStatus").textContent=error.message;}};
async function history(){const request=++historyRequest;try{
 const result=await api("salesperson_history",{search:byId("historySearch").value,page:historyPage});if(request!==historyRequest)return;
 const records=result.rows;historyPage=result.page;
 byId("historyPage").textContent="Halaman "+result.page+" / "+result.pages+" · "+result.total+" perubahan · 20 per halaman";
 byId("historyPrev").disabled=result.page<=1;byId("historyNext").disabled=result.page>=result.pages;
 byId("historyRows").replaceChildren();
 records.forEach(record=>{const detail=document.createElement("details");const title=document.createElement("summary");title.textContent=record.created+" · "+record.event_type+" · "+(record.role==="MR"?"TP":record.role||"")+" "+idText(record.person_id)+" · "+record.reason;detail.append(title);
 const metadata=document.createElement("p");metadata.textContent="PC: "+record.source_pc+" · User: "+(record.source_user||"")+" · Periode: "+record.bulan+"/"+record.tahun;detail.append(metadata);
 for(const [label,value] of [["Sebelum",record.before_json],["Sesudah",record.after_json]]){const heading=document.createElement("strong");heading.textContent=label;const pre=document.createElement("pre");pre.textContent=value?JSON.stringify(JSON.parse(value),null,2):"Belum ada";detail.append(heading,pre);}byId("historyRows").append(detail);});
 if(!records.length)byId("historyRows").textContent="Belum ada history pada periode ini.";
}catch(error){byId("historyRows").textContent=error.message;}}
byId("loadHistory").onclick=()=>{historyPage=1;history();};
byId("historyPrev").onclick=()=>{historyPage=Math.max(1,historyPage-1);history();};
byId("historyNext").onclick=()=>{historyPage++;history();};
byId("historySearch").onkeydown=event=>{if(event.key==="Enter"){historyPage=1;history();}};
["structureYear","structureMonth"].forEach(id=>byId(id).onchange=()=>{rows=[];structureVersion=null;historyPage=1;resetPerson();render();byId("historyRows").replaceChildren();byId("historyPage").textContent="";byId("historyPrev").disabled=true;byId("historyNext").disabled=true;byId("structureStatus").textContent="Klik Muat struktur untuk periode yang dipilih.";});
let idPerson = null, idPreview = null, previewRequest = 0;
function invalidateIdPreview() {
  previewRequest++;
  idPreview = null;
  byId("confirmId").hidden = true;
  byId("idRecords").hidden = true;
  byId("idChangeStatus").textContent = "";
}
function selectIdChangePerson(person) {
  invalidateIdPreview();
  idPerson = person;
  byId("previewId").disabled = !person;
  byId("replacementId").value = "";
  byId("changeIdReason").value = "";
  byId("changePersonLabel").textContent = person
    ? person.role + " / " + personLabel(person) : "Belum ada salesperson dipilih.";
}
for (const id of ["replacementId","changeIdReason"]) byId(id).oninput = invalidateIdPreview;
byId("idChangeForm").onsubmit = async event => {
  event.preventDefault();
  invalidateIdPreview();
  const request = previewRequest;
  if (!idPerson) return;
  const data = {role:idPerson.role, person_id:idPerson.person_id, new_id:byId("replacementId").value,
    reason:byId("changeIdReason").value};
  try {
    const result = await api("person_id_preview", data);
    if (request !== previewRequest) return;
    idPreview = {...data, version:result.version};
    byId("idChangeStatus").textContent = result.name + " / ID " + result.old + " → " + result.new +
      ". Direktori dan " + result.records.length + " referensi akan diperbarui.";
    const list = byId("idRecordList");
    list.replaceChildren();
    for (const record of result.records) {
      const li = document.createElement("li");
      li.textContent = record;
      list.append(li);
    }
    byId("idRecords").hidden = !result.records.length;
    byId("confirmId").hidden = false;
  } catch (error) {
    if (request === previewRequest) byId("idChangeStatus").textContent = error.message;
  }
};
byId("confirmId").onclick = async () => {
  if (!idPreview) return;
  const data = idPreview;
  invalidateIdPreview();
  try {
    const result = await api("person_id_confirm", data);
    resetPerson();
    historyPage = 1;
    await load();
    byId("idChangeStatus").textContent = "ID dan history tersimpan." +
      (result.periods.length ? " Untuk memperbarui laporan, proses kembali periode " + result.periods.join(", ") + "." : "");
  } catch (error) { byId("idChangeStatus").textContent = error.message; }
};
load();

byId("exportStructure").onclick = async () => {
  const button = byId("exportStructure");
  const status = byId("structureStatus");
  button.disabled = true;
  status.textContent = "Menyiapkan file struktur…";
  try {
    const result = await api("structure_export");
    const bytes = Uint8Array.from(atob(result.content), char => char.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], {
      type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    }));
    const link = document.createElement("a");
    link.href = url;
    link.download = result.filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    status.textContent = result.filename + " · " + result.rows + " baris." +
      (result.missing.length ? " Area atau Territory kosong untuk TP: " + result.missing.join(", ") : "");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
