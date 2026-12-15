"""Exercise the actual row-level follow-up controls using synthetic metadata only."""
import subprocess
import unittest
from pathlib import Path

class StagedFollowupUI(unittest.TestCase):
    def test_row_admission_and_separate_score_controls(self):
        path=Path(__file__).resolve().parents[1]/"web"/"app.js"
        js=r"""
const assert=require("node:assert/strict"),fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("function rowFlairCandidates("),end=code.indexOf("function syncSeriesSelection(",start);
assert.ok(start>=0&&end>start);
const run=new Function("assert",String.raw`
const studyId="a".repeat(32),date="2020-01-01",catalog={catalog_id:"b".repeat(32),homogeneity:"single_study"};
const t1={series_id:"c".repeat(32),contrast:"T1",selectable:true,exam_date:date,acquisition:"2D",voxel_mm:[.5,.5,6.5],thickness_mm:6.5,label:"T1",handles:[{}]};
const flair={series_id:"d".repeat(32),contrast:"FLAIR",selectable:true,exam_date:date,acquisition:"3D",voxel_mm:[1,1,1],thickness_mm:1,label:"FLAIR",handles:[{}]};
const choices=[t1,flair,{...flair,series_id:"e".repeat(32),acquisition:"2D"},{...flair,series_id:"f".repeat(32),exam_date:"2020-01-02"}];
const artifact={id:"1".repeat(32),exam_date:date};
const state={reports:[]},validId=s=>typeof s==="string"&&/^[a-f0-9]{32}$/.test(s);
function sourceFor(){return null}
function node(tag,text){return {tag,textContent:text,children:[],options:[],append(...x){this.children.push(...x)},add(x){this.options.push(x)},addEventListener(k,v){this[k]=v},setAttribute(){}}}
function Option(label,value){this.label=label;this.value=value}
function safe(fn){return fn}
let calls=[];function runRowRefinement(...args){calls.push(args)}function runRowScore(r){calls.push(r)}
function openFollowupReport(r){calls.push(r)}
`+code.slice(start,end)+String.raw`
assert.deepEqual(rowFlairCandidates(t1,date).map(x=>x.series_id),[flair.series_id]);
const measured=node("div");appendRowFollowup(measured,t1);assert.equal(measured.children.length,0);
const synthetic=node("div");appendRowFollowup(synthetic,t1,artifact);
const refine=synthetic.children.find(x=>x.textContent==="Добавить 3D FLAIR"),score=synthetic.children.find(x=>x.textContent==="Рассчитать PACNI");
assert.equal(refine.disabled,false);assert.equal(score.disabled,true);refine.click();assert.equal(calls[0][1].id,artifact.id);
const ready={id:"2".repeat(32),study_id:studyId,operation:"flair_refine",reconstruction_parent_id:artifact.id,flair_status:"applied",score_ready:true};
state.reports=[ready];
const next=node("div");appendRowFollowup(next,t1,artifact);
const score2=next.children.find(x=>x.textContent==="Рассчитать PACNI");assert.equal(score2.disabled,false);score2.click();assert.equal(calls[1].id,ready.id);
state.reports.push({id:"3".repeat(32),operation:"pacni_score",refinement_parent_id:ready.id,status:"complete"});
const scored=node("div");appendRowFollowup(scored,t1,artifact);assert.ok(scored.children.some(x=>x.textContent==="Пересчитать PACNI"));
flair.selectable=false;state.reports=[];const missing=node("div");appendRowFollowup(missing,t1,artifact);assert.equal(missing.children.length,0);
assert.match(rowFlairReason(t1,artifact),/2D FLAIR/);assert.match(rowFlairReason(null,artifact),/исходный T1/);assert.equal(rowFlairReason(t1),"");
`);run(assert);
"""
        subprocess.run(["node","-e",js,str(path)],check=True)

if __name__=="__main__":unittest.main()
