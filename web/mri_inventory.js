/* Local, bounded header inventory. No network or pixel decoding. Patient ID/issuer are used locally only. */
"use strict";
const MRIInventory=(()=>{
const LIMIT=2*1024*1024, UID=/^[0-9]+(?:\.[0-9]+)+$/, MR="1.2.840.10008.5.1.4.1.1.4";
const longVR=new Set(["OB","OD","OF","OL","OV","OW","SQ","SV","UC","UN","UR","UT","UV"]);
const shortVR=new Set(["AE","AS","AT","CS","DA","DS","DT","FD","FL","IS","LO","LT","PN","SH","SL","SS","ST","TM","UI","UL","US"]);
const fields={"00100020":"patientId","00100021":"issuer","00080016":"sopClass","00080018":"sop","00080020":"date","00080060":"modality","00180015":"bodyPart","00080008":"imageType","0008103e":"description","00181030":"protocol","00180024":"sequence","00180023":"acquisition","00180010":"agent","00180050":"thickness","00180088":"spacing","00180080":"tr","00180081":"te","00180082":"ti","00200011":"seriesNumber","0020000d":"study","0020000e":"series","00200052":"frame","00200032":"position","00200037":"orientation","00280008":"frames","00280010":"rows","00280011":"cols","00280030":"pixel"};
const finite=(x)=>typeof x==="number"&&Number.isFinite(x);
const positive=(x)=>finite(x)&&x>0;
const number=x=>typeof x==="string"&&x.trim()!==""&&Number.isFinite(Number(x))?Number(x):null;
const vector=(s,n)=>{const a=String(s||"").split("\\").map(number);return a.length===n&&a.every(finite)?a:null;};
const round=x=>Math.round(x*1000)/1000;
const equal=(a,b,tol=.001)=>a&&b&&a.length===b.length&&a.every((x,i)=>Math.abs(x-b[i])<=tol);
function dateValue(s){
  const m=String(s||"").match(/^(\d{4})-?(\d{2})-?(\d{2})$/);
  if(!m)return null;
  const iso=m.slice(1).join("-"),d=new Date(iso+"T00:00:00Z");
  return Number.isFinite(d.getTime())&&d.toISOString().slice(0,10)===iso?iso:null;
}
function sequenceType(...values){
  const s=values.filter(x=>typeof x==="string").join(" ").toLowerCase();
  if(/locali[sz]er|scout|survey|dwi|diffusion|(?:^|[^a-z])adc|swi|t2star|t2\*|bold|fmri|dti|field.?map|tof|angio|perfusion|(?:^|[^a-z])asl|mosaic/.test(s))return "other";
  if(/flair/.test(s))return "FLAIR";
  const t1=/t1|mprage|mp.rage|bravo|spgr|mdeft|3d.?ir/.test(s),t2=/t2/.test(s);
  return t1===t2?"unknown":t1?"T1":"T2";
}
// Conservative aliases: TIRM alone is not specific to CSF suppression.
function flairHint(values,tr,te,ti){
  const s=values.filter(x=>typeof x==="string").join(" ").toLowerCase();
  if(sequenceType(...values)==="other")return "none";
  if(/flair/.test(s))return "named";
  const dark=/dark[\s_-]*fluid/.test(s),tirm=/(?:^|[^a-z0-9])tirm(?:$|[^a-z0-9])/.test(s);
  const timing=tr>=4000&&te>=60&&ti>=1500;
  if(dark&&timing)return "dark_fluid_timing";
  if(tirm&&timing)return "tirm_long_ti";
  if(dark||tirm)return "review_alias";
  return "none";
}
function resolvedContrast(values,hint){
  const old=sequenceType(...values);
  return ["unknown","T2"].includes(old)&&hint==="dark_fluid_timing"?"FLAIR":old;
}
function bounded(x,max=100000){return typeof x==="number"&&Number.isFinite(x)&&x>=0&&x<=max?x:null;}
function uniform(headers,fn){
  const values=headers.map(fn);
  return values.length&&values.every(x=>x===values[0])?values[0]:null;
}
function dicomDetails(headers){
  const ms=k=>uniform(headers,h=>bounded(number(h[k])));
  const tr=ms("tr"),te=ms("te"),ti=ms("ti");
  const hint=uniform(headers,h=>flairHint([h.description,h.protocol,h.sequence,h.imageType],tr,te,ti))||"none";
  const n=uniform(headers,h=>bounded(number(h.seriesNumber),2147483647));
  const counts=headers.map(h=>h.frames?number(h.frames):1);
  const frames=counts.every(n=>Number.isSafeInteger(n)&&n>=1)?bounded(counts.reduce((a,b)=>a+b,0),1000000):null;
  const encoding=headers.every(h=>h.sopClass===MR)?"classic_mr":headers.every(h=>h.sopClass==="1.2.840.10008.5.1.4.1.1.4.1")?"enhanced_mr":"other_dicom";
  return {version:2,encoding,series_number:Number.isInteger(n)?n:null,tr_ms:tr,te_ms:te,ti_ms:ti,declared_spacing_mm:uniform(headers,h=>bounded(number(h.spacing),10000)),frame_count:frames,flair_hint:hint};
}
function niftiDetails(meta){
  // BIDS sidecar timing is in seconds; absence is unknown, never guessed.
  const sec=k=>bounded(typeof meta[k]==="number"?meta[k]*1000:null);
  const tr=sec("RepetitionTime"),te=sec("EchoTime"),ti=sec("InversionTime");
  const vals=[meta.SeriesDescription,meta.ProtocolName,meta.SequenceName,meta.PulseSequenceDetails];
  return {version:2,encoding:"nifti",series_number:Number.isInteger(meta.SeriesNumber)?bounded(meta.SeriesNumber,2147483647):null,tr_ms:tr,te_ms:te,ti_ms:ti,declared_spacing_mm:bounded(meta.SpacingBetweenSlices,10000),frame_count:null,flair_hint:flairHint(vals,tr,te,ti)};
}
function agentStatus(s){
  if(typeof s!=="string"||!s.trim())return "unknown";
  const v=s.trim();
  if(/^(none|no|without contrast|no contrast)$/i.test(v))return "absent";
  return /^(n\/a|unknown|0|not applicable)$/i.test(v)?"unknown":"documented";
}
function parseDicom(bytes,fileSize=bytes.byteLength){
  const b=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes),v=new DataView(b.buffer,b.byteOffset,b.byteLength);
  const text=(p,n)=>String.fromCharCode(...b.subarray(p,p+n)).replace(/[\0 ]+$/g,"").trim();
  const fail=()=>{throw Error("Unsupported or incomplete DICOM header");};
  const check=(p,n)=>{if(!Number.isSafeInteger(p)||n<0||p+n>b.length)fail();};
  let steps=0;
  function header(p,little,explicit){
    if(++steps>100000)fail();check(p,8);
    const g=v.getUint16(p,little),e=v.getUint16(p+2,little),tag=g.toString(16).padStart(4,"0")+e.toString(16).padStart(4,"0");
    let len,start,vr="";
    if(g===0xfffe||!explicit){len=v.getUint32(p+4,little);start=p+8;}
    else{
      vr=text(p+4,2);
      if(longVR.has(vr)){check(p,12);if(v.getUint16(p+6,little)!==0)fail();len=v.getUint32(p+8,little);start=p+12;}
      else if(shortVR.has(vr)){len=v.getUint16(p+6,little);start=p+8;}
      else fail();
    }
    return {tag,len,start,vr};
  }
  function skipUndefined(p,little,explicit,end,depth){
    if(depth>16)fail();
    while(p<b.length){
      const h=header(p,little,explicit);
      if(h.tag===end){if(h.len!==0)fail();return h.start;}
      if(end==="fffee0dd"&&h.tag!=="fffee000")fail();
      if(h.tag==="fffee0dd"||h.tag==="fffee00d")fail();
      if(h.len===0xffffffff)p=skipUndefined(h.start,little,explicit,h.tag==="fffee000"?"fffee00d":"fffee0dd",depth+1);
      else{check(h.start,h.len);p=h.start+h.len;}
    }
    fail();
  }
  function dataset(p,little,explicit){
    const out={};
    while(p<b.length){
      const h=header(p,little,explicit);
      if(h.tag==="7fe00010"){
        if(h.len!==0xffffffff&&(h.len===0||h.start+h.len>fileSize))fail();
        if(!UID.test(out.study||"")||!UID.test(out.series||"")||!UID.test(out.sop||""))fail();
        return out;
      }
      if(h.tag.startsWith("fffe"))fail();
      if(h.len===0xffffffff){p=skipUndefined(h.start,little,explicit,"fffee0dd",0);continue;}
      check(h.start,h.len);
      const key=fields[h.tag];
      if(key){
        if(Object.hasOwn(out,key))fail();
        if(key==="rows"||key==="cols"){if(h.len!==2)fail();out[key]=v.getUint16(h.start,little);}
        else{if(h.len>4096)fail();out[key]=text(h.start,h.len);}
      }
      p=h.start+h.len;
    }
    fail();
  }
  if(b.length>=132&&text(128,4)==="DICM"){
    let p=132,ts="";
    while(p+8<=b.length&&v.getUint16(p,true)===2){
      const h=header(p,true,true);check(h.start,h.len);
      if(h.tag==="00020010"){if(h.len>128)fail();ts=text(h.start,h.len);}
      p=h.start+h.len;
    }
    if(ts==="1.2.840.10008.1.2")return dataset(p,true,false);
    if(ts==="1.2.840.10008.1.2.2")return dataset(p,false,true);
    if(ts==="1.2.840.10008.1.2.1"||ts==="1.2.840.10008.1.2.5"||/^1\.2\.840\.10008\.1\.2\.4\.\d+$/.test(ts))return dataset(p,true,true);
    fail();
  }
  // Old exports without Part 10 preamble: try only validated little-endian datasets.
  for(const explicit of [true,false]){try{return dataset(0,true,explicit);}catch(_){steps=0;}}
  fail();
}
async function dicomHeader(file){
  for(const limit of [128*1024,LIMIT]){
    try{return parseDicom(new Uint8Array(await file.slice(0,limit).arrayBuffer()),file.size);}
    catch(e){if(file.size<=limit||limit===LIMIT)throw e;}
  }
}
function niftiHeader(bytes){
  const b=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes),v=new DataView(b.buffer,b.byteOffset,b.byteLength);
  if(b.length<348)throw Error("Short NIfTI header");
  const little=v.getInt32(0,true)===348;
  if(v.getInt32(0,little)!==348||String.fromCharCode(...b.subarray(344,348))!=="n+1\0")throw Error("Only single-file NIfTI-1 supported");
  const rank=v.getInt16(40,little),dims=Array.from({length:7},(_,i)=>v.getInt16(42+i*2,little));
  if(rank<3||rank>7||dims.slice(0,rank).some(x=>x<1)||dims.slice(3,rank).some(x=>x!==1))throw Error("Not one 3D volume");
  const units=b[123]&7,scale=1;
  if(units!==2)throw Error("Only explicit millimeter spatial units supported by the cloud worker");
  const voxel=[1,2,3].map(i=>round(Math.abs(v.getFloat32(76+i*4,little))*scale));
  if(!voxel.every(positive))throw Error("Invalid voxel geometry");
  return {shape:dims.slice(0,3),voxel_mm:voxel};
}
async function niftiInfo(file){
  if(!file.name.toLowerCase().endsWith(".gz"))return niftiHeader(new Uint8Array(await file.slice(0,352).arrayBuffer()));
  if(typeof DecompressionStream==="undefined")throw Error("Gzip header reading unavailable");
  const reader=file.stream().pipeThrough(new DecompressionStream("gzip")).getReader(),header=new Uint8Array(352);
  let p=0;
  try{while(p<header.length){const {done,value}=await reader.read();if(done)break;const n=Math.min(value.length,header.length-p);header.set(value.subarray(0,n),p);p+=n;}}
  finally{await reader.cancel().catch(()=>{});}
  return niftiHeader(header.subarray(0,p));
}
const base=()=>({exam_date:null,contrast:"unknown",agent:"unknown",acquisition:"unknown",shape:null,voxel_mm:null,thickness_mm:null,quality:"unknown",recommendation:null,reason:"metadata_missing",selectable:false});
function classify(m){
  if(!m.shape||!m.voxel_mm)return m;
  if(m.shape.some(n=>n<8)||m.shape.reduce((a,b)=>a*b,1)>512**3||m.shape.some((n,i)=>n*m.voxel_mm[i]<90))
    return {...m,reason:"coverage_or_dimensions",selectable:false};
  if(m.contrast==="other")return {...m,reason:"non_anatomical",selectable:false};
  const high=Math.max(...m.voxel_mm,m.thickness_mm||0)<=1.2&&Math.max(...m.voxel_mm)/Math.min(...m.voxel_mm)<=1.3;
  if(m.contrast==="T1"&&m.acquisition==="3D"&&high&&m.agent!=="documented")
    return {...m,quality:"native_candidate",recommendation:"native",reason:"high_resolution",selectable:true};
  if(["T1","T2","FLAIR"].includes(m.contrast)&&(!high||m.acquisition==="2D"||m.contrast!=="T1"))
    return {...m,quality:"restoration_candidate",recommendation:"supersynth",reason:"resolution_or_contrast",selectable:true};
  return {...m,reason:"manual_review",selectable:true};
}
function syntheticEvidence(...values){
  // Derived/secondary alone is not evidence of neural synthesis.
  const strings=values.flat().filter(x=>typeof x==="string");
  return strings.some(x=>/(?:^|[/\\])clinical(?:_fs74)?-[0-9a-f]{32}\.nii(?:\.gz)?$/i.test(x))||
    /(?:^|[^a-z0-9])(?:super[ _-]?synth|synth[ _-]?sr|synth[ _-]?t1|synthetic)(?:$|[^a-z0-9])/i.test(strings.join(" "));
}
function analyzeDicom(headers){
  const m=base(),first=headers[0];if(!first)return m;
  const all=fn=>headers.every(fn),unique=fn=>new Set(headers.map(fn));
  const dates=unique(x=>dateValue(x.date));
  const details=dicomDetails(headers);
  m.header_details=details;
  const contrast=unique(x=>resolvedContrast([x.description,x.protocol,x.sequence,x.imageType],details.flair_hint));
  const agents=unique(x=>agentStatus(x.agent));
  Object.assign(m,{exam_date:dates.size===1?[...dates][0]:null,contrast:contrast.size===1?[...contrast][0]:"unknown",
    agent:agents.size===1?[...agents][0]:"unknown",acquisition:all(x=>x.acquisition===first.acquisition)&&["2D","3D"].includes(first.acquisition)?first.acquisition:"unknown"});
  if(headers.some(x=>syntheticEvidence(x.imageType,x.description,x.protocol,x.sequence)))return {...m,synthetic:true,reason:"derived_source"};
  if(!all(x=>x.sopClass===MR&&x.modality==="MR"&&(!x.frames||number(x.frames)===1)&&!/mosaic|derived|secondary/i.test(x.imageType||"")))
    return {...m,reason:"unsupported_dicom"};
  if(!all(x=>x.study===first.study&&x.series===first.series&&x.frame===first.frame&&x.acquisition===first.acquisition&&x.rows===first.rows&&x.cols===first.cols)||
    dates.size>1||contrast.size>1||agents.size>1||unique(x=>x.sop).size!==headers.length||
    ["tr","te","ti","thickness","spacing"].some(k=>unique(x=>number(x[k])).size>1))
    return {...m,reason:"heterogeneous"};
  const pix=vector(first.pixel,2),ori=vector(first.orientation,6),origin=vector(first.position,3);
  if(!pix||!pix.every(positive)||!ori||!origin||!positive(first.rows)||!positive(first.cols)||headers.length<2)
    return {...m,reason:"geometry_missing"};
  const a=ori.slice(0,3),b=ori.slice(3),dot=(x,y)=>x.reduce((s,n,i)=>s+n*y[i],0);
  if(Math.abs(dot(a,b))>.001||Math.abs(dot(a,a)-1)>.001||Math.abs(dot(b,b)-1)>.001)
    return {...m,reason:"heterogeneous"};
  const normal=[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],positions=[];
  for(const h of headers){
    const p=vector(h.position,3);
    if(!p||!equal(vector(h.pixel,2),pix)||!equal(vector(h.orientation,6),ori))return {...m,reason:"heterogeneous"};
    const delta=p.map((n,i)=>n-origin[i]),z=dot(delta,normal);
    if(Math.hypot(...delta.map((n,i)=>n-z*normal[i]))>.5)return {...m,reason:"heterogeneous"};
    positions.push(z);
  }
  positions.sort((a,b)=>a-b);
  const gaps=positions.slice(1).map((z,i)=>z-positions[i]),sorted=[...gaps].sort((a,b)=>a-b),step=sorted[Math.floor(sorted.length/2)];
  const declared=number(first.spacing),thickness=number(first.thickness);
  if(!positive(step)||gaps.some(g=>g<=.05||Math.abs(g-step)>Math.max(.1,step*.05))||
    (positive(declared)&&Math.abs(declared-step)>Math.max(.1,step*.05)))return {...m,reason:"duplicate_or_gap"};
  Object.assign(m,{shape:[first.cols,first.rows,headers.length],voxel_mm:[round(pix[1]),round(pix[0]),round(step)],thickness_mm:positive(thickness)?round(thickness):null});
  if(!m.voxel_mm.every(positive))return {...m,reason:"geometry_missing"};
  if(m.acquisition==="2D"&&!m.thickness_mm)return {...m,reason:"geometry_missing"};
  return classify(m);
}
function analyzeNifti(geometry,meta={},filename=""){
  const details=niftiDetails(meta);
  const m={...base(),...geometry,header_details:details,exam_date:dateValue(meta.StudyDate),contrast:resolvedContrast([meta.SeriesDescription,meta.ProtocolName,meta.SequenceName,meta.PulseSequenceDetails],details.flair_hint),agent:agentStatus(meta.ContrastBolusAgent),
    acquisition:["2D","3D"].includes(meta.MRAcquisitionType)?meta.MRAcquisitionType:"unknown",thickness_mm:positive(meta.SliceThickness)?round(meta.SliceThickness):null};
  if(meta.Synthetic===true||meta.DunedinPACNI?.synthetic===true||syntheticEvidence(filename,meta.ImageType,meta.SeriesDescription,meta.ProtocolName))return {...m,synthetic:true,reason:"derived_source"};
  if(/derived|secondary|synthsr|supersynth/i.test([meta.ImageType,meta.SeriesDescription,meta.ProtocolName].flat().join(" ")))return {...m,reason:"derived_source"};
  // Sidecar is not proof of original acquisition or image quality; no green if provenance unknown.
  return classify(m);
}

