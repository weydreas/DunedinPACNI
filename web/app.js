"use strict";
const $=id=>document.getElementById(id);
let csrf="",state={jobs:[],reports:[]},folder=null,studyId=null,choices=[],currentReport=null,uploading=false,selectedJob="",modelOutputId="";
const uuid=()=>crypto.randomUUID().replaceAll("-","");
const validId=s=>typeof s==="string"&&/^[0-9a-f]{32}$/.test(s);
const methodNames={native:"Native FreeSurfer",synthsr:"SynthSR v2",supersynth:"SuperSynth",clinical:"Recon-all-clinical"};
const metricNames={mean_cortical_thickness_mm:"Средняя толщина коры, мм",cortical_area_mm2:"Площадь коры, мм²",cortical_gray_mm3:"Корковое серое вещество, мм³",cerebral_white_mm3:"Белое вещество, мм³",subcortical_gray_mm3:"Подкорковое серое вещество, мм³",total_gray_mm3:"Серое вещество, мм³",etiv_mm3:"eTIV, мм³",surface_holes:"Дефекты поверхности",mask_mm3:"Объём маски, мм³",mask_to_etiv:"MaskVol / eTIV",hippocampi_mm3:"Гиппокампы, мм³",lateral_ventricles_mm3:"Боковые желудочки, мм³",caudate_mm3:"Хвостатые ядра, мм³",putamen_mm3:"Скорлупа, мм³"};
const fmt=v=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("ru-RU",{maximumFractionDigits:6}):"—";
function node(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=String(text);return n;}
function clear(id){$(id).replaceChildren();}
function error(e){$("error").textContent=e.message||String(e);}
function safe(fn){return async(...args)=>{try{$("error").textContent="";await fn(...args);}catch(e){error(e);}};}
async function api(path,body){
  const init=body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf},body:JSON.stringify(body)};
  const r=await fetch(path,{...init,cache:"no-store"});
  const data=await r.json();if(!r.ok)throw Error(data.error||"Ошибка сервера");return data;
}
function tab(name){
  for(const n of ["local","reports","models"]){$(n).hidden=n!==name;}
  for(const b of document.querySelectorAll("[data-tab]")) b.classList.toggle("selected",b.dataset.tab===name);
}
for(const b of document.querySelectorAll("[data-tab]")) b.addEventListener("click",()=>tab(b.dataset.tab));
function enabled(){
  $("run").disabled=Boolean(state.active||state.interrupted||uploading||!folder||!studyId||!$("exam").value||!$("contrast").value||!$("series").value||!$("consent").checked);
  for(const b of document.querySelectorAll("[data-model]"))b.disabled=Boolean(state.active||state.interrupted||uploading);
  const j=state.jobs.find(x=>x.id===$("jobs").value);
  $("discard").disabled=!j||j.state==="running"||uploading;
  $("remove").disabled=!currentReport||state.active===currentReport.id;
  $("save").disabled=!currentReport||!folder||studyId!==currentReport.study_id;
}
for(const id of ["exam","contrast","series","consent","method"])$(id).addEventListener("change",enabled);
async function privateDir(){if(!folder)throw Error("Подключите локальную папку.");return folder.getDirectoryHandle("DunedinPACNI",{create:true});}
async function writeFile(dir,name,text){
  const h=await dir.getFileHandle(name,{create:true});
  const w=await h.createWritable();try{await w.write(text);await w.close();}catch(e){await w.abort().catch(()=>{});throw e;}
  if(await (await h.getFile()).text()!==text)throw Error("Проверка сохранённого файла не прошла");
}
async function localIndex(){
  clear("localReports");if(!folder)return;
  let dir;
  try{dir=await folder.getDirectoryHandle("DunedinPACNI");}catch(e){if(e.name==="NotFoundError")return;throw e;}
  for await(const [name,h] of dir.entries()){
    if(h.kind!=="file"||!/^report-[0-9a-f]{32}\.json$/.test(name))continue;
    try{const r=JSON.parse(await (await h.getFile()).text());if(!validId(r.id)||r.study_id!==studyId)continue;
      const b=node("button",r.exam_date+" · "+(methodNames[r.method]||r.method)+" · PACNI "+fmt(r.pacni));b.addEventListener("click",()=>{showReport(r,false);tab("reports");});$("localReports").append(b);
    }catch(e){$("localReports").append(node("p","Не удалось прочитать один локальный отчёт."));}
  }
}
$("pick").addEventListener("click",safe(async()=>{
  if(!window.showDirectoryPicker)throw Error("Нужен Chromium-браузер и безопасный контекст (HTTPS или localhost).");
  const selected=await window.showDirectoryPicker({mode:"readwrite"});
  folder=selected;studyId=null;choices=[];clear("series");
  $("folder").textContent="Подключено: "+folder.name;
  const dir=await privateDir();
  try{
    const h=await dir.getFileHandle("study.json");
    const s=JSON.parse(await (await h.getFile()).text());if(!validId(s.study_id))throw Error("Некорректный локальный study.json");
    studyId=s.study_id;
  }catch(e){if(e.name!=="NotFoundError")throw e;studyId=uuid();await writeFile(dir,"study.json",JSON.stringify({schema:1,study_id:studyId},null,2));}
  let visited=0;
  async function walk(dir,prefix,depth){
    const dicom=[];
    for await(const [name,h] of dir.entries()){
      if(++visited>6000)throw Error("Слишком большая папка. Выберите более узкую папку исследования.");
      if(h.kind==="directory"){
        if(depth<3&&name!=="DunedinPACNI")await walk(h,prefix+name+"/",depth+1);
        continue;
      }
      const lower=name.toLowerCase();
      if(lower.endsWith(".nii")||lower.endsWith(".nii.gz"))choices.push({format:"nifti",extension:lower.endsWith(".gz")?".nii.gz":".nii",handles:[h],label:prefix+name});
      else if(/\.(dcm|ima)$/i.test(name)||!name.includes(".")){
        const f=await h.getFile();
        const bytes=new Uint8Array(await f.slice(128,132).arrayBuffer());
        if(String.fromCharCode(...bytes)==="DICM"||/\.(dcm|ima)$/i.test(name))dicom.push(h);
      }
    }
    if(dicom.length)choices.push({format:"dicom",extension:".dcm",handles:dicom,label:(prefix||"Корневая папка")+" · DICOM ("+dicom.length+" файлов)"});
  }
  await walk(folder,"",0);
  choices.sort((a,b)=>a.label.localeCompare(b.label));
  $("series").add(new Option("Выбрать серию",""));
  choices.forEach((c,i)=>$("series").add(new Option(c.label,String(i))));
  $("sourceInfo").textContent=choices.length?"Найдены серии: "+choices.length:"В этой папке нет NIfTI или DICOM с распознаваемыми именами. Выберите папку конкретной серии.";
  $("consent").checked=false;await localIndex();enabled();
}));
function uploadFile(id,index,file,previous,total){
  return new Promise((resolve,reject)=>{
    const x=new XMLHttpRequest();x.open("PUT","/api/upload/"+id+"/"+index);x.setRequestHeader("Content-Type","application/octet-stream");x.setRequestHeader("X-CSRF-Token",csrf);
    x.upload.onprogress=e=>{if(e.lengthComputable){$("upload").value=100*(previous+e.loaded)/total;$("uploadText").textContent="Передача: "+$("upload").value.toFixed(1)+"%";}};
    x.onload=()=>{if(x.status>=200&&x.status<300)resolve();else{let msg="Ошибка загрузки";try{msg=JSON.parse(x.responseText).error||msg;}catch(_){}reject(Error(msg));}};
    x.onerror=()=>reject(Error("Соединение прервано. Неполную задачу можно удалить."));x.send(file);
  });
}
$("run").addEventListener("click",safe(async()=>{
  if($("run").disabled)return;
  const c=choices[Number($("series").value)];if(!c)throw Error("Серия не выбрана");
  const files=await Promise.all(c.handles.map(h=>h.getFile()));const total=files.reduce((n,f)=>n+f.size,0);
  if(!confirm("Передать "+files.length+" файл(ов), "+(total/1024**2).toFixed(1)+" MiB, на VDS?"))return;
  uploading=true;enabled();$("upload").hidden=false;$("upload").value=0;
  try{
    const job=await api("/api/job",{study_id:studyId,exam_date:$("exam").value,method:$("method").value,contrast:$("contrast").value,format:c.format,extension:c.extension,count:files.length,bytes:total,confirm:true});
    selectedJob=job.id;let previous=0;
    for(let i=0;i<files.length;i++){await uploadFile(job.id,i+1,files[i],previous,total);previous+=files[i].size;}
    await api("/api/start/"+job.id,{});$("uploadText").textContent="Передача завершена. Расчёт запущен на сервере.";
  }finally{uploading=false;await refresh();enabled();}
}));
function table(parent,headers,rows){
  const t=node("table"),h=node("thead"),tr=node("tr");
  for(const x of headers)tr.append(node("th",x));h.append(tr);t.append(h);const b=node("tbody");
  for(const row of rows){const r=node("tr");for(const x of row)r.append(node("td",x));b.append(r);}t.append(b);parent.append(t);
}
function showReport(r,server){
  currentReport=r;currentReport.serverCopy=server;$("detail").hidden=false;
  $("detailTitle").textContent=(methodNames[r.method]||r.method)+" · "+r.exam_date;
  clear("metrics");$("saved").textContent="";
  const p=$("metrics");
  p.append(node("p","Дата обследования: "+r.exam_date+" | Начало расчёта: "+r.started_utc+" | Завершение: "+r.finished_utc));
  p.append(node("h2","DunedinPACNI: "+fmt(r.pacni)));
  p.append(node("p","Статус: "+r.status+" · Структурный QC: "+r.structural_qc+" · Без GWR · Визуальный QC: не выполнен"));
  if(r.reason)p.append(node("p",r.reason));
  const global=r.morphometry?.global||{},d=r.comparison?.global_deltas||{};
  table(p,["Метрика","Значение","Отклонение от оригинала, %"],Object.entries(global).map(([k,v])=>[metricNames[k]||k,fmt(v),fmt(d[k]?.pct)]));
  if(r.comparison){
    p.append(node("p","Контрольная реконструкция: "+r.comparison.reference_id+" · ΔPACNI: "+fmt(r.comparison.delta_pacni)));
    const top=r.comparison.contributions?.slice(0,15)||[];
    if(top.length)table(p,["Признак","Оригинал","Вариант","ΔPACNI"],top.map(x=>[x.feature,fmt(x.native),fmt(x.variant),fmt(x.pacni_delta)]));
    if(r.comparison.groups)table(p,["Группа","Медианное |Δ|, %","Вклад"],Object.entries(r.comparison.groups).map(([k,v])=>[k,fmt(v.median_absolute_pct),fmt(v.signed)]));
  }else if(r.method!=="native")p.append(node("p","Сопоставимого оригинального эталона пока нет."));
  const det=node("details");det.append(node("summary","Региональная морфометрия"));
  table(det,["Регион","Полушарие","Толщина, мм","Площадь, мм²","Объём, мм³"],(r.morphometry?.cortex||[]).map(x=>[x.region,x.hemisphere,fmt(x.thickness_mm),fmt(x.area_mm2),fmt(x.gray_mm3)]));
  table(det,["Структура ASEG","Объём, мм³"],Object.entries(r.morphometry?.aseg_mm3||{}).map(([k,v])=>[k,fmt(v)]));p.append(det);
  p.append(node("p",r.note||"Исследовательский отчёт."));$("remove").hidden=!server;
  $("save").disabled=!folder||studyId!==r.study_id;enabled();
}
async function refresh(){
  state=await api("/api/state");csrf=state.csrf;$("connection").textContent="VDS подключён";
  $("reportCount").textContent=state.reports.length;
  clear("reportList");
  for(const r of state.reports){
    const row=node("div");row.className="report";
    const info=node("div");info.append(node("strong",(methodNames[r.method]||r.method)+" · "+r.exam_date),node("p","Расчёт: "+r.finished_utc+" · PACNI "+fmt(r.pacni)+" · "+r.status));
    const b=node("button","Открыть");b.addEventListener("click",safe(async()=>showReport(await api("/api/report/"+r.id),true)));row.append(info,b);$("reportList").append(row);
  }
  if(!state.reports.length)$("reportList").append(node("p","Серверных отчётов пока нет."));
  const old=selectedJob||$("jobs").value;clear("jobs");$("jobs").add(new Option("Выбрать задачу",""));
  for(const j of state.jobs)$("jobs").add(new Option((methodNames[j.method]||j.action||"Задача")+" · "+j.state+" · "+j.created_utc,j.id));
  $("jobs").value=state.jobs.some(x=>x.id===old)?old:(state.active||state.jobs[0]?.id||"");selectedJob=$("jobs").value;
  $("active").textContent=state.interrupted?"Есть прерванная задача. Проверьте контейнеры, затем удалите её.":state.active?"Активная задача: "+state.active:"Нет активной задачи";
  if(currentReport?.serverCopy&&!state.reports.some(r=>r.id===currentReport.id)){currentReport=null;$("detail").hidden=true;}
  enabled();await jobOutput();
  const model=state.jobs.find(x=>x.kind==="model"&&x.action==="status"&&x.state!=="running");
  if(model&&model.id!==modelOutputId){$("modelOutput").textContent=(await api("/api/output/"+model.id)).output;modelOutputId=model.id;}
  if(!model){$("modelOutput").textContent="Нажмите «Проверить модели».";modelOutputId="";}
}
function modelProgress(output,job){
  if(!job||job.kind!=="model"||!["install-runtime","download-super"].includes(job.action))return null;
  const lines=output.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,"").split(/[\r\n]+/);
  const running=job.state==="running", exited=job.state==="command_exited", bars=[];
  let stage="Ожидание запуска",detail="";
  if(job.action==="install-runtime"){
    const layers=new Map();
    for(const line of lines){
      const m=line.match(/^\s*([0-9a-f]{12,64}):\s*(Pulling fs layer|Waiting|Downloading|Download complete|Extracting|Pull complete|Already exists|Verifying Checksum)\b/i);
      if(!m)continue;
      const rank=/^(Pull complete|Already exists)$/i.test(m[2])?2:/^(Download complete|Extracting)$/i.test(m[2])?1:0;
      layers.set(m[1],Math.max(layers.get(m[1])||0,rank));
    }
    const total=layers.size,downloaded=[...layers.values()].filter(n=>n>=1).length,extracted=[...layers.values()].filter(n=>n>=2).length;
    if(total){
      bars.push({label:`Загружено или есть в кэше: ${downloaded} из ${total} обнаруженных слоёв`,value:downloaded,max:total});
      bars.push({label:`Распаковано или есть в кэше: ${extracted} из ${total} обнаруженных слоёв`,value:extracted,max:total});
      detail="Шкалы по количеству слоёв, не по байтам. Размеры слоёв различаются; скорость и ETA Docker не сообщил.";
      stage=downloaded<total?"Скачивание образа / распаковка":extracted<total?"Распаковка образа":"Проверка образа / компонентов";
    }else if(running)bars.push({label:"Подготовка образа (объём пока неизвестен)"});
    if(lines.some(l=>/Runtime probe.*:\s*\(True,\s*True\)/.test(l)))stage=exited?"FreeSurfer 8.2: компоненты найдены; inference не проверен":"Компоненты найдены; ожидаем завершения задачи";
    else if(exited)stage="Команда завершена; наличие всех компонентов не подтверждено. Проверьте диагностику.";
  }else{
    let meter=null;
    const size=/^\d+(?:\.\d+)?[kMGTPE]?$/i;
    for(const line of lines){
      const p=line.trim().split(/\s+/);
      if(p.length===12&&[0,2,4].every(i=>/^\d{1,3}$/.test(p[i])&&Number(p[i])<=100)&&[1,3,5,6,7,11].every(i=>size.test(p[i]))&&[8,9,10].every(i=>/^(?:\d+:\d{2}:\d{2}|--:--:--)$/.test(p[i])))meter=p;
    }
    if(meter){
      const known=Number(meter[1])>0||/[kMGTPE]$/i.test(meter[1]);
      const value=Number(meter[2]);
      bars.push(known?{label:`Передача: ${value}%`,value,max:100}:{label:"Передача: полный размер неизвестен"});
      detail=`Получено за эту передачу: ${meter[3]}; текущая скорость: ${meter[11]} Б/с (суффиксы curl k/M/G); прошло: ${meter[9]}.`;
      if(known&&meter[10]!=="--:--:--")detail+=` Осталось по оценке curl: ${meter[10]}.`;
      stage=value===100&&known?"Проверка целостности весов":"Загрузка весов";
      if(meter[3]==="0"&&meter[11]==="0")stage="Соединение / ожидание данных: 0 байт";
    }else if(running)bars.push({label:"Подключение / ожидание данных"});
    const verified=lines.some(l=>/^SuperSynth local SHA-256:\s*[0-9a-f]{64}\s*$/i.test(l)||l.includes("SuperSynth cached weights already match recorded SHA-256."));
    if(exited)stage=verified?"Веса SuperSynth зарегистрированы; inference не проверен":"Команда завершена; проверьте наличие весов.";
  }
  if(!running&&!exited)stage=job.state==="failed"?"Ошибка установки / загрузки. Откройте диагностику.":"Задача остановлена: "+job.state;
  if(!running)for(let i=bars.length-1;i>=0;i--)if(bars[i].value===undefined)bars.splice(i,1);
  return {bars,stage,detail};
}
function renderModelProgress(output,job){
  const progress=modelProgress(output,job);
  if(!progress)return false;
  clear("bars");
  for(const bar of progress.bars){
    const wrap=node("div"),p=node("progress");
    const label=node("label",bar.label);
    p.setAttribute("aria-label",bar.label);
    if(bar.value!==undefined){p.max=bar.max;p.value=bar.value;}
    wrap.append(label,p);$("bars").append(wrap);
  }
  if(progress.detail){const p=node("p",progress.detail);p.className="muted";$("bars").append(p);}
  $("stage").textContent=progress.stage;
  return true;
}
function progressBars(output){
  clear("bars");
  const lines=output.split("\n");const marker=lines.findLastIndex(x=>x.includes("=== FreeSurfer progress"));
  const last=marker>=0?lines.slice(marker):[];
  for(const l of last){
    const m=l.match(/^(.+?)\s+\[[#-]+\]\s+([\d.]+)%/);
    if(m){const wrap=node("div");wrap.append(node("label",m[1]+" "+m[2]+"%"));const p=node("progress");p.max=100;p.value=Number(m[2]);wrap.append(p);$("bars").append(wrap);}
  }
  const stage=last.find(x=>x.startsWith("Last stage:"));const eta=last.find(x=>x.startsWith("Estimated remaining:"));
  $("stage").textContent=[stage,eta].filter(Boolean).join(" · ")||lines.filter(Boolean).slice(-1)[0]||"";
}
async function jobOutput(){
  if(!selectedJob){clear("bars");$("output").textContent="";$("stage").textContent="";return;}
  const j=state.jobs.find(x=>x.id===selectedJob);
  const data=await api("/api/output/"+selectedJob);$("output").textContent=data.output;
  if(!renderModelProgress(data.output,j))progressBars(data.output);if(j&&["complete","pacni_blocked"].includes(j.state))$("stage").textContent="Расчёт завершён: "+j.state+". Откройте вкладку отчётов."+(j.scratch_removed===false?" Временные файлы ещё не удалены; проверьте задачу.":"");
}
$("jobs").addEventListener("change",safe(async()=>{selectedJob=$("jobs").value;enabled();await jobOutput();}));
$("save").addEventListener("click",safe(async()=>{
  if(!currentReport||!folder||currentReport.study_id!==studyId)throw Error("Подключите исходную папку этого исследования.");
  const dir=await privateDir();const report={...currentReport};delete report.serverCopy;
  const name="report-"+report.id+".json";const text=JSON.stringify(report,null,2);
  try{const h=await dir.getFileHandle(name);if(await(await h.getFile()).text()!==text)throw Error("Локальная версия уже есть и отличается; скачайте новую отдельно.");}
  catch(e){if(e.name!=="NotFoundError")throw e;await writeFile(dir,name,text);}
  $("saved").textContent="Сохранено и проверено: DunedinPACNI/"+name;await localIndex();
}));
$("download").addEventListener("click",()=>{if(!currentReport)return;const r={...currentReport};delete r.serverCopy;const url=URL.createObjectURL(new Blob([JSON.stringify(r,null,2)],{type:"application/json"}));const a=node("a");a.href=url;a.download="report-"+r.id+".json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
async function remove(id){if(prompt("Удалить серверную копию и временные файлы? Введите DELETE")!=="DELETE")return;await api("/api/delete/"+id,{confirm:"DELETE"});await refresh();}
$("remove").addEventListener("click",safe(async()=>{if(currentReport?.serverCopy)await remove(currentReport.id);}));
$("discard").addEventListener("click",safe(async()=>{if(selectedJob)await remove(selectedJob);}));
for(const b of document.querySelectorAll("[data-model]"))b.addEventListener("click",safe(async()=>{
  const action=b.dataset.model;
  if(action.startsWith("delete-")){if(prompt("Удалить только выбранные веса/образ? Введите DELETE")!=="DELETE")return;}
  else if(action!=="status"&&!confirm("Запустить "+action+" на VDS? Убедитесь в наличии диска и RAM."))return;
  const j=await api("/api/model",{action,confirm:true});selectedJob=j.id;await refresh();
}));
if(!window.showDirectoryPicker){$("pick").disabled=true;$("compat").textContent="Доступ к локальному диску требует поддерживаемого Chromium и HTTPS/localhost.";}
(async function poll(){try{if(!uploading)await refresh();}catch(e){$("connection").textContent="Нет связи с VDS";error(e);}setTimeout(poll,5000);})();
