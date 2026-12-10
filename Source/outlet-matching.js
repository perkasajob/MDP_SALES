// Corrections use shared data, not the queue of unmatched outlets.
const element=id=>document.getElementById(id);
const idText=value=>String(value??"").replace(/\.0+$/,"");
let selectedMapping=null,selectedReplacement=null,mappingRequest=0,candidateRequest=0;
function error(message){element("editorError").textContent=message||"";}
async function api(action,data={}){
 const response=await fetch("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Local-Token":document.querySelector('meta[name="local-token"]').content},body:JSON.stringify(data)});
 const result=await response.json();if(!response.ok)throw Error(result.error||"Permintaan gagal.");return result;
}
function item(parent,title,detail,onClick){
 const node=document.createElement("button");node.type="button";node.className="item quiet";
 const heading=document.createElement("strong");heading.textContent=title;
 const description=document.createElement("small");description.textContent=detail;
 node.append(heading,description);node.onclick=()=>{for(const child of parent.children)child.classList.remove("selected");node.classList.add("selected");onClick();};parent.append(node);
}
function saveEnabled(){element("editorSave").disabled=!(selectedMapping&&selectedReplacement&&element("editorReason").value.trim()&&idText(selectedMapping.id)!==idText(selectedReplacement.outid));}
async function searchMappings(){
 const request=++mappingRequest;++candidateRequest;selectedMapping=null;selectedReplacement=null;saveEnabled();
 element("replacementFind").disabled=true;element("editorCurrent").textContent="Belum ada mapping dipilih.";element("editorReplacement").textContent="Belum ada outlet pengganti dipilih.";element("replacementRows").replaceChildren();
 try{error("");const result=await api("outlet_editor_search",{search:element("editorSearch").value,company:element("editorCompany").value});if(request!==mappingRequest)return;
 element("editorMappings").replaceChildren();element("editorCount").textContent=result.rows.length+" mapping"+(result.more?" ditampilkan. Persempit pencarian untuk hasil lainnya.":" ditemukan.");
 result.rows.forEach(row=>item(element("editorMappings"),row.nama||"Tanpa nama sumber","Kode "+row.kode+" · COMID "+idText(row.comid)+" · DISID "+idText(row.disid)+" → "+idText(row.id)+" · "+(row.current_name||"Outlet master tidak ditemukan"),()=>selectMapping(row)));
 }catch(problem){error(problem.message);}
}
function selectMapping(row){
 ++candidateRequest;selectedMapping=row;selectedReplacement=null;element("replacementRows").replaceChildren();element("replacementSearch").value="";element("editorReason").value="";
 element("editorCurrent").textContent="Sumber: "+row.nama+" · "+row.kode+" · "+(row.keterangan||"")+"\nSaat ini: "+idText(row.id)+" · "+(row.current_name||"Tidak ditemukan")+" · "+(row.current_address||"");
 element("editorReplacement").textContent="Pilih outlet pengganti.";element("replacementFind").disabled=false;saveEnabled();
}
async function searchReplacements(){
 if(!selectedMapping)return;const request=++candidateRequest;const source=selectedMapping;
 try{error("");const result=await api("outlet_editor_candidates",{company:idText(source.comid),search:element("replacementSearch").value});if(request!==candidateRequest||source!==selectedMapping)return;
 selectedReplacement=null;saveEnabled();element("replacementRows").replaceChildren();
 result.rows.forEach(row=>item(element("replacementRows"),row.nama+" · "+idText(row.outid),(row.alamat_ktr||"")+" · "+(row.kabupaten||"")+" · "+(row.kodepos||""),()=>{selectedReplacement=row;element("editorReplacement").textContent="Pengganti: "+row.nama+" · "+idText(row.outid)+" · "+(row.alamat_ktr||"");saveEnabled();}));
 if(!result.rows.length)element("replacementRows").textContent="Tidak ada outlet yang cocok di perusahaan ini.";
 if(result.more)element("replacementRows").append(document.createTextNode("Persempit pencarian untuk hasil lainnya."));
 }catch(problem){error(problem.message);}
}
async function saveCorrection(){
 if(!selectedMapping||!selectedReplacement)return;element("editorSave").disabled=true;
 try{error("");const result=await api("outlet_editor_save",{mapping_row:idText(selectedMapping._pj_row),version:selectedMapping.version,new_outid:idText(selectedReplacement.outid),reason:element("editorReason").value});
 element("editorStatus").textContent=result.message+(result.warning?" "+result.warning:"");await searchMappings();
 }catch(problem){error(problem.message);saveEnabled();}
}
element("editorFind").onclick=searchMappings;element("replacementFind").onclick=searchReplacements;element("editorSave").onclick=saveCorrection;element("editorReason").oninput=saveEnabled;
element("editorCompany").onchange=searchMappings;
element("editorSearch").onkeydown=event=>{if(event.key==="Enter")searchMappings();};element("replacementSearch").onkeydown=event=>{if(event.key==="Enter")searchReplacements();};
(async()=>{try{const rows=await api("outlet_editor_companies");rows.forEach(row=>{const option=document.createElement("option");option.value=idText(row.comid);option.textContent=option.value+" · "+row.nama_comid;element("editorCompany").append(option);});}catch(problem){error(problem.message);}})();