function patientIdentity(headers){
  if(!headers.length)return {identity:null,mixed:false};
  const ids=new Set(headers.filter(h=>h.patientId).map(h=>JSON.stringify([h.patientId,h.issuer||""])));
  const mixed=ids.size>1;
  if(mixed||ids.size!==1||headers.some(h=>!h.patientId))return {identity:null,mixed};
  return {identity:JSON.parse([...ids][0]),mixed:false};
}
async function localMac(message,storage,webCrypto){
  try{
    // Installation-local secret: never send PatientID, issuer, or key to VDS.
    const name="pacni.patient-key.v1";
    let hex=storage.getItem(name);
    if(!/^[a-f0-9]{64}$/.test(hex||"")){
      hex=Array.from(webCrypto.getRandomValues(new Uint8Array(32)),x=>x.toString(16).padStart(2,"0")).join("");
      storage.setItem(name,hex);
    }
    const raw=Uint8Array.from(hex.match(/../g),x=>parseInt(x,16));
    const key=await webCrypto.subtle.importKey("raw",raw,{name:"HMAC",hash:"SHA-256"},false,["sign"]);
    const mac=await webCrypto.subtle.sign("HMAC",key,new TextEncoder().encode(message));
    return Array.from(new Uint8Array(mac).slice(0,16),x=>x.toString(16).padStart(2,"0")).join("");
  }catch(_){return null;}
}
async function patientCode(identity,studyId,storage,webCrypto){
  if(!identity)return null;
  // Without an issuing authority, do not assert cross-study patient linkage.
  return localMac(JSON.stringify(["pacni-v1",identity[0],identity[1]||"",identity[1]?"":studyId]),storage,webCrypto);
}
async function studyCode(uid,storage,webCrypto){
  if(typeof uid!=="string"||!UID.test(uid)||uid.length>64)return null;
  return localMac(JSON.stringify(["pacni-study-v1",uid]),storage,webCrypto);
}
function matchCatalog(saved,mapping,scanned,additive=false){
  // The local mapping is never used to open paths. Compare it to a fresh scan.
  // Match exact relative file sets AND all structured series metadata.
  if(!mapping||mapping.schema!==1||mapping.study_id!==saved.study_id||mapping.catalog_id!==saved.catalog_id||
      mapping.homogeneity!==saved.homogeneity||!Array.isArray(mapping.series)||!Array.isArray(saved.series)||
      mapping.series.length!==saved.series.length||(!additive&&scanned.length!==saved.series.length)||scanned.length<saved.series.length)return null;
  const keys=["format","count","exam_date","contrast","agent","acquisition","shape","voxel_mm","thickness_mm","quality","recommendation","reason","selectable"];
  const same=(a,b)=>a&&b&&Boolean(a.synthetic)===Boolean(b.synthetic)&&keys.every(k=>JSON.stringify(a[k])===JSON.stringify(b[k]));
  // A v1 alias correction may be displayed as a candidate, but cannot rewrite
  // registered classification. Require all other core metadata to match.
  const equalDetails=(a,b)=>a&&b&&Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>a[k]===b[k]);
  const compatible=(row,old)=>{
    if(old.header_details&&!equalDetails(row.header_details,old.header_details))return false;
    if(same(row,old))return true;
    const hint=row.header_details?.flair_hint;
    if(hint!=="dark_fluid_timing"||row.contrast!=="FLAIR"||!["unknown","T2"].includes(old.contrast)||Boolean(row.synthetic)!==Boolean(old.synthetic))return false;
    const changed=new Set(["contrast","quality","recommendation","reason"]);
    if(!keys.filter(k=>!changed.has(k)).every(k=>JSON.stringify(row[k])===JSON.stringify(old[k])))return false;
    const legacy=classify({...row,contrast:old.contrast,quality:"unknown",recommendation:null,reason:"metadata_missing"});
    return ["quality","recommendation","reason"].every(k=>row[k]===old[k]||legacy[k]===old[k])&&
      (row.reason===old.reason||(row.reason==="resolution_or_contrast"&&["manual_review","resolution_or_contrast"].includes(old.reason)));
  };
  const files=r=>Array.isArray(r?.files)&&r.files.length===r.count&&r.files.every(x=>typeof x==="string")&&new Set(r.files).size===r.files.length?JSON.stringify([...r.files].sort()):null;
  const ids=new Set(),byFiles=new Map();
  for(const row of mapping.series){
    const original=saved.series.find(x=>x.series_id===row?.series_id);
    const f=files(row);
    if(!f||!original||!same(row,original)||original.header_details&&!equalDetails(row.header_details,original.header_details)||ids.has(row.series_id)||byFiles.has(f))return null;
    ids.add(row.series_id);byFiles.set(f,original);
  }
  const matches=[],scannedFiles=new Set();
  for(const row of scanned){
    const f=files(row),original=byFiles.get(f);
    if(!f||scannedFiles.has(f))return null;
    scannedFiles.add(f);
    if(!original){if(!additive)return null;matches.push(null);continue;}
    if(!compatible(row,original)||original.size_bytes!==undefined&&row.size_bytes!==original.size_bytes)return null;
    matches.push(original.series_id);byFiles.delete(f);
  }
  return byFiles.size===0?matches:null;
}

