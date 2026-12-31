"""EEG tab navigation and preflight, without loading patient data."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class EegPlayerTab(unittest.TestCase):
    def test_tab_contract_and_local_source(self):
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn('data-tab="eeg"', html)
        self.assertIn('<section id="eeg" hidden>', html)
        self.assertIn('id="eegSource" type="file"', html)
        source = (ROOT / "web/app.js").read_text(encoding="utf-8")
        nav = source[source.index("function tab(name)"):source.index("function closeViewer")]
        preflight = source[source.index("function eegSourceDescription"):source.index("function enabled()")]
        script = """
const assert=require("node:assert/strict");
const tabs=["local","eeg","reports","models","help"];
const elements=Object.fromEntries(tabs.map(n=>[n,{hidden:false}]));
let activeTab="local", viewerTabs=new Map(), listeners={};
const buttons=tabs.map(n=>({dataset:{tab:n}, classList:{toggle:(k,v)=>{elements[n].selected=v}}}));
elements.eegSource={files:[], addEventListener:(name,fn)=>listeners[name]=fn};
elements.eegSourceStatus={textContent:""};
const $=n=>elements[n];
const document={querySelectorAll:()=>buttons};
globalThis.fetch=()=>{throw Error("unexpected network")};
globalThis.XMLHttpRequest=()=>{throw Error("unexpected upload")};
""" + nav + preflight + """
for(const n of tabs) {tab(n);for(const k of tabs){assert.equal(elements[k].hidden,k!==n);assert.equal(elements[k].selected,k===n);}}
elements.eegSource.files=[{name:"synthetic.EDF",size:128}];
listeners.change();
assert.match(elements.eegSourceStatus.textContent,/synthetic\\.EDF/);
assert.match(elements.eegSourceStatus.textContent,/Кандидат EDF/);
elements.eegSource.files=[{name:"synthetic.EEG",size:64}];
listeners.change();
assert.match(elements.eegSourceStatus.textContent,/сопутствующих файлов/);
elements.eegSource.files=[];
listeners.change();
assert.match(elements.eegSourceStatus.textContent,/Файл не выбран/);
"""
        subprocess.run(["node", "-e", script], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
