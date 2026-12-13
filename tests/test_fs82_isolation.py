import io
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import experiment_fs82_isolation as exp


def archive(items):
    result=io.BytesIO()
    with tarfile.open(fileobj=result,mode="w") as tar:
        for name,value in items:
            info=tarfile.TarInfo(name)
            if isinstance(value,bytes):
                info.size=len(value)
                tar.addfile(info,io.BytesIO(value))
            else:
                info.type=tarfile.LNKTYPE
                info.linkname=value
                tar.addfile(info)
    result.seek(0)
    return result


class IsolationTests(unittest.TestCase):
    def test_selective_export(self):
        names=[("usr/lib64/libc.so",b"lib"),
               (exp.HOME+"/python/bin/python3",b"python"),
               (exp.HOME+"/FreeSurferColorLUT.txt",b"lut"),
               (exp.HOME+"/bin/recon-all",b"excluded"),
               (exp.HOME+"/subjects/template",b"excluded"),
               ("root/private",b"excluded")]
        output=io.BytesIO()
        total=exp.filter_archive(archive(names),output,100)
        self.assertEqual(total,12)
        output.seek(0)
        with tarfile.open(fileobj=output) as tar:
            self.assertEqual(tar.getnames(),[x[0] for x in names[:3]])

    def test_payload_limit(self):
        with self.assertRaises(ValueError):
            exp.filter_archive(archive([("usr/lib64/test",b"1234")]),io.BytesIO(),3)

    def test_hardlink_cannot_depend_on_excluded_file(self):
        with self.assertRaises(ValueError):
            exp.filter_archive(archive([("usr/bin/test",exp.HOME+"/bin/recon-all")]),io.BytesIO(),100)

    def test_invalid_archive_path(self):
        for name in ("/etc/passwd","../outside","a/../../outside"):
            with self.assertRaises(ValueError):
                exp.keep(name)


if __name__=="__main__":
    unittest.main()
