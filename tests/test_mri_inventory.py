import json
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
import cloud_server as server


class BrowserInventoryTests(unittest.TestCase):
    def test_synthetic_headers_and_recommendations(self):
        js = r"""
const assert=require("node:assert/strict");
const I=require(process.argv[1]);
const uid="1.2.840.10008.5.1.4.1.1.4";
function element(g,e,vr,value,explicit=true,little=true){
  const n=typeof value==="number";
  let payload=n?Buffer.alloc(2):Buffer.from(value,"ascii");
  if(n){little?payload.writeUInt16LE(value):payload.writeUInt16BE(value);}
  if(payload.length%2)payload=Buffer.concat([payload,Buffer.from(vr==="UI"?"\0":" ")]);
  const long=["OB","OW","SQ","UN"].includes(vr);
  const h=Buffer.alloc(explicit&&long?12:8);
  const u16=(x,p)=>little?h.writeUInt16LE(x,p):h.writeUInt16BE(x,p);
  const u32=(x,p)=>little?h.writeUInt32LE(x,p):h.writeUInt32BE(x,p);
  u16(g,0);u16(e,2);
  if(explicit){h.write(vr,4,"ascii");long?u32(payload.length,8):u16(payload.length,6);}
  else u32(payload.length,4);
  return Buffer.concat([h,payload]);
}
function fixture(ts,explicit,little,preamble=true){
  const d=(g,e,vr,value)=>element(g,e,vr,value,explicit,little);
  const prefix=Buffer.alloc(132);prefix.write("DICM",128);
  const ds=[d(8,0x16,"UI",uid),d(8,0x18,"UI","1.2.3.4.5"),
    d(8,0x20,"DA","20150712"),d(8,0x60,"CS","MR"),d(8,0x103e,"LO","T1 MPRAGE"),
    d(0x10,0x10,"PN","PRIVATE^SYNTHETIC"),d(0x10,0x20,"LO","TEST_PATIENT"),d(0x10,0x21,"LO","TEST_ISSUER"),d(0x18,0x23,"CS","3D"),d(0x18,0x50,"DS","1"),
    d(0x20,0xd,"UI","1.2.3"),d(0x20,0xe,"UI","1.2.3.4"),d(0x20,0x32,"DS","0\\0\\0"),
    d(0x20,0x37,"DS","1\\0\\0\\0\\1\\0"),d(0x28,0x10,"US",160),d(0x28,0x11,"US",160),
    d(0x28,0x30,"DS","1\\1"),d(0x7fe0,0x10,"OW","00")];
  return Buffer.concat(preamble?[prefix,element(2,0x10,"UI",ts),...ds]:ds);
}
for(const [ts,explicit,little,preamble] of [
 ["1.2.840.10008.1.2.1",true,true,true],["1.2.840.10008.1.2",false,true,true],
 ["1.2.840.10008.1.2.2",true,false,true],["",false,true,false],["",true,true,false]]){
 const bytes=fixture(ts,explicit,little,preamble),h=I.parseDicom(bytes);
 assert.equal(h.rows,160);assert.equal(h.date,"20150712");assert.equal(h.series,"1.2.3.4");
 assert.ok(!JSON.stringify(h).includes("PRIVATE"));
 assert.equal(h.patientId,"TEST_PATIENT");assert.equal(h.issuer,"TEST_ISSUER");
 assert.throws(()=>I.parseDicom(bytes.subarray(0,bytes.length-4)));
}
assert.throws(()=>I.parseDicom(fixture("1.2.840.10008.1.2.1.99",true,true)));
assert.throws(()=>I.parseDicom(Buffer.alloc(132)));
const header=I.parseDicom(fixture("1.2.840.10008.1.2.1",true,true));
const volume=(step,n,extra={})=>Array.from({length:n},(_,i)=>({...header,sop:"1.2.3.4."+i,position:"0\\0\\"+(i*step),thickness:String(step),...extra}));
let hq=volume(1,160);
let meta=I.analyzeDicom(hq);
assert.equal(meta.quality,"native_candidate");assert.equal(meta.recommendation,"native");assert.equal(meta.exam_date,"2015-07-12");
assert.equal(meta.agent,"unknown");
assert.equal(I.analyzeDicom(volume(1,160,{agent:"NONE"})).agent,"absent");
assert.equal(I.analyzeDicom(volume(1,160,{agent:"UNKNOWN"})).agent,"unknown");
meta=I.analyzeDicom(volume(5,32,{acquisition:"2D",description:"T2 TSE"}));
assert.equal(meta.quality,"restoration_candidate");assert.equal(meta.contrast,"T2");assert.deepEqual(meta.voxel_mm,[1,1,5]);
assert.equal(I.analyzeDicom(volume(1,160,{description:"T2 FLAIR"})).contrast,"FLAIR");
const alias=I.analyzeDicom(volume(6.5,24,{acquisition:"2D",description:"Dark Fluid TIRM",tr:"9000",te:"89",ti:"2500",seriesNumber:"3",thickness:"5"}));
assert.equal(alias.contrast,"FLAIR");assert.equal(alias.header_details.flair_hint,"dark_fluid_timing");
assert.equal(alias.header_details.series_number,3);assert.equal(alias.header_details.ti_ms,2500);
assert.deepEqual(alias.voxel_mm,[1,1,6.5]);assert.equal(alias.acquisition,"2D");
assert.equal(I.analyzeDicom(volume(1,160,{description:"TIRM",tr:"4000",te:"25",ti:"150"})).contrast,"unknown");
const tirm=I.analyzeDicom(volume(1,160,{description:"TIRM",tr:"9000",te:"89",ti:"2500"}));assert.equal(tirm.contrast,"unknown");assert.equal(tirm.header_details.flair_hint,"tirm_long_ti");
assert.equal(I.analyzeDicom(volume(1,160,{description:"DWI Dark Fluid",tr:"9000",te:"89",ti:"2500"})).contrast,"other");
const enhanced=I.analyzeDicom(volume(1,1,{sopClass:"1.2.840.10008.5.1.4.1.1.4.1",frames:"160",description:"FLAIR"}));
assert.equal(enhanced.selectable,false);assert.equal(enhanced.header_details.encoding,"enhanced_mr");assert.equal(enhanced.header_details.frame_count,160);
assert.ok(!JSON.stringify(alias.header_details).includes("Dark Fluid"));
assert.equal(I.analyzeDicom(volume(1,160,{description:"DWI T1"})).selectable,false);
assert.equal(I.analyzeDicom(volume(1,160,{agent:"GADOLINIUM"})).quality,"unknown");
assert.equal(I.analyzeDicom(volume(1,160,{agent:"GADOLINIUM"})).agent,"documented");
assert.equal(I.analyzeDicom(volume(1,160,{frames:"3"})).selectable,false);
assert.equal(I.analyzeDicom(volume(1,160,{imageType:"DERIVED\\SECONDARY"})).selectable,false);
let mixed=hq.map(x=>({...x}));mixed[2].series="1.2.8";assert.equal(I.analyzeDicom(mixed).reason,"heterogeneous");
mixed=hq.map(x=>({...x}));mixed[2].date="20150713";assert.equal(I.analyzeDicom(mixed).selectable,false);
mixed=hq.map(x=>({...x}));mixed[2].sop=mixed[1].sop;assert.equal(I.analyzeDicom(mixed).selectable,false);
mixed=hq.filter((_,i)=>i!==90);assert.equal(I.analyzeDicom(mixed).reason,"duplicate_or_gap");
mixed=hq.map(x=>({...x}));mixed[2].position=mixed[1].position;assert.equal(I.analyzeDicom(mixed).reason,"duplicate_or_gap");
mixed=hq.map(x=>({...x}));mixed[2].orientation="0\\1\\0\\1\\0\\0";assert.equal(I.analyzeDicom(mixed).selectable,false);
const nii=Buffer.alloc(352);nii.writeInt32LE(348);nii.writeInt16LE(3,40);
for(let i=0;i<3;i++){nii.writeInt16LE(160,42+2*i);nii.writeFloatLE(1,80+4*i);}
nii[123]=2;nii.write("n+1\0",344);
const geometry=I.niftiHeader(nii);assert.deepEqual(geometry,{shape:[160,160,160],voxel_mm:[1,1,1]});
assert.equal(I.analyzeNifti(geometry).quality,"unknown");
const side=I.analyzeNifti(geometry,{SeriesDescription:"Dark Fluid",RepetitionTime:9,EchoTime:.089,InversionTime:2.5,MRAcquisitionType:"3D"});assert.equal(side.contrast,"FLAIR");assert.equal(side.header_details.te_ms,89);
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"T1",MRAcquisitionType:"3D"}).quality,"native_candidate");
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"SynthSR T1",MRAcquisitionType:"3D"}).selectable,false);
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"SynthSR T1",MRAcquisitionType:"3D"}).synthetic,true);
assert.equal(I.analyzeNifti(geometry,{},"SuperSynth-012345.nii.gz").synthetic,true);
for(const method of ["clinical","clinical_fs74"]){const m=I.analyzeNifti(geometry,{},method+"-"+"a".repeat(32)+".nii.gz");assert.equal(m.synthetic,true);assert.equal(m.selectable,false);}
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"T1",MRAcquisitionType:"3D"},"clinical-scan.nii.gz").synthetic,undefined);
assert.equal(I.analyzeNifti(geometry,{Synthetic:true}).synthetic,true);
assert.equal(I.analyzeNifti(geometry,{DunedinPACNI:{synthetic:true}}).synthetic,true);
assert.equal(I.analyzeNifti(geometry,{ImageType:["DERIVED","SECONDARY"]}).synthetic,undefined);
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"T1",MRAcquisitionType:"3D"},"T1.nii.gz").synthetic,undefined);
assert.equal(I.analyzeDicom(volume(1,160,{description:"SuperSynth T1"})).synthetic,true);
assert.equal(I.analyzeDicom(volume(1,160,{description:"SuperSynth T1"})).selectable,false);
assert.equal(I.analyzeDicom(volume(1,160,{imageType:"DERIVED\\SECONDARY"})).synthetic,undefined);
assert.equal(I.dateValue("20150230"),null);assert.equal(I.dateValue("20150712"),"2015-07-12");
const gzip=require("node:zlib").gzipSync(nii);
(async()=>{
 const file=new Blob([gzip]);Object.defineProperty(file,"name",{value:"test.nii.gz"});
 assert.deepEqual(await I.niftiInfo(file),geometry);
 nii.writeInt16LE(4,40);nii.writeInt16LE(2,48);
 assert.throws(()=>I.niftiHeader(nii));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js")],check=True)

    def test_local_library_groups_and_exclusive_folders(self):
        js=r"""
const assert=require("node:assert/strict"), I=require(process.argv[1]);
const row=(key,date,modality,region,path,extra={})=>({libraryKey:key,exam_date:date,libraryModality:modality,libraryRegion:region,paths:[path],...extra});
const rows=[row("a","2020-01-01","MR","brain","2010/a/1"),row("a","2020-01-01","MR","brain","2010/b/2"),
 row("b","2020-01-01","MR","brain","2011/a/1"),row("c","2021-01-01","CT","abdomen","ct/a/1"),row("c","2021-01-01","CT","chest","ct/b/1"),
 row("d",null,"unknown","unknown","loose.nii",{libraryUnverified:true})];
