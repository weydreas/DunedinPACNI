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
    d(0x10,0x10,"PN","PRIVATE^SYNTHETIC"),d(0x18,0x23,"CS","3D"),d(0x18,0x50,"DS","1"),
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
meta=I.analyzeDicom(volume(5,32,{acquisition:"2D",description:"T2 TSE"}));
assert.equal(meta.quality,"restoration_candidate");assert.equal(meta.contrast,"T2");assert.deepEqual(meta.voxel_mm,[1,1,5]);
assert.equal(I.analyzeDicom(volume(1,160,{description:"T2 FLAIR"})).contrast,"FLAIR");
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
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"T1",MRAcquisitionType:"3D"}).quality,"native_candidate");
assert.equal(I.analyzeNifti(geometry,{SeriesDescription:"SynthSR T1",MRAcquisitionType:"3D"}).selectable,false);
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
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request))[0],401)
                hdr={"Authorization":"Basic "+base64.b64encode(b"pacni:good").decode(),"Content-Type":"application/json"}
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request),hdr)[0],403)
                hdr.update({"Origin":origin,"X-CSRF-Token":"token"})
                self.assertEqual(request("GET","/mri_inventory.js",headers=hdr)[0],200)
                self.assertEqual(request("POST","/api/catalog",json.dumps(self.request),hdr)[0],201)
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
