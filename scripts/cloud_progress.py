"""Best-effort, non-sensitive processing stage markers; no time estimates."""
import json
import os

COMMON=("prepare","input","morphometry","qc","score","publish")
def stages(method,operation=None):
    if operation=="pacni_score":return ("prepare","score","publish")
    if operation=="flair_refine":return ("prepare","input","morphometry","qc","publish")
    if method in ("supersynth","supersynth_isolated","synthsr"):
        return ("prepare","input","synthesis","morphometry","qc","score","publish")
    return COMMON

def mark(job,method,stage,operation=None):
    if stage not in stages(method,operation): return
    path=job/"pipeline-progress.json"
    tmp=job/".pipeline-progress.tmp"
    try:
        tmp.write_text(json.dumps({"stage":stage}),encoding="ascii")
        os.replace(tmp,path)
    except OSError:
        pass  # Monitoring must not prevent processing.

def snapshot(job,meta):
    if meta.get("kind")=="model" or meta.get("method") not in ("native","supersynth","supersynth_isolated","synthsr","clinical","clinical_fs74"):
        return None
    plan=stages(meta["method"],meta.get("operation"))
    stage=None
    try:
        stage=json.loads((job/"pipeline-progress.json").read_text(encoding="ascii")).get("stage")
    except (OSError,ValueError,AttributeError,TypeError):
        pass
    if stage not in plan: stage=None
    return {"stages":list(plan),"stage":stage}