const groups=I.libraryGroups(rows);
assert.equal(groups.length,4);assert.equal(groups[0].sections.length,2);
assert.equal(groups[1].sections.length,1);assert.equal(groups[2].sections.length,1);
assert.equal(groups[3].unverified,true);
const dirs=new Map([["2010/",{name:"2010"}],["2010/a/",{name:"a"}],["2011/",{name:"2011"}],["ct/",{name:"ct"}]]);
assert.equal(I.libraryFolder(groups[1],groups,dirs).name,"2010");
assert.equal(I.libraryFolder(groups[0],groups,dirs),null);
assert.equal(I.libraryFolder(groups[3],groups,dirs),null);
const loose=I.libraryGroups([...rows,row("f",null,"unknown","unknown","2011/volume.nii",{libraryUnverified:true})]);
assert.equal(I.libraryFolder(loose.find(g=>g.series[0].libraryKey==="b"),loose,dirs),null);
const b=groups.find(g=>g.series[0].libraryKey==="b");
dirs.set("2011/a/",{name:"original"});
assert.equal(I.libraryFolder(b,groups,dirs,new Set(["2011/a/"])).name,"original");
assert.equal(I.libraryFolder(loose.find(g=>g.series[0].libraryKey==="b"),loose,dirs,new Set(["2011/"])).name,"2011");
assert.equal(I.libraryFolder(b,groups,dirs,new Set(["2011/","2011/a/"])).name,"original");
assert.equal(I.libraryFolder(groups[1],groups,dirs,new Set(["2010/a/"])),null);
assert.equal(I.libraryFolder(b,groups,dirs,new Set(["2011/other/"])).name,"original");
const extra=I.libraryGroups([...rows,row("e","2020-02-01","MR","brain","2010/a/extra")]);
assert.equal(I.libraryFolder(extra.find(g=>g.series[0].libraryKey==="a"),extra,dirs),null);
assert.equal(I.libraryHeader([{bodyPart:"ABDOMEN",description:"T1",modality:"MR"}]).region,"abdomen");
assert.equal(I.libraryHeader([{bodyPart:"HEAD",description:"T1",modality:"MR"}]).region,"brain");
assert.equal(I.libraryHeader([{description:"T1 MPRAGE",modality:"MR"}]).region,"unknown");
assert.equal(I.libraryHeader([{bodyPart:"HEAD",modality:"MR"},{bodyPart:"CHEST",modality:"MR"}]).region,"multiple");
assert.equal(I.libraryGroups([row("x","2020-01-01","MR","brain","a/1"),row("x","2020-01-02","MR","brain","a/2")])[0].conflict,true);
const flair=I.libraryGroups([row("x","2020-01-01","MR","brain","a/1",{contrast:"FLAIR",acquisition:"2D",voxel_mm:[1,1,6.5],thickness_mm:5,selectable:true}),
row("x","2020-01-01","MR","brain","a/2",{contrast:"FLAIR",acquisition:"3D",voxel_mm:[1,1,1],thickness_mm:1,selectable:true}),
row("x","2020-01-01","MR","brain","a/3",{contrast:"unknown",acquisition:"3D",header_details:{flair_hint:"tirm_long_ti"},voxel_mm:[1,1,1],thickness_mm:1,selectable:true})])[0];
assert.equal(flair.flairCount,3);assert.equal(flair.flair3dCount,1);
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js")],check=True)
        html=(ROOT/"web"/"index.html").read_text(encoding="utf-8")
        self.assertIn('id="libraryPanel" hidden',html)
        app=(ROOT/"web"/"app.js").read_text(encoding="utf-8")
        self.assertLess(app.index("if(libraryMode||libraryOnly)"),app.index("if(!studyId){dir=await privateDir()"))
        self.assertIn("folder=null;studyId=null;catalog=null;catalogSaved=false;choices=[]",app)

    def test_library_tree_renderer(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),MRIInventory=require(process.argv[1]);
const code=fs.readFileSync(process.argv[2],"utf8");
const start=code.indexOf("const libraryModalities="),end=code.indexOf("async function openFolder(",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert","MRIInventory",String.raw`
const els=new Map();
function node(tag,text){return {tag,textContent:text,children:[],append(...x){this.children.push(...x)},addEventListener(e,fn){this.click=fn}};}
const $=id=>{if(!els.has(id))els.set(id,node(id));return els.get(id);};
const clear=id=>$(id).children=[];
const newGroupNodes=new Map();let activeNewGroup=null,libraryBatchBusy=false;
function parkInventory(){}function mountActiveInventory(){}function flairSummaryText(t){return JSON.stringify(t)}
const displayDate=x=>x;
const safe=fn=>fn;
let scanning=false,uploading=false,catalogBusy=false,exporting=false,calls=[];
async function openFolder(expected,handle){calls.push([expected,handle]);}
`+code.slice(start,end)+String.raw`
const row=(key,region,modality,path,extra={})=>({libraryKey:key,libraryRegion:region,libraryModality:modality,paths:[path],handles:[{}],label:"Series",exam_date:"2020-01-01",contrast:"unknown",acquisition:"unknown",...extra});
const groups=MRIInventory.libraryGroups([row("a","brain","MR","a/1",{contrast:"FLAIR",acquisition:"3D",voxel_mm:[1,1,1],thickness_mm:1,selectable:true}),row("b","abdomen","CT","b/1"),row("b","chest","CT","b/2")]);
const handle={name:"a"};renderLibraryOverview(groups,new Map([["a/",handle]]),0);
const tree=$("libraryTree").children;assert.equal(tree.length,2);
assert.equal(tree[0].tag,"details");assert.match(tree[0].children[0].textContent,/3D FLAIR/);
assert.equal(tree[0].children.filter(x=>x.tag==="details").length,0);
assert.equal(tree[1].children[1].children.filter(x=>x.tag==="details").length,2);
assert.equal(tree[1].children[1].children.some(x=>x.tag==="button"),false);
const open=tree[0].children[1].children.find(x=>x.tag==="button");
renderLibraryOverview(groups,new Map([["a/",handle]]),0,new Set(),new Set([groups[1]]));
assert.equal($("libraryTree").children.length,1);assert.equal($("libraryReviewTree").children.length,1);assert.equal($("libraryReviewPanel").hidden,false);
return (async()=>{await open.click();assert.deepEqual(calls,[[null,handle]]);scanning=true;await open.click();assert.equal(calls.length,1);})();
`);
run(assert,MRIInventory).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js"),str(ROOT/"web"/"app.js")],check=True)

    def test_library_reconciliation_preserves_registered_ids(self):
        js=r"""
const assert=require("node:assert/strict"),I=require(process.argv[1]);
const group=(key,date,path,extra={})=>({series:[{paths:[path]}],dates:[date],key,...extra});
const a=group("a","2020-01-01","old/a.dcm"),n=group("n","2020-01-01","old/a.nii",{unverified:true});
const b=group("b","2020-01-01","copy/b.dcm"),c=group("c","2022-01-01","new/c.dcm");
const registered=[{study_id:"old-id",exam_dates:["2020-01-01"]},{study_id:"absent",exam_dates:["2018-01-01"]}];
const evidence=[{prefix:"old/",study_id:"old-id",verified:true}];
let r=I.reconcileLibrary([a,n,b,c],registered,evidence);
assert.deepEqual(r.matched.get("old-id"),[a,n]);assert.deepEqual(r.fresh,[c]);assert.deepEqual(r.uncertain,[b]);
r=I.reconcileLibrary([a,n,b,c],registered,[{prefix:"old/",study_id:"old-id",verified:false}]);
assert.equal(r.matched.size,0);assert.deepEqual(r.uncertain,[a,n,b]);
r=I.reconcileLibrary([a,c],registered,evidence,false);assert.deepEqual(r.fresh,[]);assert.deepEqual(r.uncertain,[c]);
r=I.reconcileLibrary([a],registered,[...evidence,{prefix:"old/",study_id:"other",verified:true}]);assert.equal(r.matched.size,0);
assert.deepEqual(r.uncertain,[a]);
const undated={...c,dates:[]};r=I.reconcileLibrary([undated],registered,[]);assert.deepEqual(r.uncertain,[undated]);
const singleNifti={...c,standaloneNifti:true,unverified:true};
r=I.reconcileLibrary([singleNifti],registered,[]);assert.deepEqual(r.fresh,[singleNifti]);
const sameDateNifti={...singleNifti,dates:["2020-01-01"]};r=I.reconcileLibrary([sameDateNifti],registered,[]);assert.deepEqual(r.uncertain,[sameDateNifti]);
const undatedNifti={...singleNifti,dates:[]};r=I.reconcileLibrary([undatedNifti],[{...registered[0],study_code:"fingerprint"}],[]);assert.deepEqual(r.uncertain,[undatedNifti]);
r=I.reconcileLibrary([undatedNifti],[],[]);assert.deepEqual(r.fresh,[undatedNifti]);
const copy={...b,study_code:"fingerprint"};
r=I.reconcileLibrary([copy,c],[{...registered[0],study_code:"fingerprint"}],[]);
assert.deepEqual(r.matched.get("old-id"),[copy]);assert.deepEqual(r.fresh,[c]);
r=I.reconcileLibrary([copy],[{...registered[0],study_code:"fingerprint"}],[{prefix:"copy/",study_id:"other",verified:true}]);assert.equal(r.matched.size,0);
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js")],check=True)
        html=(ROOT/"web"/"index.html").read_text(encoding="utf-8")
        self.assertIn("Новые найденные исследования",html)
        self.assertIn('id="catalogSelect" hidden',html)
        self.assertIn('id="registeredTree"',html)
        self.assertLess(html.index('id="catalogReindex"'),html.index('id="libraryPanel"'))

    def test_reconcile_real_versioned_maps_without_server_writes(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),MRIInventory=require(process.argv[1]);
const code=fs.readFileSync(process.argv[2],"utf8");
const start=code.indexOf("async function reconcileScannedLibrary("),end=code.indexOf("function renderDiscoveries(",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert","MRIInventory","crypto",String.raw`
const old="a".repeat(32),revision="b".repeat(32),sid="c".repeat(32);
const meta={series_id:sid,format:"dicom",count:2,exam_date:"2020-01-01",contrast:"T1",agent:"unknown",acquisition:"3D",
 shape:[160,160,160],voxel_mm:[1,1,1],thickness_mm:1,quality:"native_candidate",recommendation:"native",reason:"high_resolution",selectable:true};
const saved={schema:1,study_id:old,catalog_id:revision,homogeneity:"single_study",series:[meta]};
const mapping={...saved,series:[{...meta,files:["series/1","series/2"]}]};
const registered=[{study_id:old,exam_dates:["2020-01-01"]},{study_id:"d".repeat(32),exam_dates:["2018-01-01"]}];
const store=new Map(),window={localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)}};
const validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
const linkedFolders=new Map(),calls=[];
let badMap=false;
async function api(path,body){assert.equal(body,undefined);calls.push(path);return path==="/api/catalogs"?{catalogs:registered,skipped:0}:saved;}
const handle={async getDirectoryHandle(){return {async getFileHandle(name){return {async getFile(){const value=name==="study.json"?{study_id:old}:badMap?{...mapping,catalog_id:"e".repeat(32)}:mapping;const text=JSON.stringify(value);return {size:text.length,async text(){return text;}};}};}};}};
const seriesData=r=>r.meta;
const oldRow={meta,paths:["old/series/2","old/series/1"],libraryKey:"dicom:1.2.3.4",libraryModality:"MR",exam_date:"2020-01-01"};
const freshRow={meta:{...meta,exam_date:"2022-01-01"},paths:["new/series/1","new/series/2"],libraryKey:"dicom:1.2.3.5",libraryModality:"MR",exam_date:"2022-01-01"};
const groups=MRIInventory.libraryGroups([oldRow,freshRow]),dirs=new Map([["old/",handle]]);
`+code.slice(start,end)+String.raw`
return (async()=>{
 let r=await reconcileScannedLibrary(groups,dirs,new Set(["old/"]),[oldRow,freshRow],0);
 assert.equal(r.matched.size,1);assert.equal(r.fresh.length,1);assert.equal(r.uncertain.length,0);assert.equal(linkedFolders.get(old),handle);
 assert.deepEqual(calls,["/api/catalogs","/api/catalog/"+old]);
 badMap=true;r=await reconcileScannedLibrary(groups,dirs,new Set(["old/"]),[oldRow,freshRow],0);
 assert.equal(r.matched.size,0);assert.equal(r.uncertain.length,1);assert.equal(linkedFolders.size,0);
 registered[0].study_code=await MRIInventory.studyCode("1.2.3.4",window.localStorage,crypto);
 r=await reconcileScannedLibrary(groups,new Map(),new Set(),[oldRow,freshRow],0);
 assert.equal(r.matched.size,1);assert.equal(linkedFolders.size,0);
})();
`);
run(assert,MRIInventory,require("node:crypto").webcrypto).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js"),str(ROOT/"web"/"app.js")],check=True)

    def test_compact_information_widgets(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('Исходное исследование<span id="folder"', html)
        self.assertIn('class="section-heading catalog-heading"><h3 id="inventoryTitle"', html)
        self.assertIn('aria-controls="catalogHelp"', html)
        self.assertIn('id="catalogHelp" hidden', html)
        self.assertIn('id="catalogListStatus" class="muted" role="status" hidden', html)
        self.assertIn('id="studyHelp" hidden', html)
        js = r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("function bindInfoWidgets(doc)"),end=code.indexOf("bindInfoWidgets(document);",start);
assert.ok(start>=0&&end>start);
const bind=new Function(code.slice(start,end)+"\nreturn bindInfoWidgets;")();
function element(){
 const events={},attrs={};
 return {events,attrs,hidden:false,focusVisible:false,addEventListener(k,f){(events[k]??=[]).push(f);},
  emit(k,event={}){for(const f of events[k]||[])f(event);},setAttribute(k,v){attrs[k]=v;},
  matches(s){return this.focusVisible;}};
}
function widget(){
 const root=element(),trigger=element(),panel=element();
 root.querySelector=s=>s===".info-trigger"?trigger:panel;
 root.contains=x=>[root,trigger,panel].includes(x);
 return {root,trigger,panel};
}
const a=widget(),b=widget(),doc=element();doc.querySelectorAll=()=>[a.root,b.root];bind(doc);
const isOpen=(w,open)=>{assert.equal(w.panel.hidden,!open);assert.equal(w.trigger.attrs["aria-expanded"],String(open));};
isOpen(a,false);
a.root.emit("pointerenter",{pointerType:"mouse"});isOpen(a,true);
a.root.emit("pointerleave");isOpen(a,false);
a.trigger.focusVisible=true;a.trigger.emit("focus");isOpen(a,true);
a.root.emit("keydown",{key:"Escape",stopPropagation(){}});isOpen(a,false);
a.root.emit("focusout",{relatedTarget:null});isOpen(a,false);
a.trigger.focusVisible=false;a.root.emit("pointerenter",{pointerType:"touch"});isOpen(a,false);
a.trigger.emit("click");isOpen(a,true);
a.root.emit("pointerleave");isOpen(a,true);
b.trigger.emit("click");isOpen(a,false);isOpen(b,true);
b.trigger.emit("click");isOpen(b,false);
a.trigger.emit("click");isOpen(a,true);
doc.emit("pointerdown",{target:{}});isOpen(a,false);
"""
        subprocess.run(["node", "-e", js, str(ROOT / "web" / "app.js")], check=True)

    def test_resolve_registered_folder_from_library_root(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("async function resolveRegisteredFolder("),end=code.indexOf("async function openFolder(",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert",String.raw`
