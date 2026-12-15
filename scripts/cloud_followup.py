"""Private staged FLAIR and PACNI provenance helpers; no network or inference."""
import shutil
from cloud_sources import digest

STATS=("aseg.stats","lh.aparc.stats","rh.aparc.stats")
MAX_STATS=4*1024**2

def high_resolution(row,contrast):
    v=row.get("voxel_mm")
    return (row.get("selectable") is True and not row.get("synthetic") and
            row.get("contrast")==contrast and row.get("acquisition")=="3D" and
            isinstance(v,list) and len(v)==3 and all(type(x) in (float,int) and 0<x<=1.5 for x in v)
            and 0<=(row.get("thickness_mm") or 0)<=1.5)

def flair_summary(catalog):
    """Metadata-only candidates, not visual QC or proof of patient identity."""
    rows=catalog.get("series",[])
    flair=[r for r in rows if not r.get("synthetic") and (r.get("contrast")=="FLAIR" or (r.get("header_details") or {}).get("flair_hint") in {"named","dark_fluid_timing","tirm_long_ti","review_alias"})]
    high=[r for r in flair if high_resolution(r,"FLAIR") and (r.get("thickness_mm") or 0)>0]
    pairs=0
    if catalog.get("homogeneity")!="mixed":
        pairs=sum(1 for r in rows if r.get("contrast")=="T1" and r.get("selectable") and not r.get("synthetic") and r.get("exam_date") for b in high if b.get("exam_date")==r["exam_date"] and b.get("series_id")!=r.get("series_id"))
    return {"flair_2d":sum(r.get("acquisition")=="2D" for r in flair),"flair_3d":len(high),"flair_other":sum(r.get("acquisition")!="2D" for r in flair)-len(high),"pairs":pairs}

def eligible_flairs(catalog,source,exam):
    if not isinstance(source,dict) or catalog.get("homogeneity")=="mixed" or source.get("catalog_id")!=catalog.get("catalog_id"):
        return []
    origin=source.get("series")
    if not isinstance(origin,dict) or origin.get("synthetic") or origin.get("contrast")!="T1" or origin.get("exam_date")!=exam:
        return []
    rows=catalog.get("series",[])
    matches=[r for r in rows if r.get("series_id")==origin.get("series_id")]
    if len(matches)!=1 or not matches[0].get("selectable") or any(matches[0].get(k)!=origin.get(k) for k in ("contrast","exam_date","acquisition","voxel_mm","thickness_mm")):
        return []
    return [r for r in rows if r.get("series_id")!=origin.get("series_id") and r.get("exam_date")==exam and high_resolution(r,"FLAIR")]

def save_stats(src,dst):
    if src.is_symlink() or not src.is_dir():raise ValueError("Invalid statistics directory")
    dst.mkdir(mode=0o700)
    try:
        manifest={}
        for name in STATS:
            p=src/name
            if p.is_symlink() or not p.is_file() or not 0<p.stat().st_size<=MAX_STATS:
                raise ValueError("Missing or invalid PACNI statistics")
            h=digest(p);target=dst/name
            shutil.copyfile(p,target);target.chmod(0o600)
            if digest(target)!=h:raise ValueError("Statistics copy mismatch")
            manifest[name]={"bytes":target.stat().st_size,"sha256":h}
        return manifest
    except BaseException:
        shutil.rmtree(dst)
        raise

def verify_stats(src,manifest):
    if not isinstance(manifest,dict) or set(manifest)!=set(STATS) or src.is_symlink() or not src.is_dir():
        raise ValueError("No verified PACNI statistics")
    for name in STATS:
        p=src/name;m=manifest[name]
        if not isinstance(m,dict) or p.is_symlink() or not p.is_file() or not 0<p.stat().st_size==m.get("bytes")<=MAX_STATS or digest(p)!=m.get("sha256"):
            raise ValueError("PACNI statistics changed or missing")

def copy_stats(src,dst,manifest):
    verify_stats(src,manifest)
    copied=save_stats(src,dst)
    if copied!=manifest:raise ValueError("PACNI statistics copy mismatch")