// A lost origin-local key is not grounds to discard historical study IDs.
// Recovery is a local, explicitly attested mapping, not a cryptographic
// assertion of the former patient identity. Require a fresh full-map match.
function recoveryBinding(saved,current,mapping,scanned){
  const valid=x=>typeof x==="string"&&/^[a-f0-9]{32}$/.test(x);
  if(!saved||!current||!mapping||!valid(saved.study_id)||!valid(saved.catalog_id)||
     current.study_id!==saved.study_id||saved.homogeneity!=="single_study"||current.homogeneity!=="single_study"||
     !valid(current.study_code)||!matchCatalog(saved,mapping,scanned,true))return null;
  if(!saved.patient_code&&!saved.study_code)return null;
  for(const key of ["patient_code","study_code"]){
    if(saved[key]&&(!valid(saved[key])||!valid(current[key])||mapping[key]!==saved[key]))return null;
  }
  return JSON.stringify([1,saved.study_id,saved.catalog_id,saved.patient_code||null,saved.study_code||null,current.patient_code||null,current.study_code]);
}
function authorizeRecovery(binding,storage,allowConfirm,ask){
  if(!binding)return false;
  const data=JSON.parse(binding),name="pacni.identity-recovery.v1."+data[1];
  try{if(storage.getItem(name)===binding)return true;}catch(_){}
  if(!allowConfirm||!ask())return false;
  try{storage.setItem(name,binding);}catch(_){}
  return true;
}