const id="a".repeat(32),other="b".repeat(32);
const validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
const missing=()=>Object.assign(Error("absent"),{name:"NotFoundError"});
function dir(name,marker=null,children=[]){
  const entries=new Map(children.map(c=>[c.name,c]));
  if(marker!==null){
    const text=JSON.stringify({study_id:marker});
    entries.set("DunedinPACNI",{name:"DunedinPACNI",kind:"directory",async getFileHandle(n){assert.equal(n,"study.json");return {async getFile(){return {size:text.length,async text(){return text;}};}};}});
  }
  return {name,kind:"directory",async getDirectoryHandle(n){if(!entries.has(n))throw missing();return entries.get(n);},async *entries(){yield* entries.entries();}};
}
`+code.slice(start,end)+String.raw`
return (async()=>{
 const target=dir("2018",id),sibling=dir("2021",other);
 const root=dir("MRT",other,[sibling,dir("archive",null,[target])]);
 assert.equal(await resolveRegisteredFolder(root,id),target);
 assert.equal(await resolveRegisteredFolder(target,id),target);
 assert.equal(await resolveRegisteredFolder(dir("MRT",null,[target]),id),target);
 await assert.rejects(resolveRegisteredFolder(sibling,id),/не найден/);
 await assert.rejects(resolveRegisteredFolder(dir("MRT",null,[target,dir("copy",id)]),id),/несколько папок/);
 await assert.rejects(resolveRegisteredFolder(root,"invalid"),/Некорректный ID/);
})();
`);
run(assert).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_registered_catalog_browser_helpers(self):
        js = r"""
const assert=require("node:assert/strict");
const fs=require("node:fs");
const I=require(process.argv[1]);
const code=fs.readFileSync(process.argv[2],"utf8");
const start=code.indexOf("function displayDate("),end=code.indexOf("async function loadCatalogList(");
assert.ok(start>=0&&end>start);
const helpers=code.slice(start,end);
const funcs=new Function(helpers+"\nreturn {displayDate,catalogLabel,savedDate};")();
const study="a".repeat(32),revision="b".repeat(32),series="c".repeat(32);
const row={series_id:series,format:"dicom",count:2,exam_date:"2015-07-12",contrast:"T1",agent:"unknown",acquisition:"3D",
 shape:[160,160,160],voxel_mm:[1,1,1],thickness_mm:1,quality:"native_candidate",recommendation:"native",reason:"high_resolution",selectable:true};
const saved={schema:1,study_id:study,catalog_id:revision,homogeneity:"single_study",series:[row]};
const mapping={...saved,series:[{...row,files:["a/1","a/2"],label:"local"}]};
const scanned=[{...row,series_id:"d".repeat(32),files:["a/2","a/1"]}];
assert.deepEqual(I.matchCatalog(saved,mapping,scanned),[series]);
{
const previous={...saved,patient_code:"1".repeat(32)},current={...saved,patient_code:"2".repeat(32),study_code:"3".repeat(32)};
const oldMap={...mapping,patient_code:previous.patient_code};
const binding=I.recoveryBinding(previous,current,oldMap,scanned);
assert.ok(binding);const storage=new Map(),local={getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)};
let prompts=0;assert.equal(I.authorizeRecovery(binding,local,false,()=>{prompts++;return true}),false);
assert.equal(I.authorizeRecovery(binding,local,true,()=>{prompts++;return false}),false);
assert.equal(I.authorizeRecovery(binding,local,true,()=>{prompts++;return true}),true);
assert.equal(I.authorizeRecovery(binding,local,false,()=>{prompts++;return false}),true);assert.equal(prompts,2);
assert.equal(I.recoveryBinding(previous,current,mapping,scanned),null);
assert.equal(I.recoveryBinding(previous,current,oldMap,[{...scanned[0],files:["other/1","other/2"]}]),null);
assert.equal(I.recoveryBinding(previous,{...current,homogeneity:"mixed"},oldMap,scanned),null);
assert.equal(I.recoveryBinding(previous,{...current,patient_code:null},oldMap,scanned),null);
const changed=I.recoveryBinding(previous,{...current,study_code:"4".repeat(32)},oldMap,scanned);
assert.equal(I.authorizeRecovery(changed,local,false,()=>true),false);
}
const added={...scanned[0],series_id:"e".repeat(32),files:["b/1","b/2"],size_bytes:1234};
assert.deepEqual(I.matchCatalog(saved,mapping,[added,{...scanned[0],size_bytes:2048}],true),[null,series]);
const withNew=[{...added,handles:["new"]},{...scanned[0],size_bytes:2048,handles:["original"]}];
const matched=I.matchCatalog(saved,mapping,withNew,true);
const attached=I.registeredChoices(saved,withNew,matched);
assert.equal(attached.length,1);assert.equal(attached[0].series_id,series);assert.deepEqual(attached[0].handles,["original"]);
assert.throws(()=>I.registeredChoices(saved,withNew,[null,null]));
assert.throws(()=>I.registeredChoices(saved,withNew,[series,series]));
assert.equal(I.matchCatalog(saved,mapping,[added],true),null);
assert.equal(I.matchCatalog(saved,mapping,[...scanned,added,added],true),null);
assert.equal(I.matchCatalog({...saved,series:[{...row,size_bytes:2048}]},mapping,[{...scanned[0],size_bytes:2049}],true),null);
assert.equal(I.matchCatalog(saved,mapping,[{...scanned[0],files:["a/2","a/3"]}]),null);
assert.equal(I.matchCatalog(saved,mapping,[{...scanned[0],voxel_mm:[1,1,2]}]),null);
assert.equal(I.matchCatalog(saved,{...mapping,catalog_id:"e".repeat(32)},scanned),null);
assert.equal(I.matchCatalog(saved,null,scanned),null);
const unknown={...row,contrast:"unknown",quality:"unknown",recommendation:null,reason:"manual_review"};
const oldAlias={...saved,series:[unknown]},oldMap={...oldAlias,series:[{...unknown,files:["a/1","a/2"]}]};
const aliasRow={...unknown,contrast:"FLAIR",quality:"restoration_candidate",recommendation:"supersynth",reason:"resolution_or_contrast",files:["a/2","a/1"],header_details:{flair_hint:"dark_fluid_timing"}};
assert.deepEqual(I.matchCatalog(oldAlias,oldMap,[aliasRow],true),[series]);
assert.deepEqual(I.matchCatalog(oldAlias,oldMap,[aliasRow],false),[series]);
const enriched={...unknown,header_details:{version:2,flair_hint:"dark_fluid_timing"}};
const enrichedSaved={...saved,series:[enriched]},enrichedMap={...enrichedSaved,series:[{...enriched,files:["a/1","a/2"]}]};
assert.deepEqual(I.matchCatalog(enrichedSaved,enrichedMap,[{...aliasRow,header_details:{flair_hint:"dark_fluid_timing",version:2}}],true),[series]);
assert.equal(I.matchCatalog(enrichedSaved,oldMap,[aliasRow],true),null);
assert.equal(I.matchCatalog(oldAlias,oldMap,[{...aliasRow,voxel_mm:[1,1,2]}],true),null);
assert.equal(I.matchCatalog(oldAlias,oldMap,[{...aliasRow,header_details:{flair_hint:"none"}}],true),null);
assert.equal(I.matchCatalog(saved,mapping,[{...scanned[0],synthetic:true}]),null);
assert.equal(I.matchCatalog(saved,{...mapping,study_id:"e".repeat(32)},scanned),null);
assert.equal(funcs.savedDate(saved),"2015-07-12");
assert.equal(funcs.savedDate({...saved,homogeneity:"mixed"}),null);
assert.equal(funcs.catalogLabel({exam_dates:["2015-07-12"]}),"12.07.2015 · МРТ мозга");
assert.match(funcs.catalogLabel({exam_dates:[],patient_code:"f".repeat(32)}),/ID ffffffffffff/);
// Execute the actual picker and read-only catalog selection against a tiny DOM double.
const listEnd=code.indexOf('$("catalogSelect").addEventListener("change",safe(()=>changeCatalog',end);
const enableStart=code.indexOf("function enabled()"),enableEnd=code.indexOf('for(const id of ["exam","contrast","series","consent","method"])$(id).addEventListener',enableStart);
assert.ok(listEnd>end&&enableEnd>enableStart);
const ui=new Function("saved","assert",String.raw`
const elements=new Map(),$=id=>{
 if(!elements.has(id))elements.set(id,{value:"",checked:false,hidden:false,disabled:false,options:[],children:[],append(...items){this.children.push(...items);},add(o){this.options.push(o);},replaceChildren(){this.options=[];this.children=[];}});
 return elements.get(id);
};
const clear=id=>$(id).replaceChildren();
const Option=function(label,value){this.label=label;this.value=value;};
const node=(tag,text)=>({tag,textContent:text,children:[],append(...x){this.children.push(...x)},addEventListener(e,fn){this.click=fn}});
const safe=fn=>fn,registeredNodes=new Map(),newGroupNodes=new Map(),linkedFolders=new Map();let activeNewGroup=null,libraryBatchBusy=false,libraryScan=null;
const window={showDirectoryPicker(){}},document={querySelectorAll:()=>[]};
const validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
let folder={name:"previous"},studyId=null,catalog=null,catalogSaved=false,catalogDate=null,choices=[],scanning=false,uploading=false,catalogBusy=false,catalogListReady=false,exporting=false,pendingFolder=null,processingJob="",currentReport=null,state={jobs:[],active:"running-job"};
let sourceConnectionIssue=null;
let rendered=false;function renderInventory(){rendered=true;}
function hideReport(){currentReport=null;$("detail").hidden=true;clear("metrics");$("detailTitle").textContent="";}
let connections=[];async function openFolder(expected,handle=null){connections.push([expected.study_id,handle]);folder=handle||{name:"manual"};enabled();}
let skipped=0;let calls=[];const api=async path=>{calls.push(path);if(path==="/api/catalogs")return {catalogs:[{study_id:saved.study_id,exam_dates:["2015-07-12"],series_count:1}],skipped};if(path==="/api/catalog/"+saved.study_id)return saved;throw Error("unexpected API "+path);};
`+code.slice(code.indexOf("function sourceFor("),code.indexOf("function sourcePath("))+code.slice(enableStart,enableEnd)+code.slice(start,listEnd)+code.slice(code.indexOf("async function reconnectFolder()"),code.indexOf('$("catalogReconnect").addEventListener("click",safe(reconnectFolder))'))+String.raw`
return (async()=>{
 await loadCatalogList();
 assert.equal($("catalogSelect").options.length,3);
 assert.equal($("registeredTree").children.length,1);assert.equal($("registeredTree").children[0].tag,"details");
 assert.equal($("catalogSelect").options[0].disabled,true);
 assert.match($("catalogSelect").options[0].label,/\(1\)$/);
 assert.equal($("catalogListStatus").hidden,true);
 skipped=2;await loadCatalogList();assert.equal($("catalogListStatus").hidden,false);assert.match($("catalogListStatus").textContent,/2/);
 skipped=0;await loadCatalogList();assert.equal($("catalogListStatus").hidden,true);
 assert.equal($("catalogSelect").options[1].value,"__none__");
 assert.equal($("catalogSelect").options[2].value,saved.study_id);
 assert.match($("catalogSelect").options[2].label,/12\.07\.2015 · МРТ мозга/);
 assert.equal(catalogListReady,true);
 await changeCatalog(saved.study_id);
 assert.equal(folder,null);
 assert.match($("folder").textContent,/^: зарегистрированный каталог/);
 assert.equal(studyId,saved.study_id);
 assert.equal(catalogSaved,true);
 assert.equal(choices.length,1);
 assert.equal(rendered,true);
 assert.equal($("run").disabled,true);
 assert.equal($("catalogSave").disabled,true);
 assert.equal($("catalogReconnect").hidden,false);
 // A verified recovery-required failure must offer the remedy even if
 // restoring the read-only catalog cleared the series selection.
 sourceConnectionIssue={study_id:saved.study_id,recovery:true,message:"Ключ браузера отличается"};
 enabled();assert.equal($("runReconnect").hidden,false);
 assert.equal($("runReconnect").textContent,"Восстановить привязку исследования");
 assert.match($("runStatus").textContent,/Ключ браузера отличается/);
 sourceConnectionIssue={study_id:"f".repeat(32),recovery:true,message:"Другой каталог"};
 enabled();assert.equal($("runReconnect").hidden,true);
 assert.equal($("runReconnect").textContent,"Найти исходные файлы");
 assert.doesNotMatch($("runStatus").textContent,/Другой каталог/);
 sourceConnectionIssue=null;
 state.active=null;state.sources=[{study_id:saved.study_id,catalog_id:saved.catalog_id,series_id:saved.series[0].series_id}];
 $("series").value="0";$("contrast").value="T1";$("consent").checked=true;enabled();
 assert.equal($("run").disabled,false);assert.equal($("runReconnect").hidden,true);
 state.active="running-job";state.sources=[];$("series").value="";$("consent").checked=false;enabled();
 assert.equal($("run").disabled,true);
 assert.equal($("exam").value,"2015-07-12");
 assert.equal($("catalogSelect").value,saved.study_id);
 await loadCatalogList();
 assert.equal($("catalogSelect").value,saved.study_id);
 $("consent").checked=true;$("series").value="0";$("uploadText").textContent="old";
 currentReport={study_id:saved.study_id};$("detail").hidden=false;
 const n=calls.length;
 await changeCatalog("__none__");
 assert.equal(calls.length,n);assert.equal(state.active,"running-job");
 assert.equal(folder,null);assert.equal(studyId,null);assert.equal(catalog,null);assert.equal(catalogSaved,false);
 assert.equal(choices.length,0);assert.equal(catalogDate,null);assert.equal(currentReport,null);
 assert.equal($("folder").textContent,"");
 assert.equal($("catalogSelect").value,"");assert.equal($("exam").value,"");assert.equal($("series").value,"");
 assert.equal($("consent").checked,false);assert.equal($("uploadText").textContent,"");
 assert.equal($("inventoryPanel").hidden,true);assert.equal($("detail").hidden,true);
 assert.equal($("run").disabled,true);assert.equal($("catalogReconnect").hidden,true);
 assert.equal($("catalogSave").disabled,true);assert.equal($("catalogDelete").disabled,true);
 // Local (not registered) selection can also be explicitly cleared.
 folder={name:"local"};studyId=saved.study_id;catalog={...saved};choices=[...saved.series];
 await changeCatalog("__none__");assert.equal(folder,null);assert.equal(catalog,null);assert.equal(calls.length,n);
 // Selecting nothing during an upload does not detach its source.
 folder={name:"local"};uploading=true;await changeCatalog("__none__");assert.notEqual(folder,null);uploading=false;
 // A registered catalog can be selected again after clearing.
 await changeCatalog(saved.study_id);assert.equal(studyId,saved.study_id);
 // Remembered handle: existing permission is used without requesting it again.
 let requests=0,mode="granted";
 const handle={kind:"directory",async queryPermission(opts){assert.equal(opts.mode,"readwrite");return mode;},async requestPermission(opts){assert.equal(opts.mode,"readwrite");requests++;return mode;}};
 rememberedFolder=async id=>{assert.equal(id,saved.study_id);return handle;};
 await changeCatalog("__none__");
 await changeCatalog(saved.study_id);
 assert.equal(folder,handle);assert.equal(requests,0);assert.deepEqual(connections.at(-1),[saved.study_id,handle]);
 assert.equal($("catalogReconnect").hidden,true);
 // Reuse a currently attached folder even if IndexedDB has been cleared.
 rememberedFolder=async()=>null;
 await changeCatalog(saved.study_id);assert.equal(folder,handle);
 await changeCatalog("__none__");rememberedFolder=async()=>handle;mode="prompt";
 await changeCatalog(saved.study_id);
 assert.equal(folder,null);assert.equal(pendingFolder,handle);assert.equal(requests,0);
 assert.equal($("catalogReconnect").hidden,false);
 mode="granted";await reconnectFolder();assert.equal(requests,1);assert.equal(folder,handle);assert.equal(pendingFolder,null);
 // Revoked access leaves the study metadata visible and permits manual selection.
 await changeCatalog("__none__");mode="denied";await changeCatalog(saved.study_id);
 assert.equal(folder,null);assert.equal(pendingFolder,null);assert.equal(requests,1);
 await reconnectFolder();assert.equal(folder.name,"manual");assert.deepEqual(connections.at(-1),[saved.study_id,null]);
 // Declining the permission prompt does not attach or launch anything.
 await changeCatalog("__none__");mode="prompt";await changeCatalog(saved.study_id);mode="denied";
 await reconnectFolder();assert.equal(folder,null);assert.equal(pendingFolder,null);assert.equal(requests,2);assert.equal($("run").disabled,true);
})();
`)(saved,assert);
const a={patientId:"SYNTHETIC_1",issuer:"SYNTHETIC_HOSPITAL"};
assert.deepEqual(I.patientIdentity([a,a]),{identity:[a.patientId,a.issuer],mixed:false});
assert.equal(I.patientIdentity([a,{patientId:"SYNTHETIC_2",issuer:a.issuer}]).mixed,true);
assert.equal(I.patientIdentity([a,{}]).identity,null);
assert.equal(I.patientIdentity([{}]).identity,null);
const crypto=require("node:crypto").webcrypto;
const store=new Map(),storage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)};
(async()=>{
 await ui;
 const id=await I.patientCode([a.patientId,a.issuer],study,storage,crypto);
 assert.match(id,/^[a-f0-9]{32}$/);
 assert.equal(await I.patientCode([a.patientId,a.issuer],"e".repeat(32),storage,crypto),id);
 assert.notEqual(await I.patientCode([a.patientId,"OTHER_ISSUER"],study,storage,crypto),id);
 assert.notEqual(await I.patientCode([a.patientId,""],study,storage,crypto),await I.patientCode([a.patientId,""],"e".repeat(32),storage,crypto));
 assert.equal(await I.patientCode(null,study,storage,crypto),null);
 assert.equal(await I.patientCode([a.patientId,a.issuer],study,{getItem(){throw Error("denied")}},crypto),null);
 assert.ok(!JSON.stringify([...store]).includes(a.patientId));
 const fingerprint=await I.studyCode("1.2.3.4",storage,crypto);
 assert.match(fingerprint,/^[a-f0-9]{32}$/);assert.equal(await I.studyCode("1.2.3.4",storage,crypto),fingerprint);
 assert.notEqual(await I.studyCode("1.2.3.5",storage,crypto),fingerprint);
 assert.notEqual(fingerprint,id);assert.equal(await I.studyCode("raw",storage,crypto),null);
 assert.ok(!JSON.stringify([...store]).includes("1.2.3.4"));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"mri_inventory.js"),str(ROOT/"web"/"app.js")],check=True)

    def test_browser_verified_reconstruction_export(self):
        js = r"""
const assert=require("node:assert/strict");
const fs=require("node:fs");
const crypto=require("node:crypto").webcrypto;
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("async function digestBlob("),end=code.indexOf('$("saveReconstruction").addEventListener',start);
assert.ok(start>=0&&end>start);
const {digestBlob,saveVerifiedReconstruction}=new Function("crypto",code.slice(start,end)+"\nreturn {digestBlob,saveVerifiedReconstruction};")(crypto);
const files=new Map();let writes=0;
const dir={async getFileHandle(name,opts){
 if(!files.has(name)){
   if(!opts?.create)throw Object.assign(Error("missing"),{name:"NotFoundError"});
   files.set(name,new Blob());
 }
 return {async getFile(){return files.get(name);},async createWritable(){return {
 async write(blob){writes++;files.set(name,blob);},async close(){},async abort(){}
 };}};
}};
(async()=>{
 const blob=new Blob(["synthetic fixture"]),info={bytes:blob.size,sha256:await digestBlob(blob)};
 await assert.rejects(saveVerifiedReconstruction(dir,"output.nii.gz",blob,{...info,sha256:"0".repeat(64)}));
 assert.equal(writes,0);assert.equal(files.size,0);
 await saveVerifiedReconstruction(dir,"output.nii.gz",blob,info);
 assert.equal(writes,1);
 await saveVerifiedReconstruction(dir,"output.nii.gz",blob,info);assert.equal(writes,1);
 files.set("output.nii.gz",new Blob(["conflicting data"]));
 await assert.rejects(saveVerifiedReconstruction(dir,"output.nii.gz",blob,info));
 assert.equal(writes,1);assert.equal(await files.get("output.nii.gz").text(),"conflicting data");
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_inventory_server_reconstruction_actions(self):
        js = r"""
const assert=require("node:assert/strict");
const fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("function sourceFor("),end=code.indexOf("function displayDate(",start);
const selectStart=code.indexOf("function selectSeries()"),selectEnd=code.indexOf('$("series").addEventListener("change",selectSeries);',selectStart);
assert.ok(start>=0&&end>start&&selectStart>=0&&selectEnd>selectStart);
const view=new Function("assert",String.raw`
const id="a".repeat(32),studyId="b".repeat(32),other="c".repeat(32);
const reconstruction={available:true,bytes:1024,filename:"supersynth-"+id+".nii.gz"};
const catalogId="1".repeat(32),seriesId="2".repeat(32),seriesId2="3".repeat(32);
let catalog={catalog_id:catalogId};
const report={id,study_id:studyId,method:"supersynth",exam_date:"2015-07-11",reconstruction,reconstruction_geometry:{shape:[160,160,160],voxel_mm:[1,1,1]},source_series:{catalog_id:catalogId,series_id:seriesId}};
const state={reports:[report,{...report,id:"d".repeat(32),study_id:other},{...report,id:"e".repeat(32),reconstruction:{...reconstruction,available:false}},{...report,id:"f".repeat(32),method:"native"}]};
const choices=[{label:"original",series_id:seriesId,format:"dicom",count:2,contrast:"T1",acquisition:"3D",agent:"unknown",quality:"native_candidate",selectable:true,voxel_mm:[1,1,1],shape:[160,160,160],reason:"high_resolution"},
{label:"synthetic local",format:"nifti",count:1,contrast:"T1",acquisition:"unknown",agent:"unknown",quality:"unknown",synthetic:true,selectable:false,reason:"derived_source"}];
const validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
const methodNames={supersynth:"SuperSynth"},agentLabels={unknown:"Без отметки о контрасте"},inventoryQuality={native_candidate:"HQ",unknown:"unknown"},inventoryReasons={high_resolution:"HQ",derived_source:"derived"};
let renderedArtifacts="",renderedSources="",folder={},scanning=false,uploading=false,catalogBusy=false,exporting=false;
let calls=[],catalogDate="2015-07-11";
function enabled(){}
function safe(fn){return fn}
function artifactAction(id,action){calls.push([id,action])}
function node(tag,text){return {tag,textContent:text,children:[],options:[],value:"",dataset:{},attrs:{},append(...x){this.children.push(...x)},prepend(...x){this.children.unshift(...x)},add(x){this.options.push(x)},addEventListener(_,fn){this.click=fn},setAttribute(k,v){this.attrs[k]=v},querySelectorAll(selector){assert.equal(selector,"[data-series-choice]");const collect=n=>[...(n.dataset.seriesChoice!==undefined?[n]:[]),...n.children.flatMap(collect)];return collect(this)}}}
const elems=new Map(),$=id=>{if(!elems.has(id))elems.set(id,node(id));return elems.get(id)};
function clear(id){$(id).children=[];$(id).options=[];$(id).value=""}
function Option(label,value){this.label=label;this.value=value}
`+code.slice(selectStart,selectEnd)+code.slice(start,end)+String.raw`
assert.deepEqual(studyArtifacts(state.reports,studyId),[report]);
for(const method of ["clinical","clinical_fs74"]){const clinical={...report,method,status:"pacni_blocked"};assert.deepEqual(studyArtifacts([clinical],studyId),[clinical]);}
$("series").value="0";renderInventory();
assert.equal($("series").value,"0");
const rows=$("inventory").children[0].children[1].children;
assert.equal(rows.length,3);
const actions=row=>row.children[3].children.find(n=>n.className==="series-actions").children;
const tags=row=>row.children[3].children.find(n=>n.className==="series-tags")?.children.map(n=>n.textContent)||[];
assert.deepEqual(actions(rows[0]).map(b=>b.textContent),["Отменить"]);
assert.equal(actions(rows[0])[0].attrs["aria-pressed"],"true");
assert.equal(actions(rows[2])[0].attrs["aria-pressed"],"false");
assert.deepEqual(actions(rows[1]).map(b=>b.textContent),["Открыть","Отчёт","Удалить с VDS"]);
assert.deepEqual(actions(rows[2]).map(b=>b.textContent),["Выбрать"]);
assert.equal(rows[1].className,"derived-child");
assert.deepEqual(tags(rows[1]),["Синтетические данные"]);
assert.deepEqual(tags(rows[2]),["Синтетические данные"]);
assert.ok(!rows[1].children[0].children.some(n=>n.className==="synthetic-tag"));

