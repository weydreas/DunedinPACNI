"""Synthetic-only tests for local NIfTI rendering, downloads and viewer tab lifecycle."""
import subprocess
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class BrainViewerTests(unittest.TestCase):
    def test_nifti_decode_and_slice_geometry(self):
        js=r"""
const assert=require("node:assert/strict"),zlib=require("node:zlib");
const viewer=require(process.argv[1]);
function fixture(le){
 const a=new Uint8Array(352+24),d=new DataView(a.buffer);
 d.setInt32(0,348,le);[3,2,3,2,1,1,1,1].forEach((v,i)=>d.setInt16(40+2*i,v,le));
 d.setInt16(70,4,le);d.setInt16(72,16,le);
 [2,3,4].forEach((v,i)=>d.setFloat32(80+i*4,v,le));
 d.setFloat32(108,352,le);d.setFloat32(112,2,le);d.setFloat32(116,10,le);
 a[123]=2;a.set([110,43,49,0],344);
 for(let i=0;i<12;i++)d.setInt16(352+i*2,i,le);
 return a;
}
(async()=>{
 for(const le of [true,false]){
  const a=fixture(le),v=viewer.parse(a);
  assert.deepEqual(v.shape,[2,3,2]);assert.deepEqual(v.voxel,[2,3,4]);
  assert.equal(v.value(1,2,1),32);assert.equal(v.value(0,0,0),10);
  const s=viewer.slice(v,2,1,10,32);
  assert.deepEqual([s.width,s.height],[2,3]);assert.equal(s.rgba[0],232);assert.equal(s.rgba[3],255);
  assert.deepEqual([s.displayWidth,s.displayHeight],[213,480]);
  const gz=new Blob([zlib.gzipSync(a)]);const decoded=await viewer.decodeGzip(gz);
  assert.equal(decoded.value(1,2,1),32);
  assert.throws(()=>viewer.parse(a.slice(0,-1)));
  assert.throws(()=>viewer.slice(v,0,2,10,32));
  const bad=fixture(le);bad[344]=0;assert.throws(()=>viewer.parse(bad));
  const zero=fixture(le);new DataView(zero.buffer).setFloat32(112,0,le);assert.equal(viewer.parse(zero).value(1,2,1),11);
 }
 const ac=new AbortController();ac.abort();await assert.rejects(viewer.decodeGzip(new Blob([zlib.gzipSync(fixture(true))]),ac.signal));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"brain_viewer.js")],check=True)

    def test_viewer_tabs_open_select_close_and_reuse(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("const viewerTabs="),end=code.indexOf('for(const b of document.querySelectorAll("[data-tab]")) b.addEventListener',start);
assert.ok(start>=0&&end>start);
const run=new Function("assert",String.raw`
let downloads=0,mounts=0;
const methodNames={supersynth:"SuperSynth"},safe=f=>f;
const all=[];
function node(tag,text){const n={tag,textContent:text,children:[],dataset:{},hidden:false,classList:{toggle(){}},append(...x){this.children.push(...x)},replaceChildren(...x){this.children=x},remove(){this.removed=true},setAttribute(){},addEventListener(_,fn){this.click=fn}};all.push(n);return n;}
const elements=new Map(),$=id=>{if(!elements.has(id))elements.set(id,node(id));return elements.get(id)};
const document={querySelectorAll:()=>all.filter(n=>n.dataset.tab&&!n.removed)};
async function fetchReconstruction(){downloads++;return {};}
const BrainViewer={async decodeGzip(){return {}},mount(){mounts++}};
`+code.slice(start,end)+String.raw`
return (async()=>{
 const a={id:"a".repeat(32),method:"supersynth"},b={...a,id:"b".repeat(32)};
 await openViewer(a);assert.equal(activeTab,a.id);assert.equal($("local").hidden,true);
 assert.equal(viewerTabs.get(a.id).header.children[0].textContent,"aaaaaaaa");
 await openViewer(b);assert.equal(viewerTabs.get(a.id).panel.hidden,true);
 await openViewer(a);assert.equal(downloads,2);assert.equal(mounts,2);assert.equal(activeTab,a.id);
 closeViewer(a.id);assert.equal(activeTab,"local");assert.equal(viewerTabs.size,1);
 tab(b.id);closeViewer(b.id);assert.equal(viewerTabs.size,0);assert.equal($("local").hidden,false);
})()
`);run(assert).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)

    def test_verified_download_does_not_open_folder_picker(self):
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),crypto=require("node:crypto").webcrypto;
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("async function digestBlob("),end=code.indexOf("async function exportReconstruction(",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert","crypto",String.raw`
const validId=s=>/^[a-f0-9]{32}$/.test(s);
const fixture=new Blob(["synthetic fixture"]), status={};
const $=()=>status;let clicked=0,removed=0;
const document={body:{append(){}}};
function node(){return {click(){clicked++;},remove(){removed++;}}}
const URL={createObjectURL(){return "blob:test"},revokeObjectURL(){}};
const setTimeout=fn=>fn();
let bad=false;
async function fetch(){return {ok:true,headers:{get:()=>String(fixture.size)},blob:async()=>bad?new Blob(["x".repeat(fixture.size)]):fixture};}
`+code.slice(start,end)+String.raw`
return (async()=>{
 const id="a".repeat(32),r={id,method:"supersynth",reconstruction:{available:true,bytes:fixture.size,sha256:await digestBlob(fixture),filename:"supersynth-"+id+".nii.gz"}};
 await downloadReconstruction(r);assert.equal(clicked,1);assert.equal(removed,1);
 bad=true;await assert.rejects(downloadReconstruction(r));assert.equal(clicked,1);
})()
`);run(assert,crypto).catch(e=>{console.error(e);process.exitCode=1;});
"""
        subprocess.run(["node","-e",js,str(ROOT/"web"/"app.js")],check=True)
