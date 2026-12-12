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
"""
        subprocess.run(["node", "-e", js, str(source)], check=True)


if __name__ == "__main__":
    unittest.main()