for(const b of actions(rows[1]))b.click();
assert.deepEqual(calls,[[id,"view"],[id,"open"],[id,"delete"]]);
// Selecting from the table, cancelling, and dropdown selection share one state.
$("consent").checked=true;$("retain").checked=true;$("retainClinicalWork").checked=true;
actions(rows[0])[0].click();assert.equal($("series").value,"");assert.equal($("contrast").value,"");
assert.equal($("consent").checked,false);assert.equal($("retain").checked,false);assert.equal($("retainClinicalWork").checked,false);
assert.equal(actions(rows[0])[0].textContent,"Выбрать");
actions(rows[2])[0].click();assert.equal($("series").value,"1");assert.equal(actions(rows[2])[0].textContent,"Отменить");
actions(rows[0])[0].click();assert.equal($("series").value,"0");assert.equal(actions(rows[2])[0].textContent,"Выбрать");
assert.equal(actions(rows[0])[0].textContent,"Отменить");
$("series").value="1";selectSeries();assert.equal(actions(rows[0])[0].attrs["aria-pressed"],"false");assert.equal(actions(rows[2])[0].attrs["aria-pressed"],"true");
uploading=true;actions(rows[0])[0].click();assert.equal($("series").value,"1");uploading=false;
$("series").value="0";selectSeries();$("consent").checked=true;renderInventory();assert.equal($("series").value,"0");assert.equal($("consent").checked,true);
const otherOriginal={...choices[0],label:"second original",series_id:seriesId2};
choices.splice(1,0,otherOriginal);
const repeat={...report,id:"4".repeat(32)},second={...report,id:"5".repeat(32),source_series:{catalog_id:catalogId,series_id:seriesId2}},unknown={...report,id:"6".repeat(32),source_series:undefined},stale={...report,id:"7".repeat(32),source_series:{catalog_id:"8".repeat(32),series_id:seriesId}};
state.reports=[second,repeat,report,unknown,stale];renderInventory();
const grouped=$("inventory").children[0].children[1].children;
assert.deepEqual(grouped.map(r=>r.children[0].children[0].textContent),["original","SuperSynth · "+repeat.id.slice(0,8),"SuperSynth · "+id.slice(0,8),"second original","SuperSynth · "+second.id.slice(0,8),"synthetic local","SuperSynth · "+unknown.id.slice(0,8),"SuperSynth · "+stale.id.slice(0,8)]);
assert.equal(grouped[6].className,"derived-unlinked");assert.equal(grouped[7].className,"derived-unlinked");
assert.notEqual(artifactSignature([report]),artifactSignature([stale]));
assert.notEqual(artifactSignature([report]),artifactSignature([{...report,flair_status:"applied"}]));
catalog=null;renderInventory();
assert.equal($("inventory").children[0].children[1].children.filter(r=>r.className==="derived-child").length,0);
choices.splice(1,1);
state.reports=[];renderInventory();
assert.equal($("inventory").children[0].children[1].children.length,2);
assert.equal($("series").value,"0");
catalog={catalog_id:catalogId};state.sources=[{study_id:studyId,catalog_id:catalogId,series_id:seriesId,bytes:1024,count:2,view:{bytes:512}}];
renderInventory();
const original=$("inventory").children[0].children[1].children[0];
assert.deepEqual(actions(original).map(b=>b.textContent),["Открыть","Отменить","Удалить с VDS"]);
assert.equal(actions(original)[0].disabled,false);
state.sources[0].view=null;renderInventory();
assert.equal(actions($("inventory").children[0].children[1].children[0])[0].disabled,true);
state.reports=[report];state.sources=[];
report.flair_status="applied";renderInventory();assert.deepEqual(tags($("inventory").children[0].children[1].children[1]),["Синтетические данные","3D FLAIR"]);
report.flair_status="unverified";renderInventory();assert.deepEqual(tags($("inventory").children[0].children[1].children[1]),["Синтетические данные"]);