// Project only previously verified rows in their original server order.
// Caller must first verify identity/homogeneity and obtain non-null matchCatalog
// output with additive=true. Unmatched new files are excluded, never assigned IDs.
function registeredChoices(saved,scanned,matches){
  if(!Array.isArray(matches)||matches.length!==scanned.length)throw Error("Invalid verified mapping");
  const byId=new Map();
  for(let i=0;i<matches.length;i++){
    const id=matches[i];
    if(id===null)continue;
    if(byId.has(id))throw Error("Duplicate verified series");
    byId.set(id,scanned[i]);
  }
  if(byId.size!==saved.series.length||saved.series.some(row=>!byId.has(row.series_id)))throw Error("Incomplete verified mapping");
  return saved.series.map(old=>{const current=byId.get(old.series_id);return {...current,...old,header_details:current.header_details||old.header_details};});
}

// Library browsing is local-only. Study UID is a grouping key, not a patient
// identity, and is never sent to the server or rendered in the overview.
function libraryModality(value){
  const v=String(value||"").trim().toUpperCase();
  return ["MR","CT","PT","NM","US","CR","DX","MG","XA","RF","SC"].includes(v)?v:"unknown";
}
function libraryRegion(value){
  const s=String(value||"").trim().toLowerCase().replace(/[_-]/g," ");
  const hits=[];
  if(/\b(brain|head|skull|cranial|cerebrum|pituitary|sella|neurocranium)\b|головн|гипофиз|череп|мозг/.test(s))hits.push("brain");
  if(/\b(neck|cervical soft tissue|thyroid)\b|щитовид|мягкие ткани шеи/.test(s))hits.push("neck");
  if(/\b(spine|spinal|cspine|tspine|lspine|cervical spine|thoracic spine|lumbar|sacrum|vertebra)\b|позвоноч|пояснич|крестец/.test(s))hits.push("spine");
  if(/\b(chest|thorax|lung|pulmonary|mediastinum|heart|cardiac)\b|грудн|легк|лёгк|сердц/.test(s))hits.push("chest");
  if(/\b(abdomen|abdominal|abdom(en)?pelvis|liver|hepatic|pancreas|kidney|renal|mrcp|bowel|enterography)\b|брюш|печен|печён|поджелуд|почек|кишеч/.test(s))hits.push("abdomen");
  if(/\b(pelvis|pelvic|prostate|uterus|rectum|hip)\b|малый таз|малого таза|простат|матк/.test(s))hits.push("pelvis");
  if(/\b(knee|ankle|foot|hand|wrist|elbow|shoulder|extremity|limb|femur|tibia)\b|колен|голеностоп|плечев|локтев|кисть|стопа/.test(s))hits.push("limb");
  if(/\b(whole ?body|wholebody)\b|всё тело|все тело/.test(s))hits.push("wholebody");
  return hits.length===1?hits[0]:hits.length>1?"multiple":"unknown";
}
function libraryHeader(headers){
  const regions=new Set(headers.map(h=>{
    const explicit=libraryRegion(h.bodyPart);
    return explicit!=="unknown"?explicit:libraryRegion([h.description,h.protocol].filter(Boolean).join(" "));
  }).filter(x=>x!=="unknown"));
  const modalities=new Set(headers.map(h=>libraryModality(h.modality)));
  return {region:regions.size===1?[...regions][0]:regions.size>1?"multiple":"unknown",
    modality:modalities.size===1?[...modalities][0]:"unknown"};
}
function libraryGroups(rows){
  const map=new Map();
  for(const row of rows){
    if(!map.has(row.libraryKey))map.set(row.libraryKey,[]);
    map.get(row.libraryKey).push(row);
  }
  return [...map.values()].map(series=>{
    const dates=[...new Set(series.map(r=>r.exam_date).filter(Boolean))].sort();
    const modalities=[...new Set(series.map(r=>r.libraryModality||"unknown"))].sort();
    const regions=[...new Set(series.map(r=>r.libraryRegion||"unknown"))].sort();
    const known=regions.filter(x=>x!=="unknown");
    const sections=known.length>1?regions.map(region=>({region,series:series.filter(r=>(r.libraryRegion||"unknown")===region)})):[{region:null,series}];
    const flair=series.filter(r=>!r.synthetic&&(r.contrast==="FLAIR"||(r.header_details?.flair_hint&&r.header_details.flair_hint!=="none")));
    const flair3d=flair.filter(r=>r.contrast==="FLAIR"&&r.libraryModality==="MR"&&r.selectable&&!r.synthetic&&r.acquisition==="3D"&&Array.isArray(r.voxel_mm)&&r.voxel_mm.every(x=>Number.isFinite(x)&&x>0&&x<=1.5)&&Number.isFinite(r.thickness_mm)&&r.thickness_mm>0&&r.thickness_mm<=1.5);
    const conflict=series.some(r=>r.libraryConflict)||dates.length>1,unverified=series.some(r=>r.libraryUnverified);
    const pairs=conflict||unverified?0:series.filter(r=>r.contrast==="T1"&&r.selectable&&!r.synthetic&&r.libraryModality==="MR"&&r.exam_date).reduce((n,r)=>n+flair3d.filter(b=>b!==r&&b.exam_date===r.exam_date).length,0);
    const flair_summary={flair_2d:flair.filter(r=>r.acquisition==="2D").length,flair_3d:flair3d.length,flair_other:flair.filter(r=>r.acquisition!=="2D").length-flair3d.length,pairs};
    return {series,dates,modalities,regions,sections,flairCount:flair.length,flair3dCount:flair3d.length,flair_summary,conflict,
      unverified:series.some(r=>r.libraryUnverified)};
  }).sort((a,b)=>(b.dates[0]||"").localeCompare(a.dates[0]||""));
}
function libraryFolder(group,all,dirs,marked=new Set()){
  if(group.conflict||group.unverified||group.modalities.some(x=>x!=="MR")||
    group.regions.some(x=>!["brain","unknown"].includes(x)))return null;
  const paths=group.series.flatMap(r=>r.paths);
  if(!paths.length)return null;
  const foreignAt=prefix=>all.filter(g=>g!==group&&g.series.some(r=>r.paths.some(x=>x.startsWith(prefix))));
  // A pre-existing study marker takes precedence over a convenient parent.
  // Never pick a replacement directory when existing identity is ambiguous.
  const intersecting=[...marked].filter(prefix=>prefix&&paths.some(x=>x.startsWith(prefix)));
  const candidates=intersecting.filter(prefix=>paths.every(x=>x.startsWith(prefix))&&dirs.has(prefix)&&
    !foreignAt(prefix).some(g=>!g.unverified)&&
    ![...marked].some(other=>other!==prefix&&other.startsWith(prefix)));
  if(intersecting.length)return candidates.length===1?dirs.get(candidates[0]):null;
  const parts=paths[0].split("/").slice(0,-1);
  for(let i=1;i<=parts.length;i++){
    const prefix=parts.slice(0,i).join("/")+"/";
    if(!paths.every(x=>x.startsWith(prefix)))continue;
    const foreign=foreignAt(prefix);
    if(!foreign.length&&dirs.has(prefix)&&![...marked].some(other=>other.startsWith(prefix)))return dirs.get(prefix);
    // Standalone NIfTI/unreadable content is not proven to be part of this
    // examination. Without an existing marker, never guess its study root.
    if(foreign.some(g=>g.unverified))return null;
  }
  return null;
}
// A matching date is NOT identity evidence. Only a verified existing
// mapping can suppress a discovery as already registered. Ambiguous copies
// remain in a separate review bucket and cannot be registered from it.
function reconcileLibrary(groups,registered,evidence,complete=true){
  const matched=new Map(),fresh=[],uncertain=[];
  const within=(group,prefix)=>group.series.every(r=>r.paths.every(path=>path.startsWith(prefix)));
  const intersects=(group,prefix)=>group.series.some(r=>r.paths.some(path=>path.startsWith(prefix)));
  for(const group of groups){
    const hits=evidence.filter(e=>e.verified&&within(group,e.prefix));
    const codeHits=group.study_code?registered.filter(r=>r.study_code===group.study_code):[];
    const ids=[...new Set([...hits.map(e=>e.study_id),...codeHits.map(r=>r.study_id)])];
    if(ids.length===1&&!group.conflict&&!evidence.some(e=>e.study_id!==ids[0]&&intersects(group,e.prefix))){
      if(!matched.has(ids[0]))matched.set(ids[0],[]);
      matched.get(ids[0]).push(group);continue;
    }
    // Retain the single-volume NIfTI workflow for an explicitly selected,
    // isolated file without known catalog conflicts. It remains unverified
    // and requires the ordinary explicit registration confirmation.
    const standalone=group.standaloneNifti===true&&group.unverified;
    const possible=registered.some(r=>group.dates.some(d=>(r.exam_dates||[]).includes(d))||(!group.dates.length||!(r.exam_dates||[]).length)&&(!r.study_code||standalone));
    if(ids.length||group.conflict||group.unverified&&!standalone||!complete||possible||evidence.some(e=>intersects(group,e.prefix)))uncertain.push(group);
    else fresh.push(group);
  }
  return {matched,fresh,uncertain};
}
return {parseDicom,dicomHeader,niftiHeader,niftiInfo,analyzeDicom,analyzeNifti,sequenceType,dateValue,base,patientIdentity,patientCode,matchCatalog,syntheticEvidence,libraryModality,libraryRegion,libraryHeader,libraryGroups,libraryFolder,reconcileLibrary,studyCode,registeredChoices,recoveryBinding,authorizeRecovery};
})();
if(typeof module!=="undefined")module.exports=MRIInventory;
