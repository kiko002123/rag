import unittest
from app.access import encode, matches, manifest, options

class AccessTests(unittest.TestCase):
    def test_password(self):
        value=encode("sample-long-pass")
        self.assertTrue(matches("sample-long-pass",value))
        self.assertFalse(matches("wrong",value))
        self.assertNotEqual(value,encode("sample-long-pass"))

    def test_manifest(self):
        for path in ("../a.txt","/a.md","x//x.pdf","c:/a.txt","a.exe","holdout/a.txt","x\\a.md"):
            with self.assertRaises(ValueError):
                manifest([dict(path=path,size=3)])
        for files in ([],[dict(path="a.md",size=1)]*2,[dict(path="a.md",size=52428801)]):
            with self.assertRaises(ValueError):
                manifest(files)
        self.assertEqual(manifest([dict(path="组/a.md",size=5)])[0][1],5)

    def test_flags(self):
        self.assertFalse(options({})["auto"])
        self.assertNotIn("disable_auth",options({"disable_auth":True}))


    def test_dry_run_keeps_original_release(self):
        from app.worker import inspect_file
        from types import SimpleNamespace
        import hashlib
        from datetime import UTC,datetime
        data="说明书内容示意。".encode()
        job=SimpleNamespace(s="b11-synthetic",path="示意.md",size=len(data),id="example",
            digest=hashlib.sha256(data).hexdigest(),created=datetime.now(UTC),kind="manual")
        d,parsed,raw=inspect_file(job,data,None)
        self.assertTrue(d.eligible)
        self.assertEqual(parsed.release_status,"unknown")
        self.assertEqual(raw.content_hash,d.content_hash)
        with self.assertRaises(ValueError):
            inspect_file(job,data+b"!",None)

    def test_batch_limits(self):
        for n,m in ((101,1),(11,50*1024**2)):
            with self.assertRaises(ValueError):
                manifest([dict(path=f"{i}.md",size=m) for i in range(n)])