// Additional variants stay visible even when the primary T1 is deleted.
catalog={catalog_id:catalogId};choices.splice(0,choices.length,{label:"original",series_id:seriesId,format:"dicom",count:2,contrast:"T1",acquisition:"3D",agent:"unknown",quality:"native_candidate",selectable:true,voxel_mm:[1,1,1],shape:[160,160,160],reason:"high_resolution"});
const extra={...reconstruction,filename:"supersynth-"+id+"-FLAIR.nii.gz",geometry:{shape:[160,160,160],voxel_mm:[1,1,1]}};
state.reports=[{...report,reconstruction:{...reconstruction,available:false},additional_reconstructions:{FLAIR:extra}}];renderInventory();
const extraRows=$("inventory").children[0].children[1].children;assert.equal(extraRows.length,2);
assert.equal(extraRows[1].children[1].children[0].textContent,"FLAIR / синтез");assert.deepEqual(actions(extraRows[1]).map(b=>b.textContent),["Открыть","Скачать","Отчёт","Удалить с VDS"]);assert.deepEqual(tags(extraRows[1]),["Синтетические данные"]);
`);view(assert);
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_pipeline_progress_view(self):
        js = r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("const pipelineLabels="),end=code.indexOf("function renderPipelinePanel(",start);
assert.ok(start>=0&&end>start);
const view=new Function(code.slice(start,end)+"\nreturn pipelineView;")();
const stages=["prepare","input","synthesis","morphometry","qc","score","publish"];
const job={state:"running",method:"supersynth",pipeline_progress:{stages,stage:"synthesis"}};
assert.equal(view(job).value,2);assert.equal(view(job).max,7);assert.equal(view(job).active,true);
assert.match(view(job).label,/Этап 3 из 7/);
assert.equal(view({...job,pipeline_progress:{stages,stage:null}}).value,undefined);
assert.equal(view({...job,state:"complete"}).value,7);
assert.equal(view({...job,state:"pacni_blocked"}).value,undefined);
assert.equal(view({...job,state:"failed"}).active,undefined);
assert.equal(view({...job,state:"interrupted"}).active,undefined);
assert.equal(view({...job,state:"uploading"}),null);
assert.equal(view({...job,state:"queued"}).label,"В очереди");
assert.equal(view({...job,kind:"model"}),null);
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)


    def test_single_vds_progress_and_upload_handoff(self):
        html=(ROOT/"web"/"index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="processing-progress"'),1)
        self.assertNotIn('id="processing"',html)
        self.assertIn('id="pipelineProgress"',html[html.index('<section id="tasks">'):])
        js = r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
assert.ok(!code.includes("renderProcessingProgress")&&!code.includes("processingJob"));
const panelStart=code.indexOf("const pipelineLabels=");
const panelEnd=code.indexOf('$("jobs").addEventListener("change"',panelStart);
const launchStart=code.indexOf('$("run").addEventListener("click"');
const launchEnd=code.indexOf("function table(",launchStart);
assert.ok(panelStart>=0&&panelEnd>panelStart&&launchStart>=0&&launchEnd>launchStart);
const test=new Function("assert",String.raw`
const els=new Map();
function node(tag,text){return {tag,textContent:text,children:[],append(x){this.children.push(x);},setAttribute(){}};}
function $(id){if(!els.has(id))els.set(id,node(id));return els.get(id);}
const clear=id=>$(id).children=[];
const stages=["prepare","input","synthesis","morphometry","qc","score","publish"];
let selectedJob="",state={jobs:[]},calls=[],uploading=false,studyId="study",catalogSaved=false,stored=null,handler;
const file={size:12,lastModified:1};
const choices=[{selectable:true,format:"nifti",extension:".nii.gz",handles:[{getFile:async()=>file}],snapshots:[file]}];
$("series").value="0";$("method").value="supersynth_isolated";$("contrast").value="T1";$("exam").value="2020-01-01";$("retain").checked=true;
$("run").addEventListener=(event,fn)=>handler=fn;
const sourceFor=()=>stored,confirm=()=>true,safe=x=>x,enabled=()=>{};
const uploadFile=async()=>{calls.push("upload");assert.equal($("upload").hidden,false);};
const api=async(path,body)=>{
 calls.push(path);
 if(path==="/api/job")return {id:"new"};
 if(path==="/api/start/new"){state.jobs=[{id:"new",state:"running",method:"supersynth_isolated",pipeline_progress:{stages,stage:"synthesis"}}];return {};}
 if(path==="/api/output/new")return {output:"running"};
 throw Error(path);
};
const renderModelProgress=()=>false,progressBars=()=>{};
async function refresh(){await jobOutput();}
`+code.slice(panelStart,panelEnd)+code.slice(launchStart,launchEnd)+String.raw`
return (async()=>{
 await handler();
 assert.equal($("upload").hidden,true);
 assert.match($("uploadText").textContent,/Передача завершена/);
 assert.equal(selectedJob,"new");
 assert.equal($("pipelineProgress").hidden,false);
 assert.match($("pipelineProgress").children[0].textContent,/Этап 3 из 7/);
 assert.equal(els.has("processing"),false);
 assert.ok(calls.includes("upload"));
 studyId=null;await jobOutput();assert.equal($("pipelineProgress").hidden,false);
 state.jobs[0].state="complete";await jobOutput();assert.equal($("pipelineProgress").children[0].textContent,"Обработка завершена");
 selectedJob="";await jobOutput();assert.equal($("pipelineProgress").hidden,true);
 calls=[];stored={extension:".nii.gz",count:1,bytes:12};studyId="study";
 await handler();assert.equal($("upload").hidden,true);
 assert.match($("uploadText").textContent,/без повторной загрузки/);
 assert.ok(!calls.includes("upload"));assert.equal($("pipelineProgress").hidden,false);
})();
`);
test(assert).catch(error=>{console.error(error);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)


    def test_paired_flair_form_and_upload(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const en=code.indexOf("function enabled()"),enEnd=code.indexOf('for(const id of ["exam","contrast","series","consent","method"])',en);
const src=code.indexOf("function sourceFor("),srcEnd=code.indexOf("function sourcePath(",src);
const start=code.indexOf('$("run").addEventListener("click"'),end=code.indexOf("function table(",start);
assert.ok(en>=0&&enEnd>en&&src>=0&&srcEnd>src&&start>=0&&end>start);
const run=new Function("assert",String.raw`
let handler,uploading=false,scanning=false,catalogBusy=false,exporting=false,catalogSaved=true,pendingFolder=null,currentReport=null,selectedJob="",libraryBatchBusy=false,sourceConnectionIssue=null;
const studyId="a".repeat(32),catalogId="b".repeat(32),pId="c".repeat(32),fId="d".repeat(32),date="2020-01-01",folder={name:"fixture"};
const file={size:5,lastModified:1};
const primary={series_id:pId,selectable:true,contrast:"T1",acquisition:"3D",voxel_mm:[1,1,1],exam_date:date,format:"nifti",extension:".nii.gz"};
const flair={series_id:fId,label:"FLAIR",selectable:true,contrast:"FLAIR",acquisition:"3D",exam_date:date,format:"nifti",extension:".nii.gz",voxel_mm:[1,1,1.2],thickness_mm:1.2,handles:[{getFile:async()=>file}],snapshots:[file]};
const choices=[primary,flair,{...flair,series_id:"e".repeat(32),acquisition:"2D"},{...flair,series_id:"f".repeat(32),synthetic:true},{...flair,series_id:"1".repeat(32),exam_date:"2020-02-01"}];
const catalog={catalog_id:catalogId,homogeneity:"single_study",series:choices};
const state={jobs:[],reports:[],sources:[{study_id:studyId,catalog_id:catalogId,series_id:pId,extension:".nii.gz",bytes:4,count:1}]};
const validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
const els=new Map(),events=new Map(),$=id=>{if(!els.has(id))els.set(id,{value:"",checked:false,disabled:false,options:[],add(o){this.options.push(o)},addEventListener(e,fn){if(id==="run")handler=fn;const key=id+":"+e;if(!events.has(key))events.set(key,[]);events.get(key).push(fn);}});return els.get(id)};
const fire=(id,event="change")=>{for(const fn of events.get(id+":"+event)||[])fn();};
const clear=id=>$(id).options=[];
function Option(label,value){this.label=label;this.value=value;}
const window={showDirectoryPicker(){}},document={querySelectorAll:()=>[]};
let calls=[],confirmation="";
const safe=fn=>fn,confirm=text=>{confirmation=text;return true};
async function api(path,body){calls.push([path,body]);return path==="/api/job"?{id:"job"}:{};}
async function uploadFile(id,index,file,previous,total,role){calls.push(["upload",role,index,total]);}
async function refresh(){}
`+code.slice(src,srcEnd)+code.slice(en,code.indexOf("async function privateDir()",enEnd))+code.slice(start,end)+String.raw`
return (async()=>{
 $("series").value="0";$("method").value="native";$("contrast").value="T1";$("exam").value=date;$("consent").checked=true;
 enabled();assert.equal($("run").disabled,false);assert.match($("run").textContent,/без PACNI/);
 assert.deepEqual(flairCandidates(primary).map(c=>c.series_id),[fId]);
 $("flairRefine").checked=true;enabled();assert.equal($("run").disabled,true);
 $("flairSeries").value=fId;enabled();assert.equal($("run").disabled,false);assert.match($("run").textContent,/DunedinPACNI/);
 await handler();const req=calls[0][1];assert.equal(req.reuse_source,true);assert.equal(req.flair_refine,true);
 assert.deepEqual(req.flair,{series_id:fId,format:"nifti",extension:".nii.gz",count:1,bytes:5,reuse_source:false});
 assert.deepEqual(calls[1],["upload","flair",1,5]);assert.equal(calls[2][0],"/api/start/job");assert.match(confirmation,/одному человеку/);
 state.sources.push({study_id:studyId,catalog_id:catalogId,series_id:fId,extension:".nii.gz",bytes:5,count:1});
 calls=[];await handler();assert.equal(calls[0][1].flair.reuse_source,true);assert.equal(calls.length,2);
 $("batchMethod2").value="synthsr";$("batchMethod3").value="supersynth_isolated";$("retain").checked=true;enabled();assert.equal($("run").disabled,false);assert.match($("run").textContent,/Запустить серию/);
 calls=[];await handler();assert.deepEqual(calls[0][1].batch_methods,[{method:"native",retain_reconstruction:false},{method:"synthsr",retain_reconstruction:true},{method:"supersynth_isolated",retain_reconstruction:true}]);assert.match(confirmation,/последовательных/);assert.equal(calls.length,2);
 primary.voxel_mm=[1,1,5];enabled();assert.equal($("run").disabled,true);primary.voxel_mm=[1,1,1];
 state.jobs.push({state:"queued"});enabled();assert.equal($("run").disabled,true);assert.equal($("queueResume").hidden,false);state.jobs=[];
 $("batchMethod2").value="native";enabled();assert.equal($("run").disabled,true);$("batchMethod2").value="";$("batchMethod3").value="";
 $("method").value="clinical_fs74";enabled();assert.equal($("flairRefine").disabled,true);assert.equal($("flairRefine").checked,false);assert.equal($("consent").checked,false);assert.match($("run").textContent,/без PACNI/);
 // Exact EXP4 plan, same measured 2D FLAIR, no paired FLAIR request.
 $("series").value="1";flair.acquisition="2D";flair.voxel_mm=[.469,.469,6.5];
 $("contrast").value="FLAIR";$("method").value="supersynth_isolated";$("batchMethod2").value="synthsr";$("batchMethod3").value="clinical_fs74";$("consent").checked=true;
 state.sources=[];enabled();assert.equal($("run").disabled,false);assert.match($("runStatus").textContent,/1 локальных файлов/);
 // Actual UI events, not just assignment of a prebuilt plan.
 $("batchMethod2").value="";$("batchMethod3").value="";enabled();
 for(const method of ["synthsr","clinical_fs74","supersynth_isolated"]){$("method").value=method;fire("method");assert.equal($("consent").checked,true);assert.equal($("run").disabled,false);}
 fire("batchAdd","click");assert.equal($("batchMethod2").value,"synthsr");assert.equal($("consent").checked,true);assert.equal($("run").disabled,false);
 fire("batchAdd","click");assert.equal($("batchMethod3").value,"clinical_fs74");assert.equal($("run").disabled,false);assert.equal($("retainClinicalWorkLabel").hidden,false);
 $("batchMethod3").value="native";fire("batchMethod3");assert.equal($("run").disabled,true);assert.match($("runStatus").textContent,/Обычный Recon-all/);
 $("batchMethod3").value="clinical_fs74";fire("batchMethod3");assert.equal($("run").disabled,false);
 fire("batchRemove3","click");assert.equal($("consent").checked,true);assert.equal($("run").disabled,false);fire("batchAdd","click");
 fire("exam");assert.equal($("consent").checked,false);$("consent").checked=true;enabled();
 $("retainStats").checked=true;$("retainClinicalWork").checked=true;
 const handles=flair.handles;delete flair.handles;enabled();assert.equal($("run").disabled,true);assert.match($("runStatus").textContent,/Нет доступных файлов/);
 flair.handles=handles;state.interrupted=true;enabled();assert.equal($("run").disabled,true);assert.match($("runStatus").textContent,/прерванная задача/);
 state.interrupted=false;state.jobs=[{state:"queued"}];enabled();assert.equal($("run").disabled,true);assert.match($("runStatus").textContent,/ожидающие задачи/);
 state.jobs=[];$("consent").checked=false;enabled();assert.equal($("run").disabled,true);assert.match($("runStatus").textContent,/согласие/);
 $("consent").checked=true;enabled();assert.equal($("run").disabled,false);
 calls=[];await handler();assert.equal(calls[0][1].contrast,"FLAIR");assert.equal(calls[0][1].batch_methods.length,3);assert.equal(calls[0][1].flair_refine,undefined);assert.equal(calls[0][1].retain_morphometry_stats,true);assert.equal(calls[0][1].retain_clinical_work,true);assert.match(confirmation,/SuperSynth Standalone → SynthSR v2 → Recon-all-clinical/);
})();
`);run(assert).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_help_copy_is_static_and_fallback_works(self):
        html=(ROOT/"web"/"index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="help">Справка',html)
        self.assertIn('id="helpCopy">Скопировать для нейросети',html)
        self.assertIn('id="helpContent"',html)
        self.assertIn('Возобновить очередь',html)
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf('$("helpCopy").addEventListener'),end=code.indexOf("if(!window.showDirectoryPicker)",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert",String.raw`
let handler,copied="",blocked=false;
const els=new Map(),$=id=>{if(!els.has(id))els.set(id,{innerText:"",addEventListener(e,fn){handler=fn;},focus(){this.focused=true},select(){this.selected=true}});return els.get(id);};
$("helpContent").innerText="STATIC HELP ONLY";$("metrics").innerText="PRIVATE REPORT";$("output").innerText="PRIVATE LOG";
const safe=fn=>fn,navigator={clipboard:{async writeText(text){if(blocked)throw Error("denied");copied=text;}}};
`+code.slice(start,end)+String.raw`
return (async()=>{
 await handler();assert.match(copied,/STATIC HELP ONLY/);assert.ok(!copied.includes("PRIVATE"));
 assert.equal($("helpFallback").hidden,true);
 blocked=true;await handler();assert.equal($("helpFallback").value,copied);
 assert.equal($("helpFallback").hidden,false);assert.equal($("helpFallback").selected,true);
})();
`);run(assert).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_typed_report_selection_and_keyed_comparison(self):
        html=(ROOT/"web"/"index.html").read_text(encoding="utf-8")
        self.assertIn('id="reportComparison" hidden',html)
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("function reportType("),end=code.indexOf("async function refresh()",start);
assert.ok(start>=0&&end>start);
const test=new Function("assert",String.raw`
let currentReport=null,comparisonReport=null,reportRequest=0;
const methodNames={native:"Native",supersynth:"SuperSynth",supersynth_isolated:"EXP1",clinical:"Clinical",synthsr:"SynthSR"};
const metricNames={thickness:"Thickness"};
const fmt=x=>typeof x==="number"&&Number.isFinite(x)?String(x):"—";
const els=new Map();
function node(tag,text){return {tag,textContent:text,children:[],classList:{toggle(){}},append(...x){this.children.push(...x);},setAttribute(){},addEventListener(e,fn){this.click=fn;}};}
const $=id=>{if(!els.has(id))els.set(id,node(id));return els.get(id);};
const clear=id=>$(id).children=[];
const safe=fn=>fn,enabled=()=>{},folder=null,studyId=null;
const tables=[];function table(parent,headers,rows){tables.push({headers,rows});parent.append(node("table"));}
const a={id:"a",method:"supersynth",study_id:"s",exam_date:"2015-07-11",pacni:2,morphometry:{global:{thickness:2,zero:0,onlyA:4},cortex:[{region:"insula",hemisphere:"left",thickness_mm:1,area_mm2:5},{region:"insula",hemisphere:"right",thickness_mm:3}],aseg_mm3:{hippo:5}},features:[{feature:"CT",unit:"mm",value:2}]};
const b={...a,id:"b",method:"supersynth_isolated",report_type:"brain_age",pacni:1.9,morphometry:{global:{zero:1,thickness:3,onlyB:9},cortex:[{region:"insula",hemisphere:"right",thickness_mm:4},{region:"insula",hemisphere:"left",thickness_mm:2,area_mm2:7}],aseg_mm3:{hippo:6}},features:[{feature:"CT",unit:"mm",value:3}]};
const c={id:"c",method:"other",report_type:"eeg"};
const state={reports:[a,b,c]};
let delayed=null;
const api=async path=>{const r=state.reports.find(x=>path.endsWith("/"+x.id));if(delayed)await delayed;return {...r};};
`+code.slice(start,end)+String.raw`
return (async()=>{
 assert.equal(reportType(a),"brain_age");assert.equal(reportType(c),"eeg");
 assert.equal(reportType({...a,report_type:null}),"unknown");
 assert.deepEqual(state.reports.map(reportAction),["show","show","show"]);
 await selectServerReport("a");
 assert.deepEqual(state.reports.map(reportAction),["hide","compare","show"]);
 assert.equal($("detail").hidden,false);
 await selectServerReport("b");
 assert.deepEqual(state.reports.map(reportAction),["hide","uncompare","show"]);
 assert.equal($("reportComparison").hidden,false);assert.equal($("metrics").hidden,true);
 const rows=reportComparisonRows(a,b);
 assert.deepEqual(rows.global.find(x=>x[0]==="Thickness"),["Thickness",2,3,1,50]);
 assert.deepEqual(rows.global.find(x=>x[0]==="zero"),["zero",0,1,1,null]);
 assert.equal(rows.global.find(x=>x[0]==="onlyA")[3],null);
 assert.equal(rows.global.find(x=>x[0]==="onlyB")[3],null);
 assert.deepEqual(rows.cortex.find(x=>x[0].includes("left")&&x[0].includes("толщина")),["insula · left · толщина, мм",1,2,1,100]);
 assert.deepEqual(rows.aseg[0],["hippo",5,6,1,20]);
 assert.deepEqual(rows.features[0],["CT · mm",2,3,1,50]);
 await selectServerReport("b");assert.equal($("metrics").hidden,false);
 await selectServerReport("a");assert.equal($("detail").hidden,true);
 assert.deepEqual(state.reports.map(reportAction),["show","show","show"]);
 await selectServerReport("a");await selectServerReport("c");
 assert.deepEqual(state.reports.map(reportAction),["show","show","hide"]);
 await selectServerReport("c");await selectServerReport("a");
 let resolve;delayed=new Promise(r=>resolve=r);
 const pending=selectServerReport("b");await selectServerReport("a");resolve();await pending;
 assert.equal(currentReport,null);assert.equal(comparisonReport,null);
})();
`);
test(assert).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)


class CatalogServerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=server.Store(Path(self.temp.name))
        self.series={"series_id":"b"*32,"format":"dicom","count":160,"exam_date":"2015-07-12",
                     "contrast":"T1","agent":"unknown","acquisition":"3D","shape":[160,160,160],
                     "voxel_mm":[1,1,1],"thickness_mm":1,"quality":"native_candidate",
                     "recommendation":"native","reason":"high_resolution","selectable":True}
        self.request={"schema":1,"study_id":"a"*32,"catalog_id":"c"*32,"homogeneity":"single_study",
                      "series":[self.series],"confirm":True}

    def test_save_link_and_scoped_delete(self):
        self.assertEqual(self.store.save_catalog(self.request)["catalog_id"],"c"*32)
        saved=self.store.catalog("a"*32)
        self.assertEqual(saved["series"],[self.series])
        self.assertEqual(saved["source"],"client_header_inventory_unverified")
        req={"study_id":"a"*32,"catalog_id":"c"*32,"series_id":"b"*32,"exam_date":"2015-07-12",
             "method":"supersynth","contrast":"T1","format":"dicom","extension":".dcm",
             "count":160,"bytes":100000,"confirm":True}
        with mock.patch.object(server.shutil,"disk_usage",return_value=mock.Mock(free=100*1024**3)):
            with self.assertRaises(ValueError):self.store.create(dict(req,count=159))
            with self.assertRaises(ValueError):self.store.create(dict(req,catalog_id="d"*32))
            job=self.store.create(req)
        self.assertEqual(job["source_inventory"]["series"],self.series)
        self.assertEqual(job["method"],"supersynth")  # operator may override recommendation
        with self.assertRaises(ValueError):self.store.delete_catalog("a"*32,"no")
        with self.assertRaises(ValueError):self.store.delete_catalog("../","DELETE")
        self.store.delete_catalog("a"*32,"DELETE")
        self.assertTrue((self.store.job(job["id"])/"job.json").is_file())
        with self.assertRaises(ValueError):self.store.catalog("a"*32)

    def test_reindex_preserves_ids_and_existing_data(self):
        self.store.save_catalog(self.request)
        original=self.store.catalog(self.request["study_id"])
        report=self.store.reports/("f"*32+".json")
        report.write_bytes(b"synthetic report sentinel")
        second=dict(self.series,series_id="e"*32,size_bytes=2048)
        updated=dict(self.series,size_bytes=1024)
        self.store.save_catalog(dict(self.request,series=[second,updated]))
        saved=self.store.catalog(self.request["study_id"])
        self.assertEqual(saved["catalog_id"],original["catalog_id"])
        self.assertEqual(saved["series"],[updated,second])
        self.assertEqual(report.read_bytes(),b"synthetic report sentinel")
        for req in (dict(self.request,catalog_id="d"*32,series=[updated,second]),
                    dict(self.request,series=[updated]),
                    dict(self.request,series=[dict(updated,size_bytes=9),second]),
                    dict(self.request,series=[dict(updated,count=159),second]),
                    dict(self.request,series=[dict(updated,size_bytes=True),second])):
            with self.assertRaises(ValueError):self.store.save_catalog(req)
            self.assertEqual(self.store.catalog(self.request["study_id"]),saved)
        self.store.save_catalog(dict(self.request,series=[self.series,second]))
        self.assertEqual(self.store.catalog(self.request["study_id"])["series"],[updated,second])
        self.assertEqual(self.store.list_catalogs()["skipped"],0)
        self.assertEqual(report.read_bytes(),b"synthetic report sentinel")

    def test_v2_header_details_additive_and_bounded(self):
        self.store.save_catalog(self.request)
        details=dict(version=2,encoding="classic_mr",series_number=3,tr_ms=9000,te_ms=89,ti_ms=2500,
                     declared_spacing_mm=6.5,frame_count=160,flair_hint="dark_fluid_timing")
        row=dict(self.series,header_details=details)
        self.store.save_catalog(dict(self.request,series=[row]))
        saved=self.store.catalog(self.request["study_id"])
        self.assertEqual(saved["series"],[row])
        self.assertEqual(self.store.list_catalogs()["skipped"],0)
        self.store.save_catalog(self.request)
        self.assertEqual(self.store.catalog(self.request["study_id"])["series"],[row])
        for bad in (dict(details,description="secret"),dict(details,ti_ms=150),dict(details,series_number=True),
                    dict(details,tr_ms=float("nan")),dict(details,encoding="enhanced_mr"),dict(details,te_ms=90)):
            with self.assertRaises(ValueError):
                self.store.save_catalog(dict(self.request,series=[dict(self.series,header_details=bad)]))
        with self.assertRaises(ValueError):
            self.store.save_catalog(dict(self.request,series=[dict(row,contrast="FLAIR")]))
        self.assertEqual(self.store.catalog(self.request["study_id"])["series"],[row])

    def test_no_free_text_or_forged_quality(self):
        for row in [dict(self.series,filename="private.dcm"),dict(self.series,patient_name="secret"),
                    dict(self.series,reason="secret"),dict(self.series,voxel_mm=[1,1,5]),
                    dict(self.series,agent="documented"),dict(self.series,count=True),
                    dict(self.series,thickness_mm=float("nan")),dict(self.series,exam_date="2015-02-31"),
                    dict(self.series,series_id="../"),dict(self.series,shape=None)]:
            with self.assertRaises(ValueError):self.store.save_catalog(dict(self.request,series=[row]))
        for req in [dict(self.request,confirm=False),dict(self.request,homogeneity="mixed"),
                    dict(self.request,series=[self.series,self.series]),dict(self.request,folder="secret")]:
            with self.assertRaises(ValueError):self.store.save_catalog(req)
        self.assertEqual(list(self.store.catalogs.iterdir()),[])


    def test_list_legacy_and_patient_code_catalogs(self):
        legacy=self.store.save_catalog(self.request)
        new_study="d"*32
        self.store.save_catalog(dict(self.request,study_id=new_study,catalog_id="e"*32,patient_code="f"*32))
        result=self.store.list_catalogs()
        self.assertEqual(result["skipped"],0)
        rows={r["study_id"]:r for r in result["catalogs"]}
        self.assertEqual(rows["a"*32]["catalog_id"],legacy["catalog_id"])
        self.assertIsNone(rows["a"*32]["patient_code"])
        self.assertEqual(rows["a"*32]["exam_dates"],["2015-07-12"])
        self.assertEqual(rows["a"*32]["series_count"],1)
        self.assertEqual(rows[new_study]["patient_code"],"f"*32)
        self.assertNotIn("patient_code",self.store.catalog("a"*32))
        for changes in ({"patient_code":"raw-id"},{"patient_code":123},{"patient_id":"raw-id"}):
            with self.assertRaises(ValueError):self.store.save_catalog(dict(self.request,**changes))
        (self.store.catalogs/("1"*32+".json")).write_text("broken")
        self.assertEqual(self.store.list_catalogs()["skipped"],1)
        self.assertEqual(len(self.store.list_catalogs()["catalogs"]),2)
        self.store.delete_catalog(new_study,"DELETE")
        self.assertEqual(len(self.store.list_catalogs()["catalogs"]),1)

    def test_catalog_flair_summary_without_cross_study_pairs(self):
        flair=dict(self.series,series_id="f"*32,contrast="FLAIR")
        # A registered FLAIR is not a T1 reconstruction candidate.
        flair.update(quality="unknown",recommendation=None,reason="resolution_or_contrast")
        from cloud_followup import flair_summary
        t1=self.series
        self.assertEqual(flair_summary({"homogeneity":"single_study","series":[t1,flair]})["pairs"],1)
        self.assertEqual(flair_summary({"homogeneity":"mixed","series":[t1,flair]})["pairs"],0)
        self.assertEqual(flair_summary({"homogeneity":"single_study","series":[t1,dict(flair,exam_date="2015-07-13")]})["pairs"],0)
        low=dict(flair,acquisition="2D",voxel_mm=[.5,.5,6.5],thickness_mm=5)
        self.assertEqual(flair_summary({"series":[t1,low]}),{"flair_2d":1,"flair_3d":0,"flair_other":0,"pairs":0})
        alias=dict(low,contrast="unknown",header_details={"flair_hint":"dark_fluid_timing"})
        self.assertEqual(flair_summary({"series":[t1,alias]})["flair_2d"],1)
        self.assertEqual(flair_summary({"series":[t1,dict(flair,synthetic=True)]})["flair_3d"],0)
        self.store.save_catalog(self.request)
        self.assertEqual(self.store.list_catalogs()["catalogs"][0]["flair_summary"],{"flair_2d":0,"flair_3d":0,"flair_other":0,"pairs":0})

    def test_study_fingerprint_unique_and_immutable(self):
        self.store.save_catalog(self.request)
        code="f"*32
        self.store.save_catalog(dict(self.request,study_code=code))
        saved=self.store.catalog(self.request["study_id"])
        self.assertEqual(saved["study_code"],code)
        self.assertEqual(self.store.list_catalogs()["catalogs"][0]["study_code"],code)
        self.store.save_catalog(self.request)
        self.assertEqual(self.store.catalog(self.request["study_id"])["study_code"],code)
        with self.assertRaises(ValueError):
            self.store.save_catalog(dict(self.request,study_code="e"*32))
        other=dict(self.request,study_id="d"*32,catalog_id="e"*32,study_code=code)
        with self.assertRaises(ValueError):
            self.store.save_catalog(other)
        self.assertEqual(len(self.store.list_catalogs()["catalogs"]),1)
        self.store.save_catalog(dict(other,study_code="e"*32))
        self.assertEqual(len(self.store.list_catalogs()["catalogs"]),2)
        for bad in ("1.2.3",True):
            with self.assertRaises(ValueError):self.store.save_catalog(dict(self.request,study_code=bad))
        self.assertEqual(self.store.catalog(self.request["study_id"])["series"],[self.series])

    def test_synthetic_catalog_roundtrip(self):
        row=dict(self.series,synthetic=True,selectable=False,quality="unknown",recommendation=None,reason="derived_source")
        self.store.save_catalog(dict(self.request,series=[row]))
        self.assertTrue(self.store.catalog(self.request["study_id"])["series"][0]["synthetic"])
        self.assertEqual(self.store.list_catalogs()["skipped"],0)
        for bad in (dict(self.series,synthetic=True),dict(row,synthetic="true")):
            with self.assertRaises(ValueError):self.store.save_catalog(dict(self.request,series=[bad]))

    def test_catalog_http_access(self):
        import base64
        import threading
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        with mock.patch.object(server,"ITERATIONS",1):
            auth={"salt":"ab"*32,"hash":server.password_hash("good",bytes.fromhex("ab"*32))}
            http=ThreadingHTTPServer(("127.0.0.1",0),server.BaseHTTPRequestHandler)
            port=http.server_port;origin="http://127.0.0.1:"+str(port)
            http.RequestHandlerClass=server.handler_factory(self.store,auth,origin,"token")
            thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
            def request(method,path,body=None,headers=None):
                connection=HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    connection.request(method,path,body=body,headers=headers or {})
                    response=connection.getresponse()
                    return response.status,response.read()
                finally:connection.close()
            try:
                self.assertEqual(request("GET","/api/catalogs")[0],401)
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request))[0],401)
                hdr={"Authorization":"Basic "+base64.b64encode(b"pacni:good").decode(),"Content-Type":"application/json"}
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request),hdr)[0],403)
                hdr.update({"Origin":origin,"X-CSRF-Token":"token"})
                self.assertEqual(request("GET","/mri_inventory.js",headers=hdr)[0],200)
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request),hdr)[0],201)
                status,body=request("GET","/api/catalogs",headers=hdr)
                self.assertEqual(status,200)
                self.assertEqual(json.loads(body)["catalogs"][0]["study_id"],self.request["study_id"])
                self.assertEqual(request("GET","/api/catalog/"+self.request["study_id"])[0],401)
                status,body=request("GET","/api/catalog/"+self.request["study_id"],headers=hdr)
                self.assertEqual(status,200)
                self.assertEqual(json.loads(body)["series"],[self.series])
                self.assertEqual(request("POST","/api/catalog-delete/"+self.request["study_id"],json.dumps({"confirm":"DELETE"}),hdr)[0],200)
                self.assertEqual(request("GET","/api/catalog/"+self.request["study_id"],headers=hdr)[0],400)
            finally:
                http.shutdown();http.server_close();thread.join(timeout=3)


if __name__=="__main__":
    unittest.main()
