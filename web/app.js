"use strict";
const $=id=>document.getElementById(id);
let csrf="",state={jobs:[],reports:[]},folder=null,studyId=null,choices=[],currentReport=null,uploading=false,selectedJob="",modelOutputId="";
let scanning=false,catalogBusy=false,catalog=null,catalogDate=null,catalogSaved=false,catalogListReady=false,exporting=false,renderedArtifacts="",renderedSources="",pendingFolder=null;
let comparisonReport=null,reportRequest=0;
let sourceConnectionIssue=null;
let modelInventory=null;
let libraryRoot=null,libraryScan=null,activeNewGroup=null,libraryBatchBusy=false;
const linkedFolders=new Map(),registeredNodes=new Map(),newGroupNodes=new Map();
const uuid=()=>crypto.randomUUID().replaceAll("-","");
const validId=s=>typeof s==="string"&&/^[0-9a-f]{32}$/.test(s);
const methodNames={native:"Native FreeSurfer",synthsr:"SynthSR v2",supersynth:"SuperSynth",supersynth_isolated:"SuperSynth Standalone",clinical:"Recon-all-clinical · FS 8.2",clinical_fs74:"Recon-all-clinical · FS 7.4.1"};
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
const viewerTabs=new Map();
let activeTab="local";
function tab(name){
  activeTab=name;
  for(const n of ["local","reports","models","help"]){$(n).hidden=n!==name;}
  for(const [id,v] of viewerTabs)v.panel.hidden=id!==name;
  for(const b of document.querySelectorAll("[data-tab]")) b.classList.toggle("selected",b.dataset.tab===name);
}
function closeViewer(id){
  const v=viewerTabs.get(id);if(!v)return;
  v.controller.abort();v.panel.remove();v.header.remove();viewerTabs.delete(id);
  if(activeTab===id)tab("local");
}
async function openViewer(r){
  const id=r.variant?r.id+"-"+r.variant:r.id;
  if(viewerTabs.has(id)){tab(id);return;}
  if(viewerTabs.size>=4)throw Error("Закройте одну из четырёх вкладок просмотра.");
  const header=node("span");header.className="viewer-tab";
  const short=r.original?"Оригинал "+r.original.series_id.slice(0,8):r.id.slice(0,8)+(r.variant?" "+r.variant:"");
  const select=node("button",short);select.type="button";select.dataset.tab=id;select.title=id;select.addEventListener("click",()=>tab(id));
  const close=node("button","×");close.type="button";close.className="viewer-close";close.setAttribute("aria-label","Закрыть "+id.slice(0,8));close.addEventListener("click",()=>closeViewer(id));
  header.append(select,close);$("brainNav").append(header);
  const panel=node("section");panel.className="brain-viewer";
  const heading=node("div");heading.className="section-heading viewer-heading";
  const titleText=r.original?short:(methodNames[r.method]||r.method)+" · "+short;
  const title=node("h2",titleText);
  const badge=node("span",r.original?"Измеренное МРТ":"Синтетическое МРТ");badge.className=r.original?"measured-tag":"synthetic-tag";
  const help=node("details");help.className="viewer-help";
  const trigger=node("summary","i");trigger.className="info-trigger";trigger.setAttribute("aria-label","Информация о просмотре МРТ");
  const helpPanel=node("div");helpPanel.className="info-panel";
  helpPanel.append(node("p",r.original?"Измеренное МРТ: конвертация формата без нейросети.":"Синтетическое МРТ: реконструированное, а не измеренное изображение."),node("p","Исследовательский просмотр, не диагностический инструмент. При подтверждённой почти осевой ориентации NIfTI: аксиальная и корональная плоскости — R слева, L справа; сагиттальная — A слева, P справа. S — верх, I — низ. При неизвестной или косой ориентации используются I/J/K без анатомических меток. Без регистрации томов и диагностического QC."));
  help.append(trigger,helpPanel);heading.append(title,badge,help);panel.append(heading);
  const body=node("div");body.append(node("p","Загрузка и проверка NIfTI…"));panel.append(body);$("viewerHost").append(panel);
  const controller=new AbortController(),v={header,panel,controller};viewerTabs.set(id,v);tab(id);
  try{
    const blob=r.original?await fetchSourceView(r.original,controller.signal):await fetchReconstruction(r,controller.signal);
    const volume=await BrainViewer.decodeGzip(blob,controller.signal);
    if(viewerTabs.get(id)!==v)return;
    title.textContent=titleText+" ("+BrainViewer.geometryText(volume)+")";
    body.replaceChildren();BrainViewer.mount(body,volume);
  }catch(e){
    if(viewerTabs.get(id)!==v)return;
    body.replaceChildren(node("p","Не удалось открыть том: "+(e.message||String(e))));
    const retry=node("button","Повторить");retry.type="button";retry.addEventListener("click",safe(()=>{closeViewer(id);return openViewer(r);}));body.append(retry);
  }
}
for(const b of document.querySelectorAll("[data-tab]")) b.addEventListener("click",()=>tab(b.dataset.tab));
function enabled(){
  $("pick").disabled=!window.showDirectoryPicker||scanning||uploading||catalogBusy||exporting||libraryBatchBusy;
  $("localizeData").disabled=$("pick").disabled;
  $("catalogSelect").disabled=scanning||uploading||catalogBusy||libraryBatchBusy;
  $("catalogReconnect").hidden=Boolean(folder)||!catalog||!catalogSaved;
  $("catalogReconnect").disabled=!window.showDirectoryPicker||scanning||uploading||catalogBusy||libraryBatchBusy;
  const issue=sourceConnectionIssue?.study_id===studyId?sourceConnectionIssue:null;
  const reconnectLabel=issue?.recovery?"Восстановить привязку исследования":pendingFolder?"Разрешить доступ к оригиналам":"Найти исходные файлы";
  $("catalogReconnect").textContent=reconnectLabel;
  $("series").disabled=scanning||uploading||catalogBusy;
  for(const id of ["exam","contrast","method","consent"])$(id).disabled=scanning||uploading;
  $("save").disabled=scanning||uploading||catalogBusy||exporting||!currentReport||!folder||studyId!==currentReport.study_id;
  const legacy=state.legacy_fs82_enabled===true;
  for(const opt of document.querySelectorAll("#method option[data-fs82]")){opt.disabled=!legacy;opt.hidden=!legacy;}
  if(!legacy&&["supersynth","clinical"].includes($("method").value)){
    $("method").value=$("method").value==="clinical"?"clinical_fs74":"supersynth_isolated";$("consent").checked=false;
  }
  const methods=[$("method").value,$("batchMethod2").value,$("batchMethod3").value].filter(Boolean);
  const batchable=["native","synthsr","supersynth_isolated","clinical_fs74"];
  const queued=state.jobs.some(j=>j.state==="queued");
  const batch=methods.length>1;
  const validBatch=!batch||(methods.every(m=>batchable.includes(m))&&new Set(methods).size===methods.length&&catalogSaved&&(!methods.includes("clinical_fs74")||!$("flairRefine").checked));
  const planLocked=scanning||uploading||catalogBusy||libraryBatchBusy||!!state.active||queued||state.interrupted;
  for(const n of [2,3]){
    $("batchRow"+n).hidden=!$("batchMethod"+n).value;
    $("batchMethod"+n).disabled=planLocked;$("batchRemove"+n).disabled=planLocked;
  }
  $("batchAdd").disabled=planLocked||!batchable.includes(methods[0])||methods.length>=3||!validBatch;
  $("batchAdd").hidden=!batchable.includes(methods[0])&&!batch;
  const retainable=methods.some(m=>["supersynth","supersynth_isolated","synthsr","clinical","clinical_fs74"].includes(m));
  $("retain").disabled=!retainable||scanning||uploading||catalogBusy;
  if(!retainable)$("retain").checked=false;
  const clinical=["clinical","clinical_fs74"].includes($("method").value);
  const hasClinical=methods.some(m=>["clinical","clinical_fs74"].includes(m));
  $("retainClinicalWork").disabled=!hasClinical||scanning||uploading||catalogBusy;
  $("retainClinicalWorkLabel").hidden=!hasClinical;
  if(!hasClinical)$("retainClinicalWork").checked=false;
  const artifact=currentReport?.serverCopy&&currentReport.reconstruction?.available===true;
  $("saveReconstruction").hidden=!artifact;
  $("saveReconstruction").disabled=!artifact||!folder||studyId!==currentReport?.study_id||scanning||uploading||catalogBusy||exporting;
  $("deleteReconstruction").hidden=!artifact;
  $("deleteReconstruction").disabled=!artifact||scanning||uploading||catalogBusy||exporting;
  $("catalogSave").disabled=!folder||!catalog||scanning||uploading||catalogBusy||libraryBatchBusy||catalogSaved||!catalog.series.length;
  $("catalogReindex").disabled=$("pick").disabled;
  $("catalogDelete").disabled=!catalog||!catalogSaved||scanning||uploading||catalogBusy||libraryBatchBusy;
  const chosen=$("series").value===""?null:choices[Number($("series").value)],stored=sourceFor(chosen);
  $("retainSource").disabled=!catalogSaved||!folder||!!stored||scanning||uploading||catalogBusy;
  if($("retainSource").disabled)$("retainSource").checked=false;
  const eligible=flairCandidates(chosen),oldFlair=$("flairSeries").value;
  const options=[new Option("Выбрать 3D FLAIR",""),...eligible.map(c=>{const o=new Option(c.label+" · "+c.voxel_mm.join(" × ")+" мм",c.series_id);o.disabled=!sourceFor(c)&&!c.handles?.length;return o;})];
  const optionKey=o=>JSON.stringify([o.value,o.label,!!o.disabled]);
  if(Array.from($("flairSeries").options).map(optionKey).join("|")!==options.map(optionKey).join("|")){
    clear("flairSeries");for(const o of options)$("flairSeries").add(o);
    $("flairSeries").value=eligible.some(c=>c.series_id===oldFlair)?oldFlair:"";
  }
  const paired=eligible.find(c=>c.series_id===$("flairSeries").value);
  const supported=!!chosen?.selectable&&chosen.contrast==="T1"&&$("contrast").value==="T1"&&catalogSaved&&!clinical&&catalog?.homogeneity!=="mixed";
  $("flairRefine").disabled=!supported||scanning||uploading||catalogBusy;
  if(!supported){if($("flairRefine").checked)$("consent").checked=false;$("flairRefine").checked=false;$("flairSeries").value="";}
  $("flairSeriesLabel").hidden=!$("flairRefine").checked;
  $("flairSeries").disabled=!$("flairRefine").checked||scanning||uploading||catalogBusy;
  $("flairStatus").textContent=clinical?"Clinical: уточнение 3D FLAIR пока не поддерживается; доступна морфометрия без PACNI.":!supported?"Для PACNI зарегистрируйте каталог и выберите измеренное T1.":!eligible.length?"Подходящий измеренный 3D FLAIR той же даты (до 1,5 мм) не найден.":$("flairRefine").checked?"Подтвердите, что T1 и FLAIR относятся к одному человеку и одному обследованию.":"Без уточнения доступна только морфометрия.";
  $("retainStats").disabled=!chosen?.selectable||$("flairRefine").checked||scanning||uploading||catalogBusy;
  if($("retainStats").disabled)$("retainStats").checked=false;
  const nativeOK=!!chosen?.selectable&&chosen.contrast==="T1"&&chosen.acquisition==="3D"&&Array.isArray(chosen.voxel_mm)&&chosen.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)&&(chosen.thickness_mm||0)<=1.5;
  const batchProblems=[
    [batch&&(!methods.every(m=>batchable.includes(m))||new Set(methods).size!==methods.length),"Выберите разные методы из поддерживаемого плана."],
    [batch&&!catalogSaved,"Зарегистрируйте каталог перед последовательным экспериментом."],
    [batch&&(!["T1","T2","FLAIR"].includes(chosen?.contrast)||chosen?.synthetic),"Для очереди нужна измеренная серия T1, T2 или FLAIR."],
    [batch&&chosen?.contrast!==$("contrast").value,"Тип сигнала не совпадает с зарегистрированной серией."],
    [batch&&chosen?.exam_date!==$("exam").value,"Дата не совпадает с зарегистрированной серией."],
    [batch&&catalog?.homogeneity==="mixed","Выберите серию из однородного обследования."],
    [methods.includes("native")&&!nativeOK,"Обычный Recon-all требует измеренное 3D T1 до 1,5 мм. Для FLAIR/T2 выберите Clinical, SynthSR или SuperSynth."],
    [batch&&methods.includes("clinical_fs74")&&$("flairRefine").checked,"Clinical требует отдельного уточнения FLAIR после реконструкции."]
  ].filter(([blocked])=>Boolean(blocked)).map(([,message])=>message);
  const batchOK=batchProblems.length===0&&validBatch;
  $("batchHint").textContent=batch?(!batchOK?"Для серии нужны разные методы, зарегистрированный измеренный T1, T2 или FLAIR одной даты; Recon-all требует измеренное 3D T1 до 1,5 мм.":$("flairRefine").checked?"Одна пара входных серий и общая настройка FLAIR; методы выполняются последовательно.":"Одна исходная серия выбранного контраста; методы выполняются последовательно. Уточнение измеренным 3D FLAIR и PACNI запускаются отдельно."):"Добавьте ещё метод для последовательного эксперимента.";
  $("run").textContent=batch?"Запустить серию ("+methods.length+") · "+($("flairRefine").checked?"PACNI":"без PACNI"):$("flairRefine").checked?"Рассчитать DunedinPACNI":"Реконструкция и морфометрия (без PACNI)";
  $("queueResume").hidden=!queued||!!state.active||!!state.interrupted;
  $("queueResume").disabled=planLocked&&(!queued||!!state.active||!!state.interrupted||uploading||catalogBusy||scanning);
  // One source of truth for both the disabled state and the operator's explanation.
  const sourceMissing=!stored&&!chosen?.handles?.length;
  const blockers=[
    [!batchOK,batchProblems.join(" ")||"Проверьте план экспериментов."],
    [queued,"На VDS есть ожидающие задачи. Проверьте очередь; при необходимости возобновите её."],
    [state.active,"На VDS уже выполняется или загружается задача."],
    [state.interrupted,"Есть прерванная задача. Проверьте вычисления на VDS и устраните блокировку."],
    [scanning||catalogBusy||libraryBatchBusy||uploading,"Выполняется сканирование, индексация или передача."],
    [!chosen?.selectable||!$("series").value,"Выберите допустимую исходную серию."],
    [!studyId||!$("exam").value||!$("contrast").value,"Подтвердите обследование, дату и тип сигнала."],
    [sourceMissing,chosen?"Нет доступных файлов выбранной серии: оригинал не сохранён на VDS, локальные файлы не подключены.":"Нет выбранного источника."],
    [$("flairRefine").checked&&(!paired||(!sourceFor(paired)&&!paired.handles?.length)),"Для запрошенного уточнения нужен доступный измеренный 3D FLAIR."],
    [!$("consent").checked,"Подтвердите согласие на обработку."]
  ].filter(([blocked])=>Boolean(blocked)).map(([,message])=>message);
  $("run").disabled=blockers.length>0;
  $("runStatus").textContent=blockers.length?"Запуск недоступен: "+blockers.join(" "):"Готово к запуску · "+(stored?"оригинал на VDS":chosen.handles.length+" локальных файлов");
  if(chosen?.identity_binding||stored?.identity_binding)$("runStatus").textContent+=" · привязка подтверждена оператором по локальной карте (старый ключ не проверен).";
  $("runStatus").className=blockers.length?"run-blocked":"run-ready";
  if(sourceMissing&&!folder&&issue)$("runStatus").textContent+=" "+issue.message;
  $("runReconnect").hidden=!(catalogSaved&&(chosen||issue)&&sourceMissing&&!folder);
  $("runReconnect").textContent=reconnectLabel;
  $("runReconnect").disabled=$("catalogReconnect").disabled;
  for(const b of document.querySelectorAll("[data-model]")){
    const action=b.dataset?.model;
    const component=b.dataset?.component;
    const item=component&&typeof modelInventory!=="undefined"?modelInventory?.rows?.[component]:null;
    const available=item?.state==="present",partial=item?.state==="partial",invalid=item?.state==="unverified";
    const show=b.dataset?.when==="present"?(available||invalid||partial&&component==="super_weights"):b.dataset?.when==="missing"?(!available&&!invalid):true;
    b.hidden=!show||(action==="delete-fs82-image"&&legacy);
    b.disabled=Boolean(state.active||queued||state.interrupted||uploading||scanning||catalogBusy||!show||(component&&(!item||item.state==="unknown"))||(action==="delete-fs82-image"&&legacy)||(action==="delete-synthsr-image"&&modelInventory?.synth_default===false));
  }
  const j=state.jobs.find(x=>x.id===$("jobs").value);
  $("discard").disabled=!j||j.state==="running"||uploading||catalogBusy||exporting;
  $("remove").disabled=!currentReport||state.active===currentReport.id||catalogBusy||exporting;
}
for(const id of ["exam","contrast","series","consent","method"])$(id).addEventListener("change",enabled);
for(const id of ["flairRefine","flairSeries","exam","contrast"])$(id).addEventListener("change",()=>{$("consent").checked=false;enabled();});
for(const id of ["batchMethod2","batchMethod3"])$(id).addEventListener("change",enabled);
$("batchAdd").addEventListener("click",()=>{
  if($("batchAdd").disabled)return;
  const methods=[$("method").value,$("batchMethod2").value,$("batchMethod3").value];
  const chosen=$("series").value===""?null:choices[Number($("series").value)];
  const candidates=["synthsr","supersynth_isolated","clinical_fs74",...(chosen?.contrast==="T1"&&chosen.acquisition==="3D"&&Array.isArray(chosen.voxel_mm)&&chosen.voxel_mm.length===3&&chosen.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)&&(chosen.thickness_mm||0)<=1.5?["native"]:[])];
  const next=candidates.find(m=>!methods.includes(m));
  if(!next)return;
  $(!$("batchMethod2").value?"batchMethod2":"batchMethod3").value=next;
  enabled();
});
for(const n of [2,3])$("batchRemove"+n).addEventListener("click",()=>{
  if($("batchRemove"+n).disabled)return;
  if(n===2)$("batchMethod2").value=$("batchMethod3").value;
  $("batchMethod3").value="";enabled();
});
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
const inventoryReasons={metadata_missing:"Недостаточно метаданных",unsupported_dicom:"Неподдерживаемый тип DICOM (например multi-frame/derived)",heterogeneous:"Неоднородная серия или повторяющиеся экземпляры",geometry_missing:"Геометрия не подтверждена",duplicate_or_gap:"Повторяющиеся срезы / неравномерный шаг",coverage_or_dimensions:"Недостаточный объём или неподдерживаемые размеры",non_anatomical:"Не анатомическая серия для этого конвейера",high_resolution:"Высокое разрешение T1; восстановление по геометрии не требуется",resolution_or_contrast:"Рекомендуется восстановление T1 через SuperSynth",manual_review:"Требуется ручная проверка контраста / происхождения",derived_source:"Метаданные указывают на производное изображение",unreadable:"Не удалось разобрать заголовок",mixed_study:"Папка содержит разные исследования / даты",incomplete_group:"В папке серии есть нераспознанные DICOM",upload_limit:"Превышен лимит передачи (2 ГиБ / 3000 файлов)"};
const inventoryQuality={native_candidate:"Высокое разрешение",restoration_candidate:"Требуется восстановление",unknown:"Не подтверждено"};
const agentLabels={documented:"С контрастом",absent:"Без контраста",unknown:"Без отметки о контрасте"};
const seriesData=c=>({series_id:c.series_id,format:c.format,count:c.handles.length,exam_date:c.exam_date,contrast:c.contrast,agent:c.agent,acquisition:c.acquisition,shape:c.shape,voxel_mm:c.voxel_mm,thickness_mm:c.thickness_mm,quality:c.quality,recommendation:c.recommendation,reason:c.reason,selectable:c.selectable,...(c.synthetic?{synthetic:true}:{}),...(c.header_details?{header_details:c.header_details}:{}),...(Number.isSafeInteger(c.size)&&c.size>0?{size_bytes:c.size}:{})});
function selectSeries(){
  const c=$( "series").value===""?null:choices[Number($("series").value)];
  $("exam").value=c?.exam_date||catalogDate||"";
  $("contrast").value=c&&c.contrast!=="unknown"?c.contrast:"";
  $("method").value=c?.recommendation==="supersynth"?"supersynth_isolated":c?.recommendation||"supersynth_isolated";
  $("batchMethod2").value="";$("batchMethod3").value="";
  $("selectionInfo").textContent=c?[
    inventoryReasons[c.reason],c.exam_date?"Дата из заголовка / sidecar":catalogDate?"Дата предложена по метаданным исследования; подтвердите": "Дата не определена; укажите по оригиналу",
    "Контраст: "+agentLabels[c.agent],c.synthetic?"Синтетическая серия: повторный расчёт как оригинала недоступен.":"Сигнал и дату подтвердите; метод можно изменить."
  ].join(" · "):"";
  $("consent").checked=false;$("retain").checked=false;$("retainStats").checked=false;$("retainSource").checked=false;$("retainClinicalWork").checked=false;$("flairRefine").checked=false;$("flairSeries").value="";syncSeriesSelection();enabled();
}
$("series").addEventListener("change",selectSeries);
function sourceFor(c){
  if(!c||!catalog||c.synthetic)return null;
  return (state.sources||[]).find(s=>s.study_id===studyId&&s.catalog_id===catalog.catalog_id&&s.series_id===c.series_id)||null;
}
function flairCandidates(primary){
  if(!catalogSaved||!catalog||catalog.homogeneity==="mixed"||!primary?.selectable||primary.synthetic||primary.contrast!=="T1"||
     !primary.exam_date||primary.exam_date!==$("exam").value||$("contrast").value!=="T1")return [];
  return choices.filter(c=>c.series_id!==primary.series_id&&validId(c.series_id)&&c.selectable&&!c.synthetic&&
    c.contrast==="FLAIR"&&c.acquisition==="3D"&&c.exam_date===primary.exam_date&&Array.isArray(c.voxel_mm)&&
    c.voxel_mm.length===3&&c.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)&&(c.thickness_mm||0)<=1.5);
}
function sourcePath(s){return [s.study_id,s.catalog_id,s.series_id].join("/");}
async function fetchSourceView(s,signal){
  const info=s.view;
  if(!info||!Number.isSafeInteger(info.bytes)||info.bytes<1||info.bytes>256*1024**2||!/^[a-f0-9]{64}$/.test(info.sha256))throw Error("Некорректное описание оригинального тома.");
  const response=await fetch("/api/source-view/"+sourcePath(s),{cache:"no-store",signal});
  if(!response.ok||Number(response.headers.get("Content-Length"))!==info.bytes)throw Error("Оригинальный том недоступен.");
  const blob=await response.blob();
  if(blob.size!==info.bytes||await digestBlob(blob)!==info.sha256)throw Error("Проверка SHA-256 оригинала не прошла.");
  return blob;
}
async function sourceAction(s,action){
  if(scanning||uploading||catalogBusy||exporting)return;
  if(action==="view"){await openViewer({id:"source-"+s.series_id,method:"Оригинал",original:s});return;}
  if(!confirm("Удалить только серверную копию оригинала? Синтетические тома, отчёты и локальные файлы сохранятся."))return;
  catalogBusy=true;enabled();
  try{await api("/api/source-delete/"+sourcePath(s),{confirm:"DELETE"});closeViewer("source-"+s.series_id);}
  finally{catalogBusy=false;await refresh();enabled();}
}
function studyArtifacts(reports,id){return (reports||[]).filter(r=>r.study_id===id&&validId(r.id)&&["supersynth","supersynth_isolated","synthsr","clinical","clinical_fs74"].includes(r.method)&&(r.reconstruction?.available===true||["T2","FLAIR"].some(k=>r.additional_reconstructions?.[k]?.available===true)));}
function contrastLabel(contrast,acquisition,synthetic=false){const tag=node("strong",(contrast==="unknown"?"Не определён":contrast)+" / "+acquisition);if(["T1","T2","FLAIR"].includes(contrast)){tag.className="contrast-label contrast-"+contrast.toLowerCase()+(synthetic?" contrast-derived":acquisition==="3D"?" contrast-3d":acquisition==="2D"?" contrast-2d":"");}return tag;}
function artifactParent(r){
  const source=r.source_series;
  if(!catalog||!validId(source?.catalog_id)||!validId(source?.series_id)||catalog.catalog_id!==source.catalog_id)return null;
  const matches=choices.filter(c=>!c.synthetic&&c.series_id===source.series_id);
  return matches.length===1?matches[0]:null;
}
function artifactSignature(reports,followups=[]){return JSON.stringify([...reports,...followups.filter(r=>r.operation==="flair_refine"||r.operation==="pacni_score")].map(r=>[r.id,r.reconstruction,r.reconstruction_geometry,r.additional_reconstructions,r.additional_output_status,r.source_series,r.flair_status,r.score_ready,r.operation,r.reconstruction_parent_id,r.refinement_parent_id,r.pacni]));}
function rowFlairCandidates(primary,exam){
  if(!catalog||catalog.homogeneity==="mixed"||!primary?.selectable||primary.synthetic||primary.contrast!=="T1"||!exam||primary.exam_date!==exam)return [];
  return choices.filter(c=>c.series_id!==primary.series_id&&validId(c.series_id)&&c.selectable&&!c.synthetic&&c.contrast==="FLAIR"&&c.acquisition==="3D"&&c.exam_date===exam&&Array.isArray(c.voxel_mm)&&c.voxel_mm.length===3&&c.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)&&(c.thickness_mm||0)<=1.5);
}
function rowRefinements(primary,artifact){
  return (state.reports||[]).filter(r=>r.study_id===studyId&&r.operation==="flair_refine"&&(artifact?r.reconstruction_parent_id===artifact.id:!r.reconstruction_parent_id&&r.source_series?.catalog_id===catalog?.catalog_id&&r.source_series?.series_id===primary?.series_id));
}
function rowFlairReason(primary,artifact=null){
  if(!artifact&&(!primary?.selectable||primary.synthetic||primary.contrast!=="T1"||primary.acquisition!=="3D"||!Array.isArray(primary.voxel_mm)||primary.voxel_mm.length!==3||!primary.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)||(primary.thickness_mm||0)>1.5))return "";
  if(!catalog||catalog.homogeneity==="mixed"||!primary?.selectable||primary.synthetic||primary.contrast!=="T1")return artifact?"3D FLAIR недоступен: текущий протокол требует подтверждённый измеренный исходный T1.":"";
  const exam=artifact?.exam_date||primary.exam_date;
  if(!exam||primary.exam_date!==exam)return "3D FLAIR недоступен: дата обследования не подтверждена.";
  const candidates=rowFlairCandidates(primary,exam);
  if(candidates.length)return candidates.some(c=>sourceFor(c)||c.handles?.length)&&(artifact||sourceFor(primary)||primary.handles?.length)?"":"3D FLAIR найден; нужны исходные файлы.";
  const same=choices.filter(c=>c.exam_date===exam&&!c.synthetic&&(c.contrast==="FLAIR"||["named","dark_fluid_timing","tirm_long_ti","review_alias"].includes(c.header_details?.flair_hint)));
  if(same.some(c=>c.acquisition==="2D"))return "3D FLAIR не найден; есть 2D FLAIR / кандидат. Текущий протокол его не допускает.";
  if(same.length)return "Есть кандидат FLAIR, но классификация или геометрия не подтверждена.";
  return "3D FLAIR этого обследования не найден. Проверьте библиотеку МРТ.";
}
function appendRowFollowup(actions,primary,artifact=null){
  if(!artifact&&(!primary||primary.acquisition!=="3D"||!Array.isArray(primary.voxel_mm)||primary.voxel_mm.length!==3||!primary.voxel_mm.every(v=>Number.isFinite(v)&&v>0&&v<=1.5)||(primary.thickness_mm||0)>1.5))return;
  const candidates=rowFlairCandidates(primary,artifact?.exam_date||primary?.exam_date);
  const refinements=rowRefinements(primary,artifact);
  const ready=refinements.filter(r=>r.score_ready===true),applied=refinements.find(r=>r.flair_status==="applied");
  if(!candidates.length&&!ready.length)return;
  if(candidates.length){
    const select=node("select");select.setAttribute("aria-label","Измеренный 3D FLAIR для "+(artifact?.id?.slice(0,8)||primary.label));
    for(const c of candidates){const option=new Option(c.label+" · "+c.voxel_mm.join(" × ")+" мм",c.series_id);option.disabled=!sourceFor(c)&&!c.handles?.length;select.add(option);}
    const accessible=candidates.filter(c=>sourceFor(c)||c.handles?.length);
    select.value=accessible[0]?.series_id||candidates[0].series_id;
    const refine=node("button",applied||artifact?.flair_status==="applied"?"Повторить 3D FLAIR":"Добавить 3D FLAIR");refine.type="button";
    refine.disabled=!accessible.length||(!artifact&&!sourceFor(primary)&&!primary.handles?.length);
    refine.title=refine.disabled?"Подключите исходную папку: нужный том ещё не сохранён на VDS":"Уточнить морфометрию, не запуская синтез заново";
    refine.addEventListener("click",safe(()=>runRowRefinement(primary,artifact,candidates.find(c=>c.series_id===select.value))));
    actions.append(select,refine);
  }
  let scoreSelect=null;
  if(ready.length>1){
    scoreSelect=node("select");scoreSelect.setAttribute("aria-label","Выбрать отчёт уточнения для PACNI");
    for(const r of ready)scoreSelect.add(new Option("FLAIR "+(r.flair_series_id||"").slice(0,8)+" · отчёт "+r.id.slice(0,8),r.id));
    scoreSelect.value=ready[0].id;actions.append(scoreSelect);
  }
  const scoreTarget=()=>ready.find(r=>r.id===(scoreSelect?.value||ready[0]?.id));
  const score=node("button","Рассчитать PACNI");score.type="button";score.disabled=!ready.length;
  const syncScore=()=>{const r=scoreTarget();score.textContent=r&&(state.reports||[]).some(x=>x.refinement_parent_id===r.id&&x.status==="complete")?"Пересчитать PACNI":"Рассчитать PACNI";score.title=r?"Проверенная статистика отчёта "+r.id.slice(0,8)+" · без FreeSurfer и нейросетей":"Сначала завершите FLAIR-уточнение";};
  syncScore();if(scoreSelect)scoreSelect.addEventListener("change",syncScore);
  score.addEventListener("click",safe(()=>runRowScore(scoreTarget())));actions.append(score);
  if(applied){const open=node("button","Отчёт FLAIR");open.type="button";open.addEventListener("click",safe(()=>openFollowupReport(scoreTarget()||applied)));actions.append(open);}
  const scored=(state.reports||[]).find(x=>x.operation==="pacni_score"&&x.status==="complete"&&refinements.some(r=>r.id===x.refinement_parent_id));
  if(scored){const open=node("button","Отчёт PACNI");open.type="button";open.addEventListener("click",safe(()=>openFollowupReport(scored)));actions.append(open);}
}
function syncSeriesSelection(){
  const selected=$("series").value;
  for(const btn of $("inventory").querySelectorAll("[data-series-choice]")){
    const active=selected!==""&&btn.dataset.seriesChoice===selected;
    btn.textContent=active?"Отменить":"Выбрать";
    btn.setAttribute("aria-pressed",String(active));
  }
}
function renderInventory(){
  const artifacts=studyArtifacts(state.reports,studyId),linked=new Map(),unlinked=[];
  for(const r of artifacts){
    const parent=artifactParent(r);
    if(parent){if(!linked.has(parent))linked.set(parent,[]);linked.get(parent).push(r);}
    else unlinked.push(r);
  }
  const previous=$("series").value;
  clear("series");$("series").add(new Option("Выбрать серию",""));clear("inventory");
  const tableEl=node("table"),head=node("thead"),tr=node("tr");
  for(const name of ["Серия / дата / размер","Сигнал / контраст","Геометрия вокселей","Рекомендация / действия"])tr.append(node("th",name));
  head.append(tr);tableEl.append(head);const tbody=node("tbody");
  choices.forEach((c,i)=>{
    const geom=c.voxel_mm?c.voxel_mm.join(" × ")+" мм": "—";
    const option=new Option((c.quality==="native_candidate"?"● ":c.quality==="restoration_candidate"?"▲ ":"? ")+c.label+(c.synthetic?" · Синтетические данные":"")+" · "+c.contrast+" · "+geom,String(i));
    option.disabled=!c.selectable&&!c.synthetic;option.className="quality-"+c.quality;$("series").add(option);
    const row=node("tr");row.className="quality-"+c.quality;
    const a=node("td"),b=node("td"),g=node("td"),q=node("td");
    a.append(node("strong",c.label));
    const stored=sourceFor(c);
    a.append(node("p",c.exam_date||"Дата неизвестна"),node("p",(c.handles?.length??c.count)+" файл(ов)"+(Number.isFinite(c.size??c.size_bytes)?" · "+((c.size??c.size_bytes)/1024**2).toFixed(1)+" МиБ":" · размер неизвестен")));
    a.append(node("p",stored?"На VDS · "+(stored.bytes/1024**2).toFixed(1)+" МиБ (оригинал)":"Оригинал на VDS не сохранён"));
    if(stored?.view)a.append(node("p","Том для просмотра · "+(stored.view.bytes/1024**2).toFixed(1)+" МиБ"));
    b.append(contrastLabel(c.contrast,c.acquisition,c.synthetic),node("p",agentLabels[c.agent]));
    g.append(node("strong",geom),node("p",c.shape?c.shape.join(" × ")+" вокс.":"Размеры неизвестны"));
    if(c.thickness_mm!=null)g.append(node("p","Толщина среза: "+c.thickness_mm+" мм"));
    const hd=c.header_details;
    if(hd){
      if(hd.series_number!=null)a.append(node("p","DICOM SeriesNumber: "+hd.series_number));
      const timing=["tr","te","ti"].map(k=>k.toUpperCase()+" "+(hd[k+"_ms"]??"—")).join(" / ");
      b.append(node("p",timing+" мс"));
      if(hd.declared_spacing_mm!=null)g.append(node("p","Заявленный шаг: "+hd.declared_spacing_mm+" мм"));
      if(hd.encoding==="enhanced_mr")g.append(node("p","Enhanced MR · "+(hd.frame_count??"—")+" кадр(ов); требуется отдельная проверка"));
      if(c.contrast!=="FLAIR"&&hd.flair_hint!=="none")b.append(node("p","Кандидат FLAIR · требуется уточнение классификации"));
      if(c.contrast==="FLAIR")b.append(node("p",c.acquisition==="3D"&&c.voxel_mm?.every(x=>x<=1.5)&&c.thickness_mm!=null&&c.thickness_mm<=1.5&&c.selectable&&!c.synthetic?"3D FLAIR: кандидат по метаданным":"Не подтверждён как высокоразрешающий 3D FLAIR"));
    }
    if(c.thickness_mm)g.append(node("p","Толщина: "+c.thickness_mm+" мм"));
    const tag=node("strong",inventoryQuality[c.quality]);tag.className="quality-label";
    q.append(tag,node("p",inventoryReasons[c.reason]));
    const actions=node("div");actions.className="series-actions";
    const btn=node("button","Выбрать");btn.type="button";btn.className="series-choice";btn.dataset.seriesChoice=String(i);btn.disabled=!c.selectable&&!c.synthetic;
    btn.addEventListener("click",()=>{if(btn.disabled||scanning||uploading||catalogBusy||exporting)return;$("series").value=$("series").value===String(i)?"":String(i);selectSeries();});actions.append(btn);q.append(actions);
    if(stored){
      const open=node("button","Открыть");open.type="button";open.disabled=!stored.view;
      open.title=stored.view?"Оригинальный том":"Просмотр станет доступен после успешной конвертации";
      open.addEventListener("click",safe(()=>sourceAction(stored,"view")));actions.prepend(open);
      const del=node("button","Удалить с VDS");del.type="button";del.className="danger";
      del.addEventListener("click",safe(()=>sourceAction(stored,"delete")));actions.append(del);
    }
    appendRowFollowup(actions,c);
    const flairReason=rowFlairReason(c);if(flairReason){const info=node("p",flairReason);info.className="muted flair-reason";q.append(info);}
    if(c.synthetic){const tags=node("div");tags.className="series-tags";const badge=node("span","Синтетические данные");badge.className="synthetic-tag";tags.append(badge);q.append(tags);}
    row.append(a,b,g,q);tbody.append(row);
    for(const r of linked.get(c)||[])renderOutputs(r,c);
  });
  for(const r of unlinked)renderOutputs(r,null);
  function renderOutputs(r,parent){
    if(r.reconstruction?.available)renderArtifact(r,parent);
    for(const variant of ["T2","FLAIR"]){const info=r.additional_reconstructions?.[variant];if(info?.available)renderArtifact({...r,variant,reconstruction:info,reconstruction_geometry:info.geometry},parent);}
  }
  function renderArtifact(r,parent){
    const row=node("tr"),a=node("td"),b=node("td"),g=node("td"),q=node("td");
    row.className=parent?"derived-child":"derived-unlinked";
    if(parent)a.className="derived-branch";
    a.append(node("strong",methodNames[r.method]+" · "+r.id.slice(0,8)+(r.variant?" · "+r.variant:"")));
    a.append(node("p",parent?"Из исходной серии: "+parent.label:"Исходная серия не подтверждена в этом каталоге"));
    a.append(node("p",r.exam_date),node("p","На VDS · "+(r.reconstruction.bytes/1024**2).toFixed(1)+" МиБ"));
    b.append(contrastLabel(r.variant||"T1","синтез",true),node("p","Контрастное вещество: не применимо"));
    const geo=r.reconstruction_geometry;
    g.append(node("strong",geo?.voxel_mm?.join(" × ")?geo.voxel_mm.join(" × ")+" мм":"—"),node("p",geo?.shape?.join(" × ")?geo.shape.join(" × ")+" вокс.":"Геометрия не записана"));
    q.append(node("p","Восстановленное изображение; не оригинал"));
    const actions=node("div");actions.className="series-actions";
    for(const [label,action] of (r.variant?[["Открыть","view"],["Скачать","download"],["Отчёт","open"],["Удалить с VDS","delete"]]:[["Открыть","view"],["Отчёт","open"],["Удалить с VDS","delete"]])){
      const btn=node("button",label);btn.type="button";if(action==="delete")btn.className="danger";
      btn.addEventListener("click",safe(()=>r.variant?artifactAction(r.id,action,r.variant):artifactAction(r.id,action)));actions.append(btn);
    }
    if(!r.variant)appendRowFollowup(actions,parent,r);
    const tags=node("div");tags.className="series-tags";const badge=node("span","Синтетические данные");badge.className="synthetic-tag";tags.append(badge);
    if(!r.variant&&(r.flair_status==="applied"||rowRefinements(parent,r).some(x=>x.flair_status==="applied"))){const tag=node("span","3D FLAIR");tag.className="flair-tag";tag.title="FLAIR применён при уточнении поверхностей для отчёта, а не при синтезе этого тома";tags.append(tag);}
    q.append(actions,tags);
    const flairReason=r.variant?"Синтетический "+r.variant+" не является измеренной серией.":rowFlairReason(parent,r);if(flairReason&&(r.variant||!rowRefinements(parent,r).some(x=>x.score_ready))){const info=node("p",flairReason);info.className="muted flair-reason";q.append(info);}
    row.append(a,b,g,q);tbody.append(row);
  }
  renderedArtifacts=artifactSignature(artifacts,state.reports);renderedSources=JSON.stringify((state.sources||[]).filter(s=>s.study_id===studyId));
  tableEl.append(tbody);$("inventory").append(tableEl);
  $("series").value=previous!==""&&choices[Number(previous)]&&(choices[Number(previous)].selectable||choices[Number(previous)].synthetic)?previous:"";
  syncSeriesSelection();
  $("inventoryPanel").hidden=false;
  $("inventoryTitle").textContent=folder?"Каталог серий · локальное сканирование":"Каталог серий · зарегистрирован на VDS";
}
function displayDate(s){return s&&/^\d{4}-\d{2}-\d{2}$/.test(s)?s.split("-").reverse().join("."):"Дата неизвестна";}
function catalogLabel(row){
  const dates=(row.exam_dates||[]).map(displayDate).join(" / ")||"Дата неизвестна";
  return dates+" · МРТ мозга"+(row.patient_code?" · ID "+row.patient_code.slice(0,12):"")+(row.homogeneity==="mixed"?" · смешанное исследование":"");
}
function savedDate(c){
  const dates=new Set(c.series.map(s=>s.exam_date).filter(Boolean));
  return c.homogeneity!=="mixed"&&dates.size===1?[...dates][0]:null;
}
// Handles are structured-cloned into origin-local IndexedDB, never sent to VDS.
async function folderStorage(id,handle){
  if(!validId(id)||!window.indexedDB)return null;
  let db;
  try{
    db=await new Promise((resolve,reject)=>{
      const req=window.indexedDB.open("pacni-study-folders",1);
      req.onupgradeneeded=()=>{req.result.createObjectStore("folders");};
      req.onsuccess=()=>resolve(req.result);
      req.onerror=()=>reject(req.error);
      req.onblocked=()=>reject(Error("Local folder storage blocked"));
    });
    return await new Promise((resolve,reject)=>{
      const tx=db.transaction("folders",handle?"readwrite":"readonly"),store=tx.objectStore("folders");
      const req=handle?store.put(handle,id):store.get(id);
      tx.oncomplete=()=>resolve(handle?true:req.result||null);
      tx.onabort=tx.onerror=()=>reject(tx.error||req.error||Error("Local folder storage failed"));
    });
  }catch(_){return null;}finally{if(db)db.close();}
}
async function rememberedFolder(id){
  const h=await folderStorage(id);
  return h?.kind==="directory"?h:null;
}
async function folderPermission(handle){
  try{return await handle.queryPermission({mode:"readwrite"});}catch(_){return "denied";}
}
function clearStudy(){
  sourceConnectionIssue=null;
  activeNewGroup=null;parkInventory();
  pendingFolder=null;folder=null;studyId=null;catalog=null;catalogDate=null;catalogSaved=false;choices=[];
  $("catalogSelect").value="";
  $("folder").textContent="";
  clear("inventory");$("inventoryPanel").hidden=true;
  clear("series");$("series").add(new Option("Выберите папку или каталог",""));$("series").value="";
  for(const id of ["sourceInfo","catalogStatus","selectionInfo","uploadText","saved"])$(id).textContent="";
  $("exam").value="";$("contrast").value="";$("method").value="supersynth_isolated";$("batchMethod2").value="";$("batchMethod3").value="";$("consent").checked=false;$("retain").checked=false;$("retainStats").checked=false;
  $("upload").hidden=true;$("upload").value=0;
  $("localReports").textContent="Подключите папку.";
  hideReport();
  // No server mutation, no job cancellation and no disk writes.
  syncCatalogSelection();enabled();
}
function showRegisteredCatalog(saved){
  if(!saved||!validId(saved.study_id)||!validId(saved.catalog_id)||!Array.isArray(saved.series))throw Error("Некорректный зарегистрированный каталог");
  sourceConnectionIssue=null;
  $("batchMethod2").value="";$("batchMethod3").value="";$("flairRefine").checked=false;$("flairSeries").value="";
  pendingFolder=null;folder=null;studyId=saved.study_id;$("upload").hidden=true;$("uploadText").textContent="";catalogSaved=true;catalog=saved;catalogDate=savedDate(saved);
  choices=saved.series.map((s,i)=>({...s,label:"Серия "+(i+1)+" · "+s.format.toUpperCase()+" · "+s.series_id.slice(0,8)}));
  $("folder").textContent=": зарегистрированный каталог · "+displayDate(catalogDate)+" · МРТ мозга"+(saved.patient_code?" · ID "+saved.patient_code.slice(0,12):"");
  $("sourceInfo").textContent="Для расчёта из сохранённого оригинала подключать локальную папку не нужно. Для новых серий и локального экспорта подключите папку.";
  $("catalogStatus").textContent="Метаданные загружены с VDS. Доступность сохранённых оригиналов указана в строках серий.";
  $("selectionInfo").textContent="";$("contrast").value="";$("exam").value=catalogDate||"";$("consent").checked=false;$("retain").checked=false;$("retainStats").checked=false;
  $("localReports").textContent="Подключите исходную папку для просмотра локальных отчётов.";
  $("series").value="";renderInventory();syncCatalogSelection();enabled();
}
function syncCatalogSelection(){
  const select=$("catalogSelect");
  const id=catalogSaved&&studyId&&Array.from(select.options).some(o=>o.value===studyId)?studyId:"";
  select.value=id;
  mountActiveInventory();
}
function parkInventory(){
  $("inventoryDock").append($("inventoryPanel"));
}
function mountActiveInventory(){
  const target=catalogSaved?registeredNodes.get(studyId):newGroupNodes.get(activeNewGroup);
  for(const [id,n] of registeredNodes)n.open=Boolean(target===n);
  for(const [group,entry] of newGroupNodes)entry.preview.hidden=Boolean(!catalogSaved&&activeNewGroup===group&&catalog);
  if(target){
    const details=target.details||target;
    details.open=true;details.append($("inventoryPanel"));
  }else parkInventory();
}
function flairSummaryText(t){return "Кандидаты по метаданным: 2D FLAIR — "+t.flair_2d+" · подходящие 3D FLAIR — "+t.flair_3d+" · прочие FLAIR — "+t.flair_other+" · пары T1 + 3D FLAIR — "+t.pairs;}
function renderRegisteredTree(rows,labels,counts){
  const tally={flair_2d:0,flair_3d:0,flair_other:0,pairs:0};let unknown=0;
  for(const row of rows){if(!row.flair_summary){unknown++;continue;}for(const k of Object.keys(tally))tally[k]+=row.flair_summary[k]||0;}
  $("registeredFlairSummary").textContent=flairSummaryText(tally)+(unknown?" · без сводки: "+unknown:"");
  parkInventory();clear("registeredTree");registeredNodes.clear();
  for(const [i,row] of rows.entries()){
    const details=node("details");details.className="library-study";
    const found=libraryScan?.matched.has(row.study_id);
    const flair=row.flair_summary;
    const hint=flair?(flair.pairs?" · пары T1 + 3D FLAIR: "+flair.pairs:flair.flair_3d?" · 3D FLAIR: "+flair.flair_3d:flair.flair_2d?" · 2D FLAIR: "+flair.flair_2d:flair.flair_other?" · FLAIR требует проверки":" · FLAIR не найден"):"";
    const summary=node("summary",labels[i]+(counts.get(labels[i])>1?" · "+row.study_id.slice(0,8):"")+" · "+row.series_count+" сер."+hint+(found?(linkedFolders.has(row.study_id)?" · найдено на диске":" · найдена копия; привязка требует проверки"):""));
    summary.addEventListener("click",safe(async e=>{
      e.preventDefault();
      if(scanning||uploading||catalogBusy||exporting||libraryBatchBusy)return;
      if(studyId===row.study_id&&catalogSaved&&details.open){clearStudy();return;}
      activeNewGroup=null;
      await changeCatalog(row.study_id);
    }));
    details.append(summary);registeredNodes.set(row.study_id,details);$("registeredTree").append(details);
  }
  if(!rows.length)$("registeredTree").append(node("p","Нет зарегистрированных исследований."));
  mountActiveInventory();
}
async function loadCatalogList(){
  const data=await api("/api/catalogs");
  clear("catalogSelect");const placeholder=new Option("Выбрать из ранее сохранённых каталогов ("+data.catalogs.length+")","");placeholder.disabled=true;$("catalogSelect").add(placeholder);
  $("catalogSelect").add(new Option("Ничего не выбирать","__none__"));
  const labels=data.catalogs.map(catalogLabel),counts=new Map();
  for(const label of labels)counts.set(label,(counts.get(label)||0)+1);
  data.catalogs.forEach((row,i)=>{
    const label=labels[i]+(counts.get(labels[i])>1?" · исследование "+row.study_id.slice(0,8):"")+" · "+row.series_count+" сер.";
    $("catalogSelect").add(new Option(label,row.study_id));
  });
  renderRegisteredTree(data.catalogs,labels,counts);
  $("catalogListStatus").textContent=data.skipped?"Не удалось прочитать записей: "+data.skipped:"";$("catalogListStatus").hidden=!data.skipped;
  catalogListReady=true;syncCatalogSelection();
}
async function changeCatalog(id){
  if(scanning||uploading||catalogBusy){syncCatalogSelection();return;}
  if(id==="__none__"){clearStudy();return;}
  if(!validId(id)){syncCatalogSelection();return;}
  const existing=studyId===id?folder:null;
  activeNewGroup=null;
  let saved=null,autoHandle=null;
  catalogBusy=true;enabled();
  try{
    saved=await api("/api/catalog/"+id);
    if(saved.study_id!==id)throw Error("ID каталога не совпадает");
    showRegisteredCatalog(saved);
    const handle=existing||linkedFolders.get(id)||await rememberedFolder(id);
    if(handle){
      const permission=await folderPermission(handle);
      if(permission==="granted")autoHandle=handle;
      else if(permission==="prompt"){
        pendingFolder=handle;
        $("sourceInfo").textContent="Исходная папка запомнена. Подтвердите доступ браузера, чтобы подключить её без повторного выбора.";
      }else $("sourceInfo").textContent="Доступ к сохранённой папке недоступен. Подключите исходную папку повторно.";
    }
  }finally{catalogBusy=false;syncCatalogSelection();enabled();}
  if(autoHandle){
    try{await openFolder(saved,autoHandle);}
    catch(e){$("sourceInfo").textContent="Автоматическое подключение не удалось: "+(e.message||String(e));}
  }
}
$("catalogSelect").addEventListener("change",safe(()=>changeCatalog($("catalogSelect").value)));
const libraryModalities={MR:"МРТ",CT:"КТ",PT:"ПЭТ",NM:"Ядерная медицина",US:"УЗИ",CR:"Рентген",DX:"Рентген",MG:"Маммография",XA:"Ангиография",RF:"Рентгеноскопия",SC:"Вторичное изображение",unknown:"Тип не определён"};
const libraryRegions={brain:"Голова / головной мозг",neck:"Шея",spine:"Позвоночник",chest:"Грудная клетка",abdomen:"Брюшная полость",pelvis:"Малый таз",limb:"Конечности / суставы",wholebody:"Всё тело",multiple:"Несколько областей в серии",unknown:"Область не определена"};
function renderLibraryOverview(groups,dirs,ignored,marked=new Set(),uncertain=new Set(),all=groups){
  const tally={flair_2d:0,flair_3d:0,flair_other:0,pairs:0};
  for(const group of all){const summary=group.flair_summary||{};for(const k of Object.keys(tally))tally[k]+=summary[k]||0;}
  $("localFlairSummary").textContent=flairSummaryText(tally)+" · только выбранная папка, включая уже известные исследования";
  parkInventory();newGroupNodes.clear();
  clear("libraryTree");clear("libraryReviewTree");
  $("libraryReviewPanel").hidden=!uncertain.size;
  $("libraryPanel").hidden=false;
  $("librarySummary").textContent=(groups.length-uncertain.size)+" новых групп · "+uncertain.size+" требуют сопоставления · прочие файлы: "+ignored+". Уже зарегистрированные исследования показаны только в каталоге серий. Снимки не передаются.";
  for(const group of groups){
    const details=node("details");details.className="library-study";
    const date=group.dates.length?group.dates.map(displayDate).join(" / "):"Дата неизвестна";
    const kind=group.modalities.map(x=>libraryModalities[x]).join(" + ");
    const known=group.regions.filter(x=>x!=="unknown");
    const summary=node("summary",date+" · "+kind+(known.length===1?" · "+libraryRegions[known[0]]:"")+" · "+group.series.length+" сер."+(group.flair3dCount?" · 3D FLAIR: "+group.flair3dCount+" кандид.":group.flairCount?" · FLAIR: "+group.flairCount+" кандид.":"")+(group.unverified?" · не подтверждена принадлежность":group.conflict?" · неоднородные метаданные":""));
    if(uncertain.has(group))summary.textContent+=" · требуется сопоставление";
    details.append(summary);
    const preview=node("div");newGroupNodes.set(group,{details,preview});
    const soleRoot=all.length===1&&[...marked].every(x=>x==="")&&!group.conflict&&group.regions.every(x=>["brain","unknown"].includes(x))&&(group.modalities.every(x=>x==="MR")&&!group.unverified||group.standaloneNifti===true&&group.series.every(x=>x.format==="nifti"&&x.selectable&&["MR","unknown"].includes(x.libraryModality)));
    const handle=uncertain.has(group)?null:MRIInventory.libraryFolder(group,all,dirs,marked)||(soleRoot?dirs.get(""):null);
    if(handle){
      const open=node("button","Открыть обследование");open.type="button";
      open.addEventListener("click",safe(async()=>{if(scanning||uploading||catalogBusy||exporting||libraryBatchBusy)return;activeNewGroup=group;await openFolder(null,handle);}));
      preview.append(open);
    }else preview.append(node("p",uncertain.has(group)?"Нужна проверка идентичности. Повторно регистрировать нельзя.":"Только локальный обзор. Для вычислений нужен отдельно подтверждённый каталог одного обследования МРТ мозга."));
    for(const section of group.sections){
      let parent=preview;
      if(section.region){parent=node("details");parent.className="library-region";parent.append(node("summary",libraryRegions[section.region]+" · "+section.series.length+" сер."));preview.append(parent);}
      const list=node("div");list.className="library-series";
      for(const row of section.series){
        const line=node("div");line.className="library-series-row";
        const title=node("div"),meta=node("div");
        title.append(node("strong",row.header_details?.series_number!=null?"Серия "+row.header_details.series_number+" · "+row.label:row.label));
        title.append(node("p",libraryModalities[row.libraryModality||"unknown"]+" · "+libraryRegions[row.libraryRegion||"unknown"]+" · "+row.handles.length+" файл(ов)"));
        const geom=row.voxel_mm?.join(" × ")||"—";
        meta.append(node("strong",row.contrast+" / "+row.acquisition+" · "+geom+" мм"));
        const hd=row.header_details;
        if(hd?.flair_hint&&hd.flair_hint!=="none")meta.append(node("p","Кандидат FLAIR"+(row.acquisition==="2D"?" · 2D":" · требует проверки")));
        if(hd)meta.append(node("p","TR / TE / TI: "+[hd.tr_ms,hd.te_ms,hd.ti_ms].map(v=>v??"—").join(" / ")+" мс"));
        line.append(title,meta);list.append(line);
      }
      parent.append(list);
    }
    details.append(preview);$(uncertain.has(group)?"libraryReviewTree":"libraryTree").append(details);
  }
  if(groups.length===uncertain.size)$("libraryTree").append(node("p","Новых исследований нет."));
  mountActiveInventory();
}
async function reconcileScannedLibrary(groups,dirs,marked,rows,ignored){
  const listing=await api("/api/catalogs"),registered=listing.catalogs;
  const byId=new Map(registered.map(r=>[r.study_id,r])),evidence=[];
  for(const group of groups){
    const key=group.series[0]?.libraryKey;
    if(!group.unverified&&!group.conflict&&key?.startsWith("dicom:")){
      try{group.study_code=await MRIInventory.studyCode(key.slice(6),window.localStorage,crypto);}catch(_){group.study_code=null;}
    }
  }
  // Read only markers and versioned maps in the selected tree. Never match
  // solely by date, names, raw UID, or a marker without its full series map.
  for(const prefix of marked){
    const handle=dirs.get(prefix);if(!handle)continue;
    let id=null;
    try{
      const dir=await handle.getDirectoryHandle("DunedinPACNI");
      const file=await (await dir.getFileHandle("study.json")).getFile();
      if(file.size>8192)throw Error("marker too large");
      id=JSON.parse(await file.text()).study_id;if(!validId(id))throw Error("invalid marker");
      if(!byId.has(id))continue;
      const saved=await api("/api/catalog/"+id);
      if(saved.study_id!==id||saved.homogeneity==="mixed")throw Error("invalid study");
      const local=rows.filter(r=>r.paths.every(path=>path.startsWith(prefix)));
      const localGroups=groups.filter(g=>g.series.some(r=>r.paths.some(path=>path.startsWith(prefix))));
      if(localGroups.some(g=>g.conflict)||localGroups.filter(g=>!g.unverified).length>1||localGroups.some(g=>!g.series.every(r=>r.paths.every(path=>path.startsWith(prefix)))))throw Error("mixed scope");
      const scanned=local.map(r=>({...seriesData(r),files:r.paths.map(path=>path.slice(prefix.length))}));
      let matches=null;
      for(const name of ["series-catalog-"+saved.catalog_id+".json","series-catalog-pending-"+saved.catalog_id+".json"]){
        try{
          const map=await (await dir.getFileHandle(name)).getFile();
          if(map.size<=4*1024**2)matches=MRIInventory.matchCatalog(saved,JSON.parse(await map.text()),scanned,true);
        }catch(_){}
        if(matches)break;
      }
      evidence.push({prefix,study_id:id,verified:Boolean(matches),handle,saved});
    }catch(_){evidence.push({prefix,study_id:validId(id)?id:null,verified:false});}
  }
  const result=MRIInventory.reconcileLibrary(groups,registered,evidence,listing.skipped===0);
  linkedFolders.clear();
  for(const id of result.matched.keys()){
    const candidates=evidence.filter(e=>e.study_id===id&&e.verified);
    if(candidates.length===1)linkedFolders.set(id,candidates[0].handle);
  }
  return {...result,dirs,marked,all:groups,ignored,evidence};
}
function renderDiscoveries(){
  if(!libraryScan)return;
  renderLibraryOverview([...libraryScan.fresh,...libraryScan.uncertain],libraryScan.dirs,libraryScan.ignored,libraryScan.marked,new Set(libraryScan.uncertain),libraryScan.all);
}
async function scanLibrary(reindex=false){
  if(scanning||uploading||catalogBusy||exporting||libraryBatchBusy)return;
  if(reindex&&!confirm("Повторно проверить выбранную библиотеку и дополнить подтверждённые серверные каталоги? Снимки, отчёты и идентификаторы сохраняются."))return;
  libraryBatchBusy=true;enabled();
  try{
  let handle=reindex?(libraryRoot||folder):null;
  if(handle){
    let permission=await handle.queryPermission({mode:"readwrite"}).catch(()=>"denied");
    if(permission==="prompt")permission=await handle.requestPermission({mode:"readwrite"}).catch(()=>"denied");
    if(permission!=="granted")handle=null;
  }
  const result=await openFolder(null,handle,false,true);
  if(!result||!reindex)return;
  const failures=[];let updated=0;
  for(const id of result.matched.keys()){
    const candidate=result.evidence.filter(e=>e.study_id===id&&e.verified);
    if(candidate.length!==1){failures.push(id.slice(0,8));continue;}
    try{await openFolder(candidate[0].saved,candidate[0].handle,true);updated++;}
    catch(_){failures.push(id.slice(0,8));}
  }
  $("librarySummary").textContent+=" Повторно индексировано: "+updated+(failures.length?" · требуют проверки: "+failures.join(", "):"")+".";
  }finally{libraryBatchBusy=false;enabled();}
}
// Resolve a registered study within a user-selected library root without
// changing markers, registering records, or reading MRI pixels.
async function resolveRegisteredFolder(root,id){
  if(!validId(id))throw Error("Некорректный ID исследования");
  async function markerMatches(handle){
    let file;
    try{
      const dir=await handle.getDirectoryHandle("DunedinPACNI");
      file=await (await dir.getFileHandle("study.json")).getFile();
    }catch(e){if(e.name==="NotFoundError")return false;throw e;}
    if(file.size>8192)throw Error("Некорректный study.json");
    const value=JSON.parse(await file.text());
    if(!validId(value.study_id))throw Error("Некорректный study.json");
    return value.study_id===id;
  }
  // An explicitly selected matching study needs no library search.
  if(await markerMatches(root))return root;
  let visited=0;const matches=[];
  async function walk(handle,depth){
    for await(const [name,child] of handle.entries()){
      if(++visited>30000)throw Error("Слишком большая библиотека для поиска. Выберите более узкую папку.");
      if(child.kind!=="directory"||name==="DunedinPACNI")continue;
      if(depth>=8)throw Error("Слишком глубокое дерево. Выберите более узкую папку.");
      if(await markerMatches(child)){
        matches.push(child);
        if(matches.length>1)throw Error("Найдено несколько папок с ID исследования. Выберите одну из них явно.");
      }
      await walk(child,depth+1);
    }
  }
  await walk(root,0);
  if(matches.length!==1)throw Error("В выбранной папке и её подпапках не найден study.json зарегистрированного исследования. Выберите общую библиотеку MRT или прежнюю папку обследования.");
  return matches[0];
}
async function openFolder(expected=null,provided=null,reindex=false,libraryMode=false,allowRecovery=false){
  if(scanning||uploading||catalogBusy)return;
  if(!provided&&!window.showDirectoryPicker)throw Error("Нужен Chromium-браузер и безопасный контекст (HTTPS или localhost).");
  scanning=true;enabled();
  let selected;
  try{
    selected=provided||await window.showDirectoryPicker({mode:"readwrite"});
    if(expected){
      $("sourceInfo").textContent="Поиск папки зарегистрированного исследования…";
      selected=await resolveRegisteredFolder(selected,expected.study_id);
    }
  }catch(e){scanning=false;if(expected&&e.name!=="AbortError"){sourceConnectionIssue={study_id:expected.study_id,recovery:false,message:e.message||String(e)};$("sourceInfo").textContent="Исходная папка не подключена: "+sourceConnectionIssue.message;}enabled();if(e.name==="AbortError")return;throw e;}
  sourceConnectionIssue=null;
  if(libraryMode){activeNewGroup=null;parkInventory();}
  $("batchMethod2").value="";$("batchMethod3").value="";$("flairRefine").checked=false;$("flairSeries").value="";
  pendingFolder=null;catalog=null;catalogDate=null;catalogSaved=false;folder=selected;$("upload").hidden=true;$("uploadText").textContent="";studyId=null;choices=[];clear("series");clear("inventory");
  if(!expected)$("catalogSelect").value="";
  $("inventoryPanel").hidden=true;$("catalogStatus").textContent="";$("selectionInfo").textContent="";$("exam").value="";$("contrast").value="";$("consent").checked=false;$("retain").checked=false;$("retainStats").checked=false;
  $("folder").textContent=": подключено "+folder.name;clear("localReports");enabled();
  try{
    // Scan before creating any local catalog marker. A library root is not
    // an examination and must not be assigned a study ID or registered.
    let visited=0,ignored=0;
    const dirs=new Map([["",selected]]),marked=new Set();
    const groups=new Map(),unreadableDirs=new Set(),studies=new Set(),dates=new Set();
    function add(format,entries,meta,label,extension){
      const size=entries.reduce((sum,x)=>sum+(x.size||0),0);
      if(meta.selectable&&(entries.length>3000||size>2*1024**3||size===0))meta={...meta,quality:"unknown",recommendation:null,reason:"upload_limit",selectable:false};
      choices.push({format,extension,handles:entries.map(x=>x.h),paths:entries.map(x=>x.path),snapshots:entries.map(x=>({size:x.size,lastModified:x.lastModified})),size,series_id:uuid(),label,...meta});
    }
    async function walk(current,prefix,depth){
      for await(const [name,h] of current.entries()){
        if(++visited>30000)throw Error("Более 30 000 элементов. Выберите часть библиотеки.");
        if(visited%10===0)$("sourceInfo").textContent="Локальная проверка: "+visited+" элементов…";
        if(h.kind==="directory"){
          if(name==="DunedinPACNI"){
            // Do not read or expose the marker during library browsing.
            // Treat inaccessible or malformed existing metadata conservatively.
            try{await h.getFileHandle("study.json");marked.add(prefix);}
            catch(e){if(e.name!=="NotFoundError")marked.add(prefix);}
            continue;
          }
          if(depth>=8)throw Error("Слишком глубокое дерево папок. Выберите более узкую папку исследования.");
          dirs.set(prefix+name+"/",h);await walk(h,prefix+name+"/",depth+1);continue;
        }
        const lower=name.toLowerCase(),entry={h,path:prefix+name};
        if(lower.endsWith(".nii")||lower.endsWith(".nii.gz")){
          let meta=MRIInventory.base(),libraryModality="unknown",libraryRegion="unknown";
          try{
            const file=await h.getFile();entry.size=file.size;entry.lastModified=file.lastModified;
            const info=await MRIInventory.niftiInfo(file);
            let sidecar={};
            const sideName=name.replace(/\.nii(?:\.gz)?$/i,".json");
            try{const file=await (await current.getFileHandle(sideName)).getFile();if(file.size<=256*1024){const parsed=JSON.parse(await file.text());if(parsed&&typeof parsed==="object"&&!Array.isArray(parsed))sidecar=parsed;}}catch(_){}
            meta=MRIInventory.analyzeNifti(info,sidecar,name);libraryModality=MRIInventory.libraryModality(sidecar.Modality);libraryRegion=MRIInventory.libraryRegion(sidecar.BodyPartExamined||[sidecar.SeriesDescription,sidecar.ProtocolName].filter(Boolean).join(" "));
          }catch(_){meta.reason="unreadable";if(MRIInventory.syntheticEvidence(name))meta.synthetic=true;}
          if(meta.exam_date)dates.add(meta.exam_date);
          add("nifti",[entry],{...meta,libraryKey:"nifti:"+entry.path,libraryModality,libraryRegion,libraryUnverified:true},prefix+name,lower.endsWith(".gz")?".nii.gz":".nii");continue;
        }
        if(lower==="dicomdir"||/\.(json|txt|csv|pdf|jpg|jpeg|png|html|xml|md|mgz|gz|zip)$/i.test(lower)){ignored++;continue;}
        const file=await h.getFile(),magic=String.fromCharCode(...new Uint8Array(await file.slice(128,132).arrayBuffer()))==="DICM";
        if(!magic&&!/\.(dcm|ima)$/i.test(name)&&name.includes(".")){ignored++;continue;}
        entry.size=file.size;entry.lastModified=file.lastModified;
        try{
          const header=await MRIInventory.dicomHeader(file),key=header.study+"|"+header.series;
          studies.add(header.study);const date=MRIInventory.dateValue(header.date);if(date)dates.add(date);
          if(!groups.has(key))groups.set(key,[]);
          groups.get(key).push({...entry,prefix,header});
        }catch(_){
          unreadableDirs.add(prefix);add("dicom",[entry],{...MRIInventory.base(),reason:"unreadable",libraryKey:"unreadable:"+entry.path,libraryUnverified:true},prefix+name,".dcm");
        }
      }
    }
    await walk(folder,"",0);
    const headersByStudy=new Map();
    for(const entries of groups.values()){
      const uid=entries[0].header.study;
      if(!headersByStudy.has(uid))headersByStudy.set(uid,[]);
      for(const entry of entries)headersByStudy.get(uid).push(entry.header);
    }
    const identityByStudy=new Map([...headersByStudy].map(([uid,headers])=>[uid,MRIInventory.patientIdentity(headers)]));
    for(const entries of groups.values()){
      let meta=MRIInventory.analyzeDicom(entries.map(x=>x.header));
      if(entries.some(x=>unreadableDirs.has(x.prefix)))meta={...meta,quality:"unknown",recommendation:null,reason:"incomplete_group",selectable:false};
      const first=entries[0],description=(first.header.description||first.header.protocol||first.header.sequence||"DICOM").slice(0,120);
      const library=MRIInventory.libraryHeader(entries.map(x=>x.header));
      const identity=identityByStudy.get(first.header.study);
      add("dicom",entries,{...meta,libraryKey:"dicom:"+first.header.study,libraryModality:library.modality,libraryRegion:library.region,libraryConflict:identity.mixed},(first.prefix||"Корень")+" · "+description+" ("+entries.length+")",".dcm");
    }
    const patient=MRIInventory.patientIdentity([...groups.values()].flatMap(entries=>entries.map(x=>x.header)));
    const mixed=studies.size>1||dates.size>1||patient.mixed;
    // Read existing marker without creating it, so a registered study can
    // never silently turn into a different catalog or a library root.
    let dir=null;
    try{
      dir=await selected.getDirectoryHandle("DunedinPACNI");
      const file=await (await dir.getFileHandle("study.json")).getFile();
      if(file.size>8192)throw Error("Некорректный study.json");
      const s=JSON.parse(await file.text());
      if(!validId(s.study_id)||expected&&s.study_id!==expected.study_id)throw Error("Некорректный или другой локальный study.json");
      studyId=s.study_id;
    }catch(e){if(expected||e.name!=="NotFoundError")throw e;}
    if(!expected&&studyId){
      const list=await api("/api/catalogs");
      if(list.catalogs.some(c=>c.study_id===studyId))expected=await api("/api/catalog/"+studyId);
    }
    const overview=MRIInventory.libraryGroups(choices);
    if(overview.length===1&&choices.length===1&&choices[0].format==="nifti"&&choices[0].selectable&&
       ["MR","unknown"].includes(choices[0].libraryModality)&&["brain","unknown"].includes(choices[0].libraryRegion)&&
       [...marked].every(prefix=>prefix===""))overview[0].standaloneNifti=true;
    const nonBrain=choices.some(c=>c.libraryModality&& !["MR","unknown"].includes(c.libraryModality)||c.libraryRegion&&!["brain","unknown"].includes(c.libraryRegion));
    const libraryOnly=mixed||nonBrain||(!studies.size&&overview.length>1);
    if(libraryMode||libraryOnly){
      if(!libraryMode&&expected&&(reindex||expected.homogeneity!=="mixed"))throw Error("Зарегистрированная папка содержит смешанные исследования или другие анатомические области. Каталог не изменён.");
      const result=await reconcileScannedLibrary(overview,dirs,marked,choices,ignored);
      libraryRoot=selected;libraryScan=result;activeNewGroup=null;
      folder=null;studyId=null;catalog=null;catalogSaved=false;choices=[];catalogDate=null;
      $("folder").textContent=": обзор библиотеки";$("sourceInfo").textContent="Найдено зарегистрированных исследований: "+result.matched.size+". Раскройте нужное исследование в каталоге серий.";
      $("inventoryPanel").hidden=true;
      $("series").value="";$("consent").checked=false;
      renderDiscoveries();await loadCatalogList();
      return result;
    }
    if(visited>6000||choices.length>300)throw Error("Для одного вычислительного каталога допускается до 6000 элементов и 300 серий.");
    if(!choices.length)throw Error("Поддерживаемые файлы исследований не найдены.");
    if(!studyId){dir=await privateDir();studyId=uuid();await writeFile(dir,"study.json",JSON.stringify({schema:1,study_id:studyId},null,2));}
    const homogeneity=mixed?"mixed":studies.size===1&&!unreadableDirs.size?"single_study":"unverified";
    if(mixed)choices=choices.map(c=>({...c,quality:"unknown",recommendation:null,reason:"mixed_study",selectable:false}));
    catalogDate=!mixed&&dates.size===1&&!unreadableDirs.size&&(studies.size===1||choices.length>0&&choices.every(c=>c.exam_date))?[...dates][0]:null;
    const rank={native_candidate:0,restoration_candidate:1,unknown:2};
    choices.sort((a,b)=>rank[a.quality]-rank[b.quality]||a.label.localeCompare(b.label));
    catalog={schema:1,study_id:studyId,catalog_id:uuid(),homogeneity,series:choices.map(seriesData)};
    if(!mixed&&studies.size===1&&!unreadableDirs.size){
      try{const code=await MRIInventory.studyCode([...studies][0],window.localStorage,crypto);if(code)catalog.study_code=code;}catch(_){}
    }
    if(!mixed&&!unreadableDirs.size&&patient.identity){
      let code=null;try{code=await MRIInventory.patientCode(patient.identity,studyId,window.localStorage,crypto);}catch(_){}
      if(code)catalog.patient_code=code;
    }
    let recoveredIdentity=false;
    if(expected){
      const identityCompatible=(!expected.patient_code||catalog.patient_code===expected.patient_code)&&(!expected.study_code||catalog.study_code===expected.study_code);
      let matches=null,mapping=null;
      if(homogeneity!==expected.homogeneity)throw Error("Однородность исходной папки отличается от зарегистрированной. Каталог не изменён.");
      const scanned=choices.map(c=>({...seriesData(c),files:c.paths}));
      for(const name of ["series-catalog-"+expected.catalog_id+".json","series-catalog-pending-"+expected.catalog_id+".json"]){
        try{
          const file=await (await dir.getFileHandle(name)).getFile();
          if(file.size<=4*1024**2){
            const candidate=JSON.parse(await file.text());
            const result=MRIInventory.matchCatalog(expected,candidate,scanned,true);
            if(result){mapping=candidate;matches=result;break;}
          }
        }catch(_){}
      }
      if(matches&&!identityCompatible){
        if(reindex)throw Error("Ключ отличается: сначала подключите исследование вручную. Восстановление привязки не изменяет серверный каталог и не допускает добавочную индексацию.");
        const binding=MRIInventory.recoveryBinding(expected,catalog,mapping,scanned);
        if(!binding)throw Error("Восстановление привязки невозможно: недостаточно подтверждённых локальных идентификаторов или прежняя карта не соответствует каталогу.");
        recoveredIdentity=MRIInventory.authorizeRecovery(binding,window.localStorage,allowRecovery,()=>confirm("Восстановить привязку исследования "+displayDate(catalogDate)+"? Ключ браузера отличается, но все прежние серии совпадают по локальной карте, файлам и метаданным. Подтвердите, что это исходные снимки того же человека и обследования. Совпадение метаданных не является криптографической проверкой личности или содержимого старых снимков. Серверные идентификаторы и отчёты не изменятся. Подтверждение будет сохранено только в этом браузере для этого исследования."));
        if(!recoveredIdentity)throw Object.assign(Error("Ключ браузера отличается, но прежняя карта серий совпадает. Подтвердите восстановление привязки этого исследования."),{code:"RECOVERY_REQUIRED"});
      }
      if(matches){
        // Reconnecting may see new local series; never assign them a registered ID
        // or expose them to computation until an explicit additive reindex.
        if(!reindex){choices=MRIInventory.registeredChoices(expected,choices,matches);if(recoveredIdentity)choices=choices.map(c=>({...c,identity_binding:"operator_confirmed_map"}));}
        else choices.forEach((c,i)=>{
          if(!matches[i])return;
          const old=expected.series.find(r=>r.series_id===matches[i]);
          // Keep the registered classification and lineage; enrich only the
          // bounded header details. The new contrast is a review candidate.
          const header_details=c.header_details||old.header_details;
          Object.assign(c,old,{header_details});
        });
        if(reindex){const order=new Map(expected.series.map((r,i)=>[r.series_id,i]));choices.sort((a,b)=>(order.get(a.series_id)??Infinity)-(order.get(b.series_id)??Infinity));}
        // On a read-only reconnect, retain the authoritative server snapshot.
        // Otherwise new local-only details would prevent a subsequent reindex
        // from matching the still-v1 named local mapping.
        catalog={...catalog,catalog_id:expected.catalog_id,series:reindex?choices.map(seriesData):expected.series};
        if(expected.patient_code)catalog.patient_code=expected.patient_code;
        if(expected.study_code)catalog.study_code=expected.study_code;
        else if(!reindex)delete catalog.study_code;
        catalogSaved=true;
        if(reindex){
          const snapshot={...catalog,series:choices.map(c=>({...seriesData(c),label:c.label,files:c.paths}))};
          // Stage the local mapping before publishing the additive server update.
          // The previous revision mapping remains intact until server acceptance.
          await writeFile(dir,"series-catalog-pending-"+catalog.catalog_id+".json",JSON.stringify(snapshot,null,2));
          const saved=await api("/api/catalog",{...catalog,confirm:true});
          if(saved.catalog_id!==catalog.catalog_id)throw Error("Не удалось подтвердить повторную индексацию");
          expected=catalog;
          await writeFile(dir,"series-catalog-"+catalog.catalog_id+".json",JSON.stringify(snapshot,null,2));
        }
      }else throw Error("Локальная карта серий не совпадает с зарегистрированным каталогом: проверьте наличие прежних файлов и их метаданные. Каталог на VDS не изменён.");
    }
    // Reconnect is not registration: do not write auxiliary maps, even on a read-only medium.
    if(!expected||reindex)await writeFile(dir,"series-catalog.json",JSON.stringify({...catalog,series:choices.map(c=>({...seriesData(c),label:c.label,files:c.paths}))},null,2));
    renderInventory();$("exam").value=catalogDate||"";
    if(catalogDate)$("selectionInfo").textContent="Дата предложена по метаданным исследования; подтвердите при выборе серии.";
    $("sourceInfo").textContent="Найдены серии: "+choices.length+" · прочие файлы: "+ignored+" · "+(mixed?"Разные исследования, даты или PatientID: выберите одну папку исследования":homogeneity==="single_study"?"Один обнаруженный DICOM Study UID; принадлежность NIfTI отдельно не доказана":"Однородность всего исследования не подтверждена");
    $("catalogStatus").textContent=catalogSaved?(reindex?"Каталог дополнен; прежние серии и результаты сохранены.":"Исходная папка подключена. Состав и метаданные совпадают с зарегистрированным каталогом."):"Каталог сохранён локально: DunedinPACNI/series-catalog.json. На VDS пока не передан.";
    if(reindex){catalogListReady=false;await loadCatalogList();}
    try{await localIndex();}catch(e){$("localReports").textContent="Локальные отчёты недоступны; проверенные исходные серии остаются подключены.";}
    const remembered=await folderStorage(studyId,folder);
    if(recoveredIdentity)$("catalogStatus").textContent+=" Привязка восстановлена по карте серий и подтверждению оператора; старый ключ не проверен.";
    if(!remembered)$("catalogStatus").textContent+=" Браузер не сохранил доступ к папке для следующего сеанса.";
  }catch(e){
    if(expected){
      showRegisteredCatalog(expected);
      sourceConnectionIssue={study_id:expected.study_id,recovery:e.code==="RECOVERY_REQUIRED",message:e.message||String(e)};
      if(sourceConnectionIssue.recovery)pendingFolder=selected;
      $("sourceInfo").textContent="Исходная папка не подключена: "+sourceConnectionIssue.message;
    }
    else{choices=[];catalog=null;catalogDate=null;clear("series");$("inventoryPanel").hidden=true;$("sourceInfo").textContent="Сканирование не завершено.";}
    throw e;
  }finally{scanning=false;syncCatalogSelection();enabled();}
}
$("pick").addEventListener("click",safe(()=>scanLibrary(false)));
$("localizeData").addEventListener("click",safe(async()=>{if($("localizeData").disabled)return;$("connectionMenu").open=false;tab("local");await scanLibrary(false);}));
async function reconnectFolder(){
  if(scanning||uploading||catalogBusy||libraryBatchBusy||!catalogSaved||folder||!catalog)return;
  const expected=catalog,handle=pendingFolder;
  if(!handle){await openFolder(expected,null,false,false,true);return;}
  // requestPermission must be called directly from a user click.
  let permission;
  catalogBusy=true;enabled();
  try{permission=await handle.requestPermission({mode:"readwrite"});}
  catch(_){permission="denied";}
  finally{catalogBusy=false;enabled();}
  pendingFolder=null;enabled();
  if(permission==="granted"){await openFolder(expected,handle,false,false,true);return;}
  sourceConnectionIssue={study_id:expected.study_id,recovery:false,message:"Доступ не предоставлен. Выберите исходную папку повторно."};
  $("sourceInfo").textContent=sourceConnectionIssue.message;enabled();
}
$("catalogReconnect").addEventListener("click",safe(reconnectFolder));
$("runReconnect").addEventListener("click",safe(reconnectFolder));
$("catalogReindex").addEventListener("click",safe(()=>scanLibrary(true)));
$("catalogSave").addEventListener("click",safe(async()=>{
  if(!folder||!catalog||scanning||uploading||catalogBusy||libraryBatchBusy||catalogSaved)return;
  if(!confirm("Зарегистрировать на VDS каталог с датами, техническими параметрами и псевдонимным ID пациента и отпечатком исследования (если определены)? Имена, исходный PatientID, описания, DICOM UID и снимки не передаются. Каталог содержит чувствительные данные."))return;
  const snapshot=catalog;catalogBusy=true;enabled();
  try{
    // Keep an exact local mapping for a saved revision, even after a later scan.
    const dir=await privateDir();
    await writeFile(dir,"series-catalog-"+snapshot.catalog_id+".json",JSON.stringify({...snapshot,series:choices.map(c=>({...seriesData(c),label:c.label,files:c.paths}))},null,2));
    const saved=await api("/api/catalog",{...snapshot,confirm:true});
    if(saved.catalog_id!==snapshot.catalog_id)throw Error("Не удалось подтвердить сохранение каталога");
    catalogSaved=true;
    if(libraryScan&&activeNewGroup){
      libraryScan.fresh=libraryScan.fresh.filter(g=>g!==activeNewGroup);
      libraryScan.matched.set(studyId,[activeNewGroup]);
      linkedFolders.set(studyId,folder);activeNewGroup=null;renderDiscoveries();
    }
    $("catalogStatus").textContent="Каталог зарегистрирован на VDS и сохранён локально.";
    syncCatalogSelection();catalogListReady=false;await loadCatalogList();
  }finally{catalogBusy=false;enabled();}
}));
$("catalogDelete").addEventListener("click",safe(async()=>{
  if(!catalog||!catalogSaved||scanning||uploading||catalogBusy||libraryBatchBusy)return;
  if(!confirm("Удалить только серверный каталог этого исследования? Локальные файлы и отчёты не изменятся."))return;
  catalogBusy=true;enabled();
  try{await api("/api/catalog-delete/"+catalog.study_id,{confirm:"DELETE"});catalogSaved=false;if(!folder){$("inventoryTitle").textContent="Каталог серий · удалён с VDS";$("folder").textContent=": каталог удалён с VDS · "+displayDate(catalogDate)+" · МРТ мозга";}$("catalogStatus").textContent="Серверный каталог удалён. Локальные файлы не изменены.";syncCatalogSelection();catalogListReady=false;await loadCatalogList();}
  finally{catalogBusy=false;enabled();}
}));
function uploadFile(id,index,file,previous,total,role="primary"){
  return new Promise((resolve,reject)=>{
    const x=new XMLHttpRequest();x.open("PUT","/api/"+(role==="flair"?"upload-flair":"upload")+"/"+id+"/"+index);x.setRequestHeader("Content-Type","application/octet-stream");x.setRequestHeader("X-CSRF-Token",csrf);
    x.upload.onprogress=e=>{if(e.lengthComputable){$("upload").value=100*(previous+e.loaded)/total;$("uploadText").textContent="Передача: "+$("upload").value.toFixed(1)+"%";}};
    x.onload=()=>{if(x.status>=200&&x.status<300)resolve();else{let msg="Ошибка загрузки";try{msg=JSON.parse(x.responseText).error||msg;}catch(_){}reject(Error(msg));}};
    x.onerror=()=>reject(Error("Соединение прервано. Неполную задачу можно удалить."));x.send(file);
  });
}
$("run").addEventListener("click",safe(async()=>{
  if($("run").disabled)return;
  const c=$("series").value===""?null:choices[Number($("series").value)];if(!c?.selectable)throw Error("Серия не выбрана или не прошла проверку");
  const request={study_id:studyId,exam_date:$("exam").value,method:$("method").value,contrast:$("contrast").value,format:c.format,extension:c.extension,confirm:true,retain_reconstruction:$("method").value!=="native"&&$("retain").checked===true};
  const methods=[$("method").value,$("batchMethod2").value,$("batchMethod3").value].filter(Boolean);
  if(methods.length>1)request.batch_methods=methods.map(method=>({method,retain_reconstruction:method!=="native"&&$("retain").checked===true}));
  const planNotice=" Методы: "+methods.map(m=>({native:"Recon-all FS 7.4.1",synthsr:"SynthSR v2",supersynth_isolated:"SuperSynth Standalone",clinical_fs74:"Recon-all-clinical FS 7.4.1",supersynth:"SuperSynth FS 8.2",clinical:"Clinical FS 8.2"})[m]||m).join(" → ")+". Тип сигнала: "+request.contrast+"; дата: "+request.exam_date+".";
  const batchNotice=planNotice+(request.batch_methods?" Запланировано "+methods.length+" последовательных расчёта. Для каждого создаётся отдельная временная копия выбранных серий."+(request.batch_methods.some(m=>m.retain_reconstruction)?" Синтетические тома останутся до отдельного удаления.":""):"");
  if($("retainClinicalWork").checked===true&&methods.some(m=>["clinical","clinical_fs74"].includes(m)))request.retain_clinical_work=true;
  if($("retainStats").checked===true&&!$("flairRefine").checked)request.retain_morphometry_stats=true;
  const workNotice=(request.retain_clinical_work?" При блокировке PACNI рабочие файлы Clinical (включая копии МРТ в реконструкции) останутся до удаления задачи.":"")+(request.retain_morphometry_stats?" Три файла статистики морфометрии каждого метода останутся на VDS до удаления задачи; PACNI не запускается.":"");
  if(catalogSaved){request.catalog_id=catalog.catalog_id;request.series_id=c.series_id;}
  const stored=sourceFor(c);if(stored){request.reuse_source=true;request.extension=stored.extension;}
  else if($("retainSource").checked)request.retain_source=true;
  if(!stored&&c.identity_binding==="operator_confirmed_map")request.identity_binding=c.identity_binding;
  const wantsFlair=$("flairRefine").checked===true;
  const paired=wantsFlair?flairCandidates(c).find(x=>x.series_id===$("flairSeries").value):null;
  if(wantsFlair&&(!paired||["clinical","clinical_fs74"].includes(request.method)))throw Error("Выберите отдельный измеренный 3D FLAIR для стандартного recon-all");
  const pairedStored=paired?sourceFor(paired):null;
  uploading=true;enabled();
  try{
    if(wantsFlair){
      const readFiles=async series=>{
        if(!series.handles?.length)throw Error("Подключите исходную папку обеих серий");
        const files=await Promise.all(series.handles.map(h=>h.getFile()));
        if(files.some((f,i)=>f.size!==series.snapshots[i].size||f.lastModified!==series.snapshots[i].lastModified))throw Error("Файлы изменились после сканирования. Повторно выберите папку.");
        return files;
      };
      const a=stored?[]:await readFiles(c),b=pairedStored?[]:await readFiles(paired);
      const bytes=files=>files.reduce((n,f)=>n+f.size,0),total=bytes(a)+bytes(b);
      request.count=stored?stored.count:a.length;request.bytes=stored?stored.bytes:bytes(a);
      request.flair_refine=true;
      request.flair={series_id:paired.series_id,format:paired.format,extension:pairedStored?pairedStored.extension:paired.extension,
        count:pairedStored?pairedStored.count:b.length,bytes:pairedStored?pairedStored.bytes:bytes(b),reuse_source:!!pairedStored,...(!pairedStored&&paired.identity_binding==="operator_confirmed_map"?{identity_binding:paired.identity_binding}:{})};
      if(!confirm("Подтверждаете, что T1 и FLAIR принадлежат одному человеку и одному обследованию? Передать "+(a.length+b.length)+" файл(ов), "+(total/1024**2).toFixed(1)+" МиБ; сохранённые серии будут использованы без повторной передачи. FLAIR используется во временной рабочей копии."+(request.retain_source?" Основной оригинал останется на VDS.":"")+(request.retain_reconstruction?" Синтетический том останется на VDS.":"")+workNotice+batchNotice))return;
      const job=await api("/api/job",request);selectedJob=job.id;
      if(total){$("upload").hidden=false;$("upload").value=0;}
      let previous=0;
      for(const [role,files] of [["primary",a],["flair",b]])for(let i=0;i<files.length;i++){await uploadFile(job.id,i+1,files[i],previous,total,role);previous+=files[i].size;}
      await api("/api/start/"+job.id,{});$("upload").value=100;$("upload").hidden=true;$("uploadText").textContent="T1 и FLAIR подготовлены. Расчёт запущен на сервере.";
      return;
    }
    if(stored){
      if(!confirm("Использовать сохранённый оригинал на VDS без повторной передачи?"+(request.retain_reconstruction?" Синтетический том останется до отдельного удаления.":"")+workNotice+batchNotice))return;
      const job=await api("/api/job",{...request,count:stored.count,bytes:stored.bytes});
      selectedJob=job.id;await api("/api/start/"+job.id,{});
      $("upload").hidden=true;$("uploadText").textContent="Расчёт запущен из сохранённого оригинала без повторной загрузки.";
      return;
    }
    const files=await Promise.all(c.handles.map(h=>h.getFile()));const total=files.reduce((n,f)=>n+f.size,0);
    if(files.some((f,i)=>f.size!==c.snapshots[i].size||f.lastModified!==c.snapshots[i].lastModified))throw Error("Файлы изменились после сканирования. Повторно выберите папку.");
    if(!confirm("Передать "+files.length+" файл(ов), "+(total/1024**2).toFixed(1)+" MiB, на VDS?"+(c.recommendation&&c.recommendation!==(request.method==="supersynth_isolated"?"supersynth":request.method==="clinical_fs74"?"clinical":request.method)?" Метод отличается от рекомендации каталога.":"")+(request.retain_reconstruction?" Синтетический том останется на VDS до отдельного удаления.":"")+(request.retain_source?" Оригинал останется на VDS до отдельного удаления.":"")+workNotice+batchNotice))return;
    $("upload").hidden=false;$("upload").value=0;
    const job=await api("/api/job",{...request,count:files.length,bytes:total});
    selectedJob=job.id;let previous=0;
    for(let i=0;i<files.length;i++){await uploadFile(job.id,i+1,files[i],previous,total);previous+=files[i].size;}
    await api("/api/start/"+job.id,{});$("upload").value=100;$("upload").hidden=true;$("uploadText").textContent="Передача завершена. Расчёт запущен на сервере.";
  }finally{uploading=false;await refresh();enabled();}
}));
async function rowInput(series){
  const stored=sourceFor(series);
  if(stored)return {files:[],part:{series_id:series.series_id,format:series.format,extension:stored.extension,count:stored.count,bytes:stored.bytes,reuse_source:true}};
  if(!series.handles?.length)throw Error("Подключите исходную папку исследования");
  const files=await Promise.all(series.handles.map(h=>h.getFile()));
  if(files.some((f,i)=>f.size!==series.snapshots[i].size||f.lastModified!==series.snapshots[i].lastModified))throw Error("Файлы изменились; повторно проиндексируйте каталог.");
  return {files,part:{series_id:series.series_id,format:series.format,extension:series.extension,count:files.length,bytes:files.reduce((n,f)=>n+f.size,0),reuse_source:false,...(series.identity_binding==="operator_confirmed_map"?{identity_binding:series.identity_binding}:{})}};
}
function followupBusy(){return state.active||state.interrupted||(state.jobs||[]).some(j=>j.state==="queued")||uploading||scanning||catalogBusy||exporting;}
async function runRowRefinement(primary,artifact,flair){
  if(followupBusy())throw Error("Сначала завершите активные и ожидающие задачи.");
  if(!flair||!rowFlairCandidates(primary,artifact?.exam_date||primary.exam_date).some(c=>c.series_id===flair.series_id))throw Error("Выберите измеренный 3D FLAIR того же обследования.");
  if(!confirm("Подтвердите: T1 и FLAIR относятся к одному человеку и одному обследованию. Уточнить морфометрию на VDS, сохранить статистику; синтез и PACNI не запускаются."))return;
  uploading=true;enabled();
  try{
    const b=await rowInput(flair),a=artifact?null:await rowInput(primary);
    const job=artifact?await api("/api/refine/"+artifact.id,{...b.part,confirm:true}):
      await api("/api/job",{study_id:studyId,catalog_id:catalog.catalog_id,exam_date:primary.exam_date,method:"native",contrast:"T1",...a.part,confirm:true,retain_reconstruction:false,flair_refine:true,flair:b.part,defer_score:true});
    selectedJob=job.id;
    const parts=[["primary",a?.files||[]],["flair",b.files]],total=parts.flatMap(x=>x[1]).reduce((n,f)=>n+f.size,0);
    if(total){$("upload").hidden=false;$("upload").value=0;}
    let previous=0;
    for(const [role,files] of parts)for(let i=0;i<files.length;i++){await uploadFile(job.id,i+1,files[i],previous,total,role);previous+=files[i].size;}
    await api("/api/start/"+job.id,{});$("uploadText").textContent="FLAIR-уточнение запущено; PACNI будет отдельной операцией.";
  }finally{uploading=false;$("upload").hidden=true;await refresh();enabled();}
}
async function openFollowupReport(summary){
  if(!summary)return;
  const r=await api("/api/report/"+summary.id);showReport(r,true);tab("reports");
}
async function runRowScore(ready){
  if(followupBusy())throw Error("Сначала завершите активные и ожидающие задачи.");
  if(!ready?.score_ready)throw Error("Нет проверенной статистики FLAIR.");
  if(!confirm("Рассчитать DunedinPACNI по сохранённой статистике? МРТ и нейросети не обрабатываются повторно."))return;
  catalogBusy=true;enabled();
  try{const j=await api("/api/score/"+ready.id,{confirm:true});selectedJob=j.id;}
  finally{catalogBusy=false;await refresh();enabled();}
}
function table(parent,headers,rows){
  const t=node("table"),h=node("thead"),tr=node("tr");
  for(const x of headers)tr.append(node("th",x));h.append(tr);t.append(h);const b=node("tbody");
  for(const row of rows){const r=node("tr");for(const x of row)r.append(node("td",x));b.append(r);}t.append(b);parent.append(t);
}
function reportType(r){
  if(!r)return "unknown";
  if(Object.prototype.hasOwnProperty.call(r,"report_type"))return typeof r.report_type==="string"&&r.report_type?r.report_type:"unknown";
  return Object.prototype.hasOwnProperty.call(methodNames,r.method)?"brain_age":"unknown";
}
function reportTypeName(r){const type=reportType(r);return type==="brain_age"?((r.score_protocol==="morphometry_only"||r.operation==="flair_refine")?"Морфометрия мозга":"Биовозраст мозга"):type==="unknown"?"Неизвестный тип":type;}
function sameReportType(a,b){return !!a&&!!b&&a.id!==b.id&&reportType(a)==="brain_age"&&reportType(a)===reportType(b);}
function reportAction(r){
  if(currentReport?.serverCopy&&currentReport.id===r.id)return "hide";
  if(comparisonReport?.id===r.id)return "uncompare";
  return sameReportType(currentReport,r)?"compare":"show";
}
function hideReport(){
  reportRequest++;currentReport=null;comparisonReport=null;
  $("detail").hidden=true;clear("metrics");clear("reportComparison");$("reportComparison").hidden=true;
  $("metrics").hidden=false;$("detailTitle").textContent="";$("saved").textContent="";
  renderReportList();enabled();
}
function renderReportList(){
  clear("reportList");
  for(const r of state.reports){
    const row=node("div");row.className="report";
    const info=node("div");info.className="report-info";
    info.append(node("strong",(methodNames[r.method]||r.method||"Отчёт")+" · "+(r.exam_date||"—")),node("p","Расчёт: "+(r.finished_utc||"—")+(reportType(r)==="brain_age"?" · PACNI "+fmt(r.pacni):"")+" · "+(r.status||"—")));
    const type=node("span",reportTypeName(r));type.className="report-type";
    const action=reportAction(r),labels={show:"Показать",hide:"Скрыть",compare:"Сравнить",uncompare:"Убрать сравнение"};
    const b=node("button",labels[action]);b.type="button";b.className="report-action";
    const active=action==="hide"||action==="uncompare";
    b.classList.toggle("report-active",active);b.setAttribute("aria-pressed",String(active));
    b.addEventListener("click",safe(()=>selectServerReport(r.id)));
    row.append(info,type,b);$("reportList").append(row);
  }
  if(!state.reports.length)$("reportList").append(node("p","Серверных отчётов пока нет."));
}
async function selectServerReport(id){
  const summary=state.reports.find(r=>r.id===id);if(!summary)return;
  const action=reportAction(summary);
  if(action==="hide"){hideReport();return;}
  if(action==="uncompare"){reportRequest++;comparisonReport=null;renderReportComparison();renderReportList();return;}
  const ticket=++reportRequest,base=currentReport;
  const r=await api("/api/report/"+id);
  if(ticket!==reportRequest||!state.reports.some(x=>x.id===id))return;
  if(r.id!==id||reportType(r)!==reportType(summary))throw Error("Тип или идентификатор отчёта изменился. Обновите список.");
  if(action==="compare"){
    if(currentReport!==base||!sameReportType(base,r))return;
    comparisonReport=r;renderReportComparison();renderReportList();
  }else showReport(r,true);
}
function reportComparisonRows(a,b){
  const finite=x=>typeof x==="number"&&Number.isFinite(x);
  const values=(label,x,y)=>{const d=finite(x)&&finite(y)?y-x:null;return [label,x,y,d,d!==null&&x!==0?100*d/Math.abs(x):null];};
  const union=(x,y)=>[...new Set([...Object.keys(x||{}),...Object.keys(y||{})])];
  const ag=a.morphometry?.global||{},bg=b.morphometry?.global||{};
  const cortex=r=>Object.fromEntries((r.morphometry?.cortex||[]).flatMap(x=>["thickness_mm","area_mm2","gray_mm3"].map(k=>[JSON.stringify([x.region,x.hemisphere,k]),x[k]])));
  const ac=cortex(a),bc=cortex(b),ca=a.morphometry?.aseg_mm3||{},cb=b.morphometry?.aseg_mm3||{};
  const feature=r=>Object.fromEntries((r.features||[]).map(x=>[x.feature,x]));
  const af=feature(a),bf=feature(b);
  const fieldNames={thickness_mm:"толщина, мм",area_mm2:"площадь, мм²",gray_mm3:"объём, мм³"};
  return {global:[values("DunedinPACNI",a.pacni,b.pacni),...union(ag,bg).map(k=>values(metricNames[k]||k,ag[k],bg[k]))],
    cortex:union(ac,bc).map(k=>{const [region,side,field]=JSON.parse(k);return values(region+" · "+side+" · "+fieldNames[field],ac[k],bc[k]);}),
    aseg:union(ca,cb).map(k=>values(k,ca[k],cb[k])),
    features:union(af,bf).map(k=>{const x=af[k],y=bf[k],unit=x?.unit||y?.unit||"";return values(k+(unit?" · "+unit:""),x?.value,x&&y&&x.unit!==y.unit?null:y?.value);})};
}
function renderReportComparison(){
  const p=$("reportComparison");clear("reportComparison");
  const a=currentReport,b=comparisonReport,show=sameReportType(a,b);
  p.hidden=!show;$("metrics").hidden=show;$("reportActionsLabel").hidden=!show;
  if(!show)return;
  const title=r=>(methodNames[r.method]||r.method||"Отчёт")+" · "+(r.exam_date||"—");
  p.append(node("h3","Сравнение отчётов · "+reportTypeName(a)));
  p.append(node("p","A — "+title(a)+" | "+(a.finished_utc||"—")));
  p.append(node("p","B — "+title(b)+" | "+(b.finished_utc||"—")));
  p.append(node("p","Структурный QC: A — "+(a.structural_qc||"—")+", B — "+(b.structural_qc||"—")+". Визуальный QC: A — "+(a.visual_qc||"—")+", B — "+(b.visual_qc||"—")+"."));
  const identity=(x,y)=>x&&y?(x===y?"совпадает":"различается"):"не подтверждено";
  p.append(node("p","Исходные данные: "+identity(a.source_sha256,b.source_sha256)+" · Веса: "+identity(a.weight_sha256,b.weight_sha256)+" · FreeSurfer морфометрия: "+identity(a.freesurfer_image_id,b.freesurfer_image_id)+" · R: "+identity(a.r_image_id,b.r_image_id)+"."));
  const fs=r=>r.flair_refinement?.status||"исторический, не зарегистрировано";
  p.append(node("p","3D FLAIR: A — "+fs(a)+"; B — "+fs(b)+". Источник FLAIR: "+identity(a.flair_refinement?.source_sha256,b.flair_refinement?.source_sha256)+". Протоколы без FLAIR не эквивалентны уточнённым."));
  const note=node("p",(a.study_id!==b.study_id||a.exam_date!==b.exam_date?"Разные исследования или даты. ":"")+"Δ = B − A; % = Δ / |A| × 100. Пропущенные значения и деление на ноль показаны как «—». PACNI — темп старения, не возраст в годах. Сравнение не доказывает клиническую эквивалентность.");
  note.className="muted";p.append(note);
  const rows=reportComparisonRows(a,b),headers=["Метрика","A","B","Δ","Δ, %"],render=(where,data)=>table(where,headers,data.map(([name,...nums])=>[name,...nums.map(fmt)]));
  render(p,rows.global);
  for(const [label,data] of [["Региональная морфометрия",rows.cortex],["Структуры ASEG",rows.aseg],["Признаки DunedinPACNI",rows.features]]){
    if(!data.length)continue;const d=node("details");d.append(node("summary",label));render(d,data);p.append(d);
  }
}
function showReport(r,server){
  reportRequest++;comparisonReport=null;currentReport={...r,serverCopy:server};$("detail").hidden=false;
  renderReportComparison();renderReportList();
  $("detailTitle").textContent=(methodNames[r.method]||r.method)+" · "+r.exam_date;
  clear("metrics");$("saved").textContent="";
  const p=$("metrics");
  if(reportType(r)!=="brain_age"){
    p.append(node("p","Тип: "+reportTypeName(r)+". Специализированный просмотр и сравнение для этого типа пока не реализованы. Доступен исходный JSON."));
    $("remove").hidden=!server;enabled();return;
  }
  p.append(node("p","Дата обследования: "+r.exam_date+" | Начало расчёта: "+r.started_utc+" | Завершение: "+r.finished_utc));
  p.append(node("h2","DunedinPACNI: "+fmt(r.pacni)));
  if(r.batch_id)p.append(node("p","Серия "+r.batch_id.slice(0,8)+" · эксперимент "+r.batch_index+" из "+r.batch_total));
  p.append(node("p",r.flair_refinement?.status==="applied"?"3D FLAIR: уточнение выполнено · "+(r.score_protocol==="flair_refined_synthetic_t1_experimental"?"синтетическое T1, экспериментальный протокол":"измеренное T1, исследовательский протокол"):r.flair_refinement?"3D FLAIR: уточнение не подтверждено; PACNI не рассчитывается.":"Исторический расчёт: уточнение 3D FLAIR не зарегистрировано; исследовательский результат."));
  p.append(node("p","Статус: "+r.status+" · Структурный QC: "+r.structural_qc+" · Без GWR · Визуальный QC: не выполнен"));
  if(r.source_inventory)p.append(node("p","Каталог серии: "+r.source_inventory.catalog_id+" · рекомендация: "+(methodNames[r.source_inventory.series.recommendation]||"ручная проверка")+" · локальная проверка заголовков, не QC изображения."));
  if(r.morphometry_stats_status)p.append(node("p",r.morphometry_stats_status==="retained"?"Статистика морфометрии сохранена с контрольными SHA-256; это не допуск PACNI.":"Не удалось сохранить отдельную копию статистики морфометрии."));
  if(r.identity_binding==="operator_confirmed_map"||r.flair_refinement?.identity_binding==="operator_confirmed_map")p.append(node("p","Происхождение: "+(r.identity_binding==="operator_confirmed_map"?"основная серия; ":"")+(r.flair_refinement?.identity_binding==="operator_confirmed_map"?"FLAIR; ":"")+"привязка восстановлена по карте и подтверждению оператора. Старый ключ не проверен."));
  if(r.reason)p.append(node("p",r.reason));
  if(r.reconstruction)p.append(node("p","Синтетическое МРТ: "+(r.reconstruction.available?"сохранено на VDS":"серверная копия удалена")+" · "+(r.reconstruction.bytes/1024**2).toFixed(1)+" МиБ · "+r.reconstruction.filename));
  for(const variant of ["T2","FLAIR"]){const info=r.additional_reconstructions?.[variant],status=r.additional_output_status?.[variant];if(info)p.append(node("p","Синтетический "+variant+": "+(info.available?"сохранён на VDS":"копия удалена")+" · "+(info.bytes/1024**2).toFixed(1)+" МиБ"));else if(status)p.append(node("p","Синтетический "+variant+": "+status.status+"; не сохранён."));}
  if(r.reconstruction_error)p.append(node("p","Не удалось сохранить синтетический том; временные файлы оставлены на VDS."));
  if(r.clinical_aseg_stats)p.append(node("p","ASeg: "+r.clinical_aseg_stats.status+(r.clinical_aseg_stats.error?" · "+r.clinical_aseg_stats.error:"")));
  if(r.clinical_work_retained)p.append(node("p","Рабочие файлы Clinical сохранены для повторного расчёта статистики; удаляются вместе с задачей."));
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
  const previousActive=state.active;
  state=await api("/api/state");if(selectedJob===previousActive&&state.active)selectedJob=state.active;csrf=state.csrf;$("connection").textContent="VDS подключён";$("connectionMenu").dataset.connected="true";
  if(catalog&&!scanning&&!catalogBusy&&!uploading&&!exporting&&(renderedArtifacts!==artifactSignature(studyArtifacts(state.reports,studyId),state.reports)||renderedSources!==JSON.stringify((state.sources||[]).filter(s=>s.study_id===studyId))))renderInventory();
  if(currentReport?.serverCopy&&!state.reports.some(r=>r.id===currentReport.id))hideReport();
  else if(comparisonReport&&!state.reports.some(r=>r.id===comparisonReport.id)){reportRequest++;comparisonReport=null;renderReportComparison();}
  renderReportList();
  const old=selectedJob||$("jobs").value;clear("jobs");$("jobs").add(new Option("Выбрать задачу",""));
  for(const j of state.jobs)$("jobs").add(new Option((j.operation==="flair_refine"?"3D FLAIR · ":j.operation==="pacni_score"?"PACNI · ":"")+(methodNames[j.method]||j.action||"Задача")+" · "+j.state+" · "+j.created_utc,j.id));
  $("jobs").value=state.jobs.some(x=>x.id===old)?old:(state.active||state.jobs[0]?.id||"");selectedJob=$("jobs").value;
  $("active").textContent=state.interrupted?"Есть прерванная задача. Проверьте контейнеры, затем удалите её.":state.active?"Активная задача: "+state.active:"Нет активной задачи";
  renderBatchStatus();enabled();await jobOutput();
  const model=state.jobs.find(x=>x.kind==="model"&&x.state!=="running");
  if(model&&model.id!==modelOutputId){
    const id=model.id,output=(await api("/api/output/"+id)).output;
    if(state.jobs.find(x=>x.kind==="model"&&x.state!=="running")?.id===id){
      modelInventory=model.state==="command_exited"?parseModelInventory(output):null;modelOutputId=id;
    }
  }
  if(!model){modelInventory=null;modelOutputId="";}
  renderModelInventory(modelInventory,state.jobs.find(x=>x.kind==="model"&&x.state==="running"),model);
  enabled();
}
function parseModelInventory(output){
  const line=output.split(/\r?\n/).findLast(x=>x.startsWith("MODEL_INVENTORY "));
  if(!line)return null;
  try{
    const data=JSON.parse(line.slice("MODEL_INVENTORY ".length));
    if(data.version!==1||!data.rows||typeof data.rows!=="object")return null;
    return data;
  }catch(_){return null;}
}
function modelSize(bytes){
  if(!Number.isFinite(bytes)||bytes<=0)return "";
  return bytes>=1e9?(bytes/1e9).toLocaleString("ru-RU",{maximumFractionDigits:2})+" ГБ":(bytes/1e6).toLocaleString("ru-RU",{maximumFractionDigits:1})+" МБ";
}
function renderModelInventory(inventory,running,latest){
  const labels={present:"Загружено",missing:"Не установлено",partial:"Частично загружено",unverified:"Не проверено",unknown:"Нет данных"};
  const targets={"download-super":"super_weights","delete-super":"super_weights","install-synthsr-image":"synth_image","delete-synthsr-image":"synth_image","download-synthsr-weights":"synth_weights","delete-synthsr":"synth_weights","restore-fs82-image":"fs82_image","install-runtime":"fs82_image","delete-fs82-image":"fs82_image"};
  for(const key of ["super_image","super_weights","synth_image","synth_weights","fs74_image","fs82_image","r_image"]){
    const pill=$("model-"+key),item=inventory?.rows?.[key],active=running&&(targets[running.action]===key||(running.action==="prepare-synthsr"&&key.startsWith("synth_")));
    const status=active?"busy":item?.state||"unknown";
    pill.dataset.state=status;
    pill.textContent=active?"Выполняется":(labels[status]||labels.unknown)+(modelSize(item?.bytes)?" · "+modelSize(item.bytes):"");
  }
  $("modelOutput").textContent=running?"Выполняется операция. Прогресс — в разделе «Вычисления на VDS».":inventory?("Свободно на диске проекта: "+(modelSize(inventory.free_bytes)||"нет данных")+" · проверено "+(latest?.finished_utc?new Date(latest.finished_utc).toLocaleString("ru-RU"):"")):"Нет актуальной проверки. Нажмите «Проверить модели».";
}
function renderBatchStatus(){
  const panel=$("batchStatus");clear("batchStatus");
  const recent=state.jobs.find(j=>j.id===state.active&&j.batch_id)||state.jobs.find(j=>j.state==="queued")||state.jobs.find(j=>j.batch_id);
  panel.hidden=!recent;if(!recent)return;
  const rows=state.jobs.filter(j=>j.batch_id===recent.batch_id).sort((a,b)=>a.batch_index-b.batch_index);
  const labels={queued:"В очереди",running:"Выполняется",complete:"Готово",pacni_blocked:"Без PACNI",failed:"Ошибка",interrupted:"Прервано"};
  panel.append(node("h3","Серия экспериментов · "+recent.batch_id.slice(0,8)));
  const terminal=rows.filter(j=>["complete","pacni_blocked","failed"].includes(j.state)).length;
  panel.append(node("p","Завершено задач: "+terminal+" из "+recent.batch_total+". Удалённые задачи не отображаются."));
  for(const j of rows){
    const row=node("div");row.className="batch-job";
    const phase=j.pipeline_progress?.stage;
    row.append(node("span",j.batch_index+". "+(methodNames[j.method]||j.method)+" · "+(labels[j.state]||j.state)+(j.state==="running"&&phase?" · "+(pipelineLabels[phase]||phase):"")));
    const show=node("button","Статус");show.type="button";show.addEventListener("click",safe(async()=>{$("jobs").value=j.id;selectedJob=j.id;enabled();await jobOutput();}));row.append(show);panel.append(row);
  }
  if(!state.active&&rows.some(j=>j.state==="queued"))panel.append(node("p","Очередь приостановлена. Проверьте диагностику, ресурсы и отсутствие активных контейнеров перед возобновлением."));
}
$("queueResume").addEventListener("click",safe(async()=>{
  if($("queueResume").disabled||$("queueResume").hidden||!confirm("Возобновить оставшиеся эксперименты на VDS?"))return;
  const data=await api("/api/queue-resume",{confirm:true});if(data.job)selectedJob=data.job.id;await refresh();
}));
function modelProgress(output,job){
  if(!job||job.kind!=="model"||!["install-runtime","restore-fs82-image","download-super"].includes(job.action))return null;
  const lines=output.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,"").split(/[\r\n]+/);
  const running=job.state==="running", exited=job.state==="command_exited", bars=[];
  let stage="Ожидание запуска",detail="";
  if(["install-runtime","restore-fs82-image"].includes(job.action)){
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
function modelTaskView(output,job){
  if(!job||job.kind!=="model")return null;
  if(job.state==="failed")return {stage:"Ошибка операции. Откройте диагностику."};
  if(job.state!=="running"&&job.state!=="command_exited")return {stage:"Операция остановлена"};
  if(job.state==="command_exited")return {stage:"Операция завершена. Проверьте статус компонентов.",value:1,max:1};
  const action=job.action;
  const parsed=modelProgress(output,job);
  if(parsed){const bar=parsed.bars[parsed.bars.length-1];return {stage:parsed.stage,value:bar?.value,max:bar?.max,detail:parsed.detail};}
  const phases=[...output.matchAll(/MODEL_STAGE (download|build|weights-verify|runtime-verify)/g)];
  const last=phases.at(-1)?.[1];
  if(["prepare-synthsr","install-synthsr-image","download-synthsr-weights"].includes(action)){
    const plan=action==="prepare-synthsr"?["download","weights-verify","build","runtime-verify"]:action==="install-synthsr-image"?["build","runtime-verify"]:["download","weights-verify"];
    const inferred=last||(/Building SynthSR|^#\d+ |Collecting tensorflow/m.test(output)?"build":/Downloading SynthSR archive/.test(output)?"download":null);
    const index=plan.indexOf(inferred);
    if(index>=0)return {stage:"Этап "+(index+1)+" из "+plan.length+" · "+({download:"Загрузка весов",build:"Сборка Docker-образа","weights-verify":"Проверка SHA-256 весов","runtime-verify":"Проверка runtime"}[inferred]),detail:"Шкала по этапам, не по времени.",value:index,max:plan.length};
    return {stage:"Подготовка SynthSR"};
  }
  return {stage:action==="status"?"Проверка компонентов":action.startsWith("delete-")?"Проверка и удаление выбранного компонента":"Подготовка окружения"};
}
function renderModelProgress(output,job){
  const progress=modelTaskView(output,job);
  if(!progress)return false;
  clear("bars");
  if(job.state==="running"||progress.value!==undefined){
    const p=node("progress");
    p.setAttribute("aria-label",progress.stage);
    if(progress.value!==undefined){p.max=progress.max;p.value=progress.value;}
    $("bars").append(p);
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

const pipelineLabels={prepare:"Подготовка окружения",input:"Проверка и конвертация снимков",synthesis:"Нейросетевая реконструкция",morphometry:"Морфометрия FreeSurfer",qc:"Проверка морфометрии",score:"Расчёт DunedinPACNI",publish:"Сохранение результата"};
function pipelineView(j){
  if(!j||j.kind==="model"||!["queued","running","complete","pacni_blocked","failed","interrupted"].includes(j.state))return null;
  if(j.state==="queued")return {label:"В очереди",detail:"Исходные данные подготовлены; расчёт ещё не начат."};
  if(j.operation==="flair_refine"&&j.state==="pacni_blocked"&&state.reports.some(r=>r.id===j.id&&r.score_ready===true))return {label:"3D FLAIR: уточнение завершено",value:1,max:1,detail:"Статистика сохранена. PACNI можно рассчитать отдельно в каталоге."};
  const phase=j.pipeline_progress,plan=phase?.stages;
  const index=Array.isArray(plan)?plan.indexOf(phase.stage):-1;
  const terminal=j.state!=="running";
  if(j.state==="complete")return {label:"Обработка завершена"+(j.scratch_removed===false?" · Проверьте сохранение и очистку":""),
    value:Array.isArray(plan)&&plan.length?plan.length:1,max:Array.isArray(plan)&&plan.length?plan.length:1,detail:"Отчёт готов."};
  if(terminal)return {label:j.state==="pacni_blocked"?"Обработка завершена без подтверждённого PACNI":j.state==="failed"?"Ошибка обработки":"Обработка прервана",detail:(index>=0?"Последний отмеченный этап: "+(pipelineLabels[phase.stage]||"Обработка")+". ":"")+"Откройте диагностику или отчёт."};
  if(index<0)return {label:"Обработка на VDS",detail:"Текущий этап пока неизвестен.",active:true};
  return {label:"Этап "+(index+1)+" из "+plan.length+" · "+(pipelineLabels[phase.stage]||"Обработка"),
    value:index,max:plan.length,active:true,detail:"Завершено этапов: "+index+" из "+plan.length+". Шкала не отражает долю времени."};
}
function renderPipelinePanel(id,j){
  const panel=$(id),v=pipelineView(j);
  clear(id);panel.hidden=!v;if(!v)return;
  panel.append(node("strong",v.label));
  if(v.value!==undefined){
    const p=node("progress");p.max=v.max;p.value=v.value;p.setAttribute("aria-label","Завершённые этапы обработки");panel.append(p);
  }
  if(v.active){
    const p=node("progress");p.setAttribute("aria-label","Текущий этап выполняется; точный процент неизвестен");panel.append(p);
  }
  panel.append(node("p",v.detail));
}

async function jobOutput(){
  if(!selectedJob){renderPipelinePanel("pipelineProgress",null);clear("bars");$("output").textContent="";$("stage").textContent="";return;}
  const j=state.jobs.find(x=>x.id===selectedJob);
  renderPipelinePanel("pipelineProgress",j);
  const data=await api("/api/output/"+selectedJob);$("output").textContent=data.output;
  if(!renderModelProgress(data.output,j))progressBars(data.output);if(j&&["complete","pacni_blocked"].includes(j.state))$("stage").textContent=(j.operation==="flair_refine"&&state.reports.some(r=>r.id===j.id&&r.score_ready===true)?"Уточнение FLAIR завершено. PACNI ещё не запрошен.":"Расчёт завершён: "+j.state+". Откройте вкладку отчётов.")+(j.scratch_removed===false?" Временные файлы ещё не удалены; проверьте задачу.":"");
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

async function digestBlob(blob){
  const digest=await crypto.subtle.digest("SHA-256",await blob.arrayBuffer());
  return Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,"0")).join("");
}
async function saveVerifiedReconstruction(dir,filename,blob,info){
  if(blob.size!==info.bytes||await digestBlob(blob)!==info.sha256)throw Error("Проверка SHA-256 синтетического МРТ не прошла.");
  let existing;
  try{existing=await dir.getFileHandle(filename);}catch(e){if(e.name!=="NotFoundError")throw e;}
  if(existing){
    const file=await existing.getFile();
    if(file.size!==info.bytes||await digestBlob(file)!==info.sha256)throw Error("Файл с таким именем уже существует и отличается. Перезапись запрещена.");
    return;
  }
  const h=await dir.getFileHandle(filename,{create:true}),w=await h.createWritable();
  try{await w.write(blob);await w.close();}catch(e){await w.abort().catch(()=>{});throw e;}
  const file=await h.getFile();
  if(file.size!==info.bytes||await digestBlob(file)!==info.sha256)throw Error("Записанный файл не прошёл проверку SHA-256.");
}
async function fetchReconstruction(r,signal){
  const info=r.reconstruction,variant=r.variant||"";
  if(variant&&(!["T2","FLAIR"].includes(variant)||!["supersynth","supersynth_isolated"].includes(r.method)))throw Error("Некорректный контраст синтетического файла.");
  if(!validId(r.id)||!["supersynth","supersynth_isolated","synthsr","clinical","clinical_fs74"].includes(r.method)||!info||info.available!==true||info.filename!==r.method+"-"+r.id+(variant?"-"+variant:"")+".nii.gz"||
     !Number.isSafeInteger(info.bytes)||info.bytes<1||info.bytes>256*1024**2||!/^[a-f0-9]{64}$/.test(info.sha256))throw Error("Некорректное описание синтетического файла.");
  const response=await fetch("/api/reconstruction/"+r.id+(variant?"/"+variant:""),{cache:"no-store",signal});
  if(!response.ok||Number(response.headers.get("Content-Length"))!==info.bytes)throw Error("Синтетическое МРТ недоступно или размер изменился.");
  const blob=await response.blob();
  if(blob.size!==info.bytes||await digestBlob(blob)!==info.sha256)throw Error("Проверка SHA-256 синтетического МРТ не прошла.");
  return blob;
}
async function downloadReconstruction(r){
  const blob=await fetchReconstruction(r),url=URL.createObjectURL(blob);
  try{
    const a=node("a");a.href=url;a.download=r.reconstruction.filename;document.body.append(a);
    try{a.click();}finally{a.remove();}
    $("catalogStatus").textContent="Файл проверен и передан браузеру для скачивания: "+r.reconstruction.filename;
  }finally{setTimeout(()=>URL.revokeObjectURL(url),60000);}
}
async function exportReconstruction(r,root){
    const info=r.reconstruction,blob=await fetchReconstruction(r);
    const dir=await root.getDirectoryHandle("DunedinPACNI-synthetic",{create:true});
    await saveVerifiedReconstruction(dir,info.filename,blob,info);
    const sidecar=JSON.stringify({StudyDate:r.exam_date,SeriesDescription:r.method+" synthetic T1",ImageType:["DERIVED","SYNTHETIC"],Synthetic:true,
      DunedinPACNI:{synthetic:true,job_id:r.id,study_id:r.study_id,method:r.method,source_sha256:r.source_sha256,weight_sha256:r.weight_sha256,sha256:info.sha256}},null,2);
    const name=info.filename.replace(/\.nii\.gz$/,".json");
    try{const h=await dir.getFileHandle(name);if(await(await h.getFile()).text()!==sidecar)throw Error("Существующий JSON происхождения отличается; не перезаписываем.");}
    catch(e){if(e.name!=="NotFoundError")throw e;await writeFile(dir,name,sidecar);}
    $("saved").textContent=$("catalogStatus").textContent="Синтетическое МРТ сохранено и проверено: DunedinPACNI-synthetic/"+info.filename+". Повторно выберите папку для обновления каталога.";

}
async function artifactAction(id,action,variant=null){
  if(scanning||uploading||catalogBusy||exporting)return;
  const report=studyArtifacts(state.reports,studyId).find(r=>r.id===id);
  const summary=variant&&report?{...report,variant,reconstruction:report.additional_reconstructions?.[variant]}:report;
  if(!summary?.reconstruction?.available||variant&&!["T2","FLAIR"].includes(variant))throw Error("Серверная копия больше недоступна.");
  if(action==="delete"&&!confirm("Удалить только синтетический том "+summary.reconstruction.filename+" с VDS? Отчёт и локальные файлы сохранятся. Сначала скачайте том, если он нужен."))return;
  if(action==="view"){await openViewer(summary);return;}
  catalogBusy=true;exporting=action==="download";enabled();
  try{
    if(action==="download"){await downloadReconstruction(summary);}
    else if(action==="delete"){
      await api("/api/reconstruction-delete/"+id+(variant?"/"+variant:""),{confirm:"DELETE"});
      if(currentReport?.id===id)showReport(await api("/api/report/"+id),true);
      $("catalogStatus").textContent="Серверная копия синтетического МРТ удалена.";
    }else{
      const r=await api("/api/report/"+id);
      if(r.id!==id||r.study_id!==summary.study_id||!(variant?r.additional_reconstructions?.[variant]:r.reconstruction)?.available)throw Error("Серверная копия больше недоступна.");
      if(action==="open"){showReport(r,true);tab("reports");}
    }
  }catch(e){if(e.name!=="AbortError")throw e;}
  finally{catalogBusy=false;exporting=false;enabled();await refresh();}
}
$("saveReconstruction").addEventListener("click",safe(async()=>{
  if($("saveReconstruction").disabled)return;
  const r=currentReport,root=folder;
  catalogBusy=true;exporting=true;enabled();
  try{await exportReconstruction(r,root);}finally{catalogBusy=false;exporting=false;enabled();}
}));
$("deleteReconstruction").addEventListener("click",safe(async()=>{
  if($("deleteReconstruction").disabled)return;
  const r=currentReport;
  if(!confirm("Удалить только синтетический том на VDS? Сначала сохраните его локально. Отчёт и локальные файлы останутся."))return;
  catalogBusy=true;enabled();
  try{await api("/api/reconstruction-delete/"+r.id,{confirm:"DELETE"});showReport(await api("/api/report/"+r.id),true);$("saved").textContent="Серверная копия синтетического МРТ удалена.";}
  finally{catalogBusy=false;enabled();await refresh();}
}));

$("download").addEventListener("click",()=>{if(!currentReport)return;const r={...currentReport};delete r.serverCopy;const url=URL.createObjectURL(new Blob([JSON.stringify(r,null,2)],{type:"application/json"}));const a=node("a");a.href=url;a.download="report-"+r.id+".json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
async function remove(id){if(catalogBusy||exporting)return;if(prompt("Удалить серверную копию и временные файлы? Введите DELETE")!=="DELETE")return;await api("/api/delete/"+id,{confirm:"DELETE"});await refresh();}
$("remove").addEventListener("click",safe(async()=>{if(currentReport?.serverCopy)await remove(currentReport.id);}));
$("discard").addEventListener("click",safe(async()=>{if(selectedJob)await remove(selectedJob);}));
for(const b of document.querySelectorAll("[data-model]"))b.addEventListener("click",safe(async()=>{
  if(b.disabled||b.hidden)return;
  const action=b.dataset.model;
  if(action==="restore-fs82-image"){if(prompt("Восстановить исторический образ FreeSurfer 8.2 (~41,2 ГБ)? Старые методы останутся отключены. Введите RESTORE FS82")!=="RESTORE FS82")return;}
  else if(action==="delete-fs82-image"){if(prompt("Удалить только полный образ FreeSurfer 8.2 после проверок? Отчёты, МРТ, FS7.4.1 и веса сохраняются. Введите DELETE FS82")!=="DELETE FS82")return;}
  else if(action.startsWith("delete-")){if(prompt("Удалить только выбранные веса/образ? Введите DELETE")!=="DELETE")return;}
  else if(action!=="status"&&!confirm("Запустить "+action+" на VDS? Убедитесь в наличии диска и RAM."))return;
  const j=await api("/api/model",{action,confirm:action==="delete-fs82-image"?"DELETE FS82":action==="restore-fs82-image"?"RESTORE FS82":true});selectedJob=j.id;await refresh();
}));
// Shared information control: pointer hover, keyboard focus, tap/click, Escape.
function bindInfoWidgets(doc){
  const controls=[];
  for(const root of doc.querySelectorAll(".info-widget")){
    const trigger=root.querySelector(".info-trigger"),panel=root.querySelector(".info-panel");
    let hovered=false,focused=false,pinned=false,dismissed=false;
    const render=()=>{
      const visible=!dismissed&&(hovered||focused||pinned);
      panel.hidden=!visible;
      trigger.setAttribute("aria-expanded",String(visible));
    };
    const close=()=>{pinned=false;dismissed=true;render();};
    controls.push({root,close});
    root.addEventListener("pointerenter",e=>{if(e.pointerType==="mouse"||e.pointerType==="pen"){hovered=true;dismissed=false;render();}});
    root.addEventListener("pointerleave",()=>{hovered=false;if(!focused&&!pinned)dismissed=false;render();});
    trigger.addEventListener("focus",()=>{focused=trigger.matches(":focus-visible");if(focused)dismissed=false;render();});
    root.addEventListener("focusout",e=>{if(!root.contains(e.relatedTarget)){focused=false;pinned=false;render();}});
    trigger.addEventListener("click",()=>{
      if(pinned){close();return;}
      for(const other of controls)if(other.root!==root)other.close();
      pinned=true;dismissed=false;render();
    });
    root.addEventListener("keydown",e=>{if(e.key==="Escape"&&!panel.hidden){close();e.stopPropagation();}});
    render();
  }
  doc.addEventListener("pointerdown",e=>{for(const control of controls)if(!control.root.contains(e.target))control.close();});
  doc.addEventListener("keydown",e=>{if(e.key==="Escape")for(const control of controls)control.close();});
}
bindInfoWidgets(document);
$("helpCopy").addEventListener("click",safe(async()=>{
  const text="Инструкция Biodata Brain Cloud. Объясни пользователю работу приложения по этой справке, не делай медицинских выводов и не запрашивай персональные данные.\n\n"+$("helpContent").innerText;
  try{await navigator.clipboard.writeText(text);$("helpCopyStatus").textContent="Справка скопирована; снимки, отчёты и личные данные не включены.";$("helpFallback").hidden=true;}
  catch(_){$("helpFallback").hidden=false;$("helpFallback").value=text;$("helpFallback").focus();$("helpFallback").select();$("helpCopyStatus").textContent="Автоматическое копирование недоступно. Нажмите Ctrl+C или скопируйте выделенный текст вручную.";}
}));
if(!window.showDirectoryPicker){$("pick").disabled=true;$("compat").textContent="Доступ к локальному диску требует поддерживаемого Chromium и HTTPS/localhost.";$("compat").hidden=false;}
(async function poll(){
  try{
    if(!uploading)await refresh();
    if(!catalogListReady&&!scanning&&!uploading&&!catalogBusy&&!libraryBatchBusy){
      catalogBusy=true;enabled();
      try{await loadCatalogList();}catch(e){$("catalogListStatus").textContent="Не удалось загрузить каталоги; повторим при следующем подключении.";$("catalogListStatus").hidden=false;error(e);}
      finally{catalogBusy=false;enabled();}
    }
  }catch(e){$("connection").textContent="Нет связи с VDS";$("connectionMenu").dataset.connected="false";error(e);}
  setTimeout(poll,5000);
})();
