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
 const response=await fetch("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Local-Token":document.querySelector('meta[name="local-token"]').content},body:JSON.stringify({year:Number(byId("structureYear").value),month:Number(byId("structureMonth").value),...data})});
 const result=await response.json();if(!response.ok)throw Error(result.error);return result;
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
function resetPerson(){personVersion=null;byId("personId").value="";byId("personId").readOnly=false;byId("personName").value="";byId("personReason").value="";}
async function searchPeople(){const sequence=++personQuery;try{
 const found=await api("salesperson_search",{role:byId("personRole").value,search:byId("personSearch").value});if(sequence!==personQuery)return;
 byId("personResults").replaceChildren();found.forEach(person=>{const button=document.createElement("button");button.type="button";button.className="item quiet";button.textContent=personLabel(person);button.onclick=()=>{personVersion=person.version;byId("personId").value=idText(person.person_id);byId("personId").readOnly=true;byId("personName").value=person.person_name;byId("personReason").value="";};byId("personResults").append(button);});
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
load();
