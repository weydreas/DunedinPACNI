"""Exercise cloud model progress parsing on the same JS used by the browser."""
import pathlib
import subprocess
import unittest


class ModelDownloadProgressTests(unittest.TestCase):
    def test_browser_model_progress(self):
        source = pathlib.Path(__file__).resolve().parents[1] / "web" / "app.js"
        js = r"""
const assert=require("node:assert/strict");
const fs=require("node:fs");
const code=fs.readFileSync(process.argv[1],"utf8");
const start=code.indexOf("function modelProgress(");
const end=code.indexOf("function renderModelProgress(");
assert.ok(start>=0&&end>start);
const parse=new Function(code.slice(start,end)+"\nreturn modelProgress;")();
const job=(action,state="running")=>({kind:"model",action,state});
const docker=job("install-runtime");
const log=[
 "aaaaaaaaaaaa: Pulling fs layer",
 "bbbbbbbbbbbb: Pulling fs layer",
 "cccccccccccc: Pulling fs layer",
 "aaaaaaaaaaaa: Download complete",
 "aaaaaaaaaaaa: Pull complete",
 "aaaaaaaaaaaa: Waiting",
 "bbbbbbbbbbbb: Download complete",
 "cccccccccccc: Already exists",
].join("\n");
let result=parse(log,docker);
assert.deepEqual(result.bars.map(({value,max})=>[value,max]),[[3,3],[2,3]]);
assert.match(result.stage,/Распаковка/);
assert.match(result.detail,/не по байтам/);
assert.match(parse(log,job("install-runtime","failed")).stage,/Ошибка/);
assert.doesNotMatch(parse(log+"\nRuntime probe (SuperSynth, Recon-all-clinical): (True, False)",job("install-runtime","command_exited")).stage,/компоненты найдены/);
assert.match(parse("Runtime probe (SuperSynth, Recon-all-clinical): (True, True)",job("install-runtime","command_exited")).stage,/inference не проверен/);
assert.equal(parse("",docker).bars[0].value,undefined);
assert.equal(parse("",job("install-runtime","failed")).bars.length,0);
const weights=job("download-super");
result=parse("\r  0 0 0 0 0 0 0 0 --:--:-- 0:00:25 --:--:-- 0",weights);
assert.equal(result.bars[0].value,undefined);
assert.match(result.stage,/0 байт/);
result=parse("\r 50 100M 50 50M 0 0 10M 0 0:00:10 0:00:05 0:00:05 10M",weights);
assert.equal(result.bars[0].value,50);
assert.match(result.detail,/50M/);
assert.match(result.detail,/10M Б\/с/);
assert.match(parse("SuperSynth local SHA-256: "+"a".repeat(64),job("download-super","command_exited")).stage,/зарегистрированы/);
assert.match(parse("",job("download-super","command_exited")).stage,/проверьте/);
assert.match(parse("",job("download-super","failed")).stage,/Ошибка/);
assert.equal(parse("",{kind:"model",action:"status"}),null);
assert.equal(parse("",{kind:"mri",action:"install-runtime"}),null);
const view=new Function(code.slice(start,end)+"\nreturn modelTaskView;")();
assert.match(view("MODEL_STAGE build\n"+"#1 ".repeat(10000),job("install-synthsr-image")).stage,/Этап 1 из 2/);
assert.match(view("MODEL_STAGE weights-verify",job("download-synthsr-weights")).stage,/Этап 2 из 2/);
assert.match(view("unbounded terminal output",job("prepare-synthsr","failed")).stage,/Ошибка/);
assert.equal(view("anything",job("prepare-synthsr","command_exited")).value,1);
const a=code.indexOf("function parseModelInventory("),b=code.indexOf("function renderBatchStatus(");
const inv=new Function(code.slice(a,b)+"\nreturn {parseModelInventory,modelSize};")();
assert.equal(inv.parseModelInventory("old unstructured log"),null);
assert.equal(inv.parseModelInventory('MODEL_INVENTORY {"version":1,"rows":{"fs82_image":{"state":"missing"}}}').rows.fs82_image.state,"missing");
assert.match(inv.modelSize(1070000000),/1,07 ГБ/);
assert.match(view("MODEL_STAGE weights-verify",job("prepare-synthsr")).stage,/Этап 2 из 4/);
assert.match(view("MODEL_STAGE weights-verify\nMODEL_STAGE build",job("prepare-synthsr")).stage,/Этап 3 из 4/);
const elements=new Map(), get=id=>{if(!elements.has(id))elements.set(id,{dataset:{},textContent:""});return elements.get(id);};
const render=new Function("$",code.slice(a,b)+"\nreturn renderModelInventory;")(get);
const snapshot={version:1,free_bytes:59000000000,rows:{super_weights:{state:"present",bytes:1070000000},fs82_image:{state:"missing",bytes:null},synth_image:{state:"missing",bytes:null}}};
render(snapshot,null,null);
assert.equal(get("model-super_weights").dataset.state,"present");
assert.match(get("model-super_weights").textContent,/Загружено · 1,07 ГБ/);
assert.match(get("model-fs82_image").textContent,/Не установлено/);
render(snapshot,{action:"install-synthsr-image"},null);
assert.equal(get("model-synth_image").dataset.state,"busy");
assert.match(get("modelOutput").textContent,/Вычисления на VDS/);
render(null,null,null);
assert.equal(get("model-super_weights").dataset.state,"unknown");
"""
        subprocess.run(["node", "-e", js, str(source)], check=True)


if __name__ == "__main__":
    unittest.main()
