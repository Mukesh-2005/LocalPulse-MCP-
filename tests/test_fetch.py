import http.server
import json
import pathlib
import struct
import tempfile
import threading
import unittest
import zlib
from unittest import mock

from leads import net, osm_pbf
from leads.loaders import load_overture

try:
    import duckdb
except ImportError:          # DuckDB is optional; those tests are skipped without it
    duckdb = None

LOC = {"name": "t", "lat": 12.949, "lon": 80.255, "radius_m": 10000, "std_code": "44",
       "min_records": {"osm": 1, "overture": 1}}


# ---- a minimal PBF *writer*, used only to test the reader on known bytes ----
def vi(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def zz(n):
    return n * 2 if n >= 0 else -n * 2 - 1


def fld(num, wire, payload):
    key = vi((num << 3) | wire)
    return key + vi(payload) if wire == 0 else key + vi(len(payload)) + payload


def packed(vals):
    return b"".join(vi(v) for v in vals)


def deltas(vals):
    prev, out = 0, []
    for v in vals:
        out.append(zz(v - prev))
        prev = v
    return out


def blob(kind, content):
    body = fld(3, 2, zlib.compress(content))
    head = fld(1, 2, kind) + fld(3, 0, len(body))
    return struct.pack(">I", len(head)) + head + body


def build_pbf():
    strings = ["", "name", "Test Shop", "shop", "clothes", "Way Bakery", "bakery", "highway", "bus_stop", "Far Shop"]
    table = b"".join(fld(1, 2, s.encode()) for s in strings)
    deg = lambda d: round(d * 1e7)     # granularity 100 -> units of 1e-7 degrees
    pts = [(1, 12.949, 80.255), (2, 12.950, 80.256), (3, 12.951, 80.257), (4, 12.950, 80.258),
           (5, 13.500, 80.255), (6, 12.949, 80.255)]
    kv = [1, 2, 3, 4, 0,   0,   0,   0,   1, 9, 3, 4, 0,   7, 8, 0]
    dense = (fld(1, 2, packed(deltas([p[0] for p in pts])))
             + fld(8, 2, packed(deltas([deg(p[1]) for p in pts])))
             + fld(9, 2, packed(deltas([deg(p[2]) for p in pts])))
             + fld(10, 2, packed(kv)))
    way = (fld(1, 0, 100) + fld(2, 2, packed([1, 3])) + fld(3, 2, packed([5, 6]))
           + fld(8, 2, packed(deltas([2, 3, 4]))))
    block = fld(1, 2, table) + fld(2, 2, fld(2, 2, dense)) + fld(2, 2, fld(3, 2, way))
    return blob(b"OSMHeader", b"\x0a\x00") + blob(b"OSMData", block)


class OsmReader(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.dir.name) / "t.osm.pbf"
        self.path.write_bytes(build_pbf())

    def tearDown(self):
        self.dir.cleanup()

    def test_extracts_businesses_in_radius_only(self):
        els = osm_pbf.extract(self.path, 12.949, 80.255, 10000)
        got = {(e["type"], e["id"]): e for e in els}
        self.assertEqual(set(got), {("node", 1), ("way", 100)})      # not the far shop, not the bus stop
        self.assertEqual(got[("node", 1)]["tags"], {"name": "Test Shop", "shop": "clothes"})
        way = got[("way", 100)]
        self.assertEqual(way["tags"]["name"], "Way Bakery")
        self.assertAlmostEqual(way["lat"], 12.950333, places=4)       # average of its three nodes
        self.assertAlmostEqual(way["lon"], 80.257, places=4)

    def test_small_radius_excludes(self):
        els = osm_pbf.extract(self.path, 12.949, 80.255, 100)
        self.assertEqual([(e["type"], e["id"]) for e in els], [("node", 1)])

    def test_truncated_file_raises(self):
        data = self.path.read_bytes()
        self.path.write_bytes(data[:-20])
        with self.assertRaises((ValueError, Exception)):
            osm_pbf.extract(self.path, 12.949, 80.255, 10000)


@unittest.skipIf(duckdb is None, "duckdb not installed")
class OvertureFetch(unittest.TestCase):
    def make_parquet(self, drop_taxonomy=False):
        d = pathlib.Path(self.dir.name)
        con = duckdb.connect()
        con.execute("""
        CREATE TABLE p AS SELECT * FROM (VALUES
          ('id1', {'primary':'Test Shop'}, {'primary':'clothing_store'}, 'shopping', 0.9,
           ['+919876500001'], ['http://t.in'], ['https://facebook.com/t'], []::VARCHAR[], 'open',
           [{'freeform':'1 Road'}], {'xmin':80.256,'xmax':80.256,'ymin':12.95,'ymax':12.95},
           {'names':{'primary':'BrandX'}}, [{'dataset':'meta','license':'CDLA-Permissive-2.0'}]),
          ('id2', {'primary':'Plain Shop'}, {'primary':'gym'}, 'sports', 0.8,
           ['+919876500002'], []::VARCHAR[], []::VARCHAR[], []::VARCHAR[], NULL,
           [{'freeform':'2 Road'}], {'xmin':80.26,'xmax':80.26,'ymin':12.96,'ymax':12.96},
           NULL, [{'dataset':'Microsoft','license':'CDLA-Permissive-2.0'}]),
          ('far', {'primary':'Far Shop'}, {'primary':'gym'}, 'sports', 0.8,
           []::VARCHAR[], []::VARCHAR[], []::VARCHAR[], []::VARCHAR[], NULL,
           [{'freeform':'3 Road'}], {'xmin':80.9,'xmax':80.9,'ymin':13.9,'ymax':13.9},
           NULL, [{'dataset':'meta','license':'CDLA-Permissive-2.0'}])
        ) t(id, names, taxonomy, basic_category, confidence, phones, websites, socials, emails,
            operating_status, addresses, bbox, brand, sources)""")
        if drop_taxonomy:
            con.execute("ALTER TABLE p DROP COLUMN taxonomy")
        f = d / "places.parquet"
        con.execute(f"COPY p TO '{f.as_posix()}' (FORMAT parquet)")
        return f

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_fetch_reads_area_and_loader_accepts_it(self):
        from leads.fetch_overture import fetch_overture
        out = pathlib.Path(self.dir.name) / "o.json"
        meta = fetch_overture(LOC, out, source=self.make_parquet().as_posix(), log=lambda *_: None)
        recs = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(meta["records"], 2)
        by_id = {r["id"]: r for r in recs}
        self.assertEqual(set(by_id), {"id1", "id2"})
        self.assertEqual(by_id["id1"]["brand"], "BrandX")
        self.assertEqual(by_id["id1"]["category"], "clothing_store")
        self.assertEqual(by_id["id1"]["addr"], "1 Road")
        places, _ = load_overture(recs, LOC)
        p = {x["source_id"]: x for x in places}["id1"]
        self.assertEqual(p["phones"], ["+919876500001"])
        self.assertEqual(p["websites"], ["t.in"])
        self.assertEqual(p["socials"], ["facebook.com/t"])

    def test_schema_change_fails_loudly(self):
        from leads.fetch_overture import fetch_overture
        out = pathlib.Path(self.dir.name) / "o.json"
        with self.assertRaises(net.FetchError):
            fetch_overture(LOC, out, source=self.make_parquet(drop_taxonomy=True).as_posix(), log=lambda *_: None)
        self.assertFalse(out.exists())


class Handler(http.server.BaseHTTPRequestHandler):
    seen = []
    mode = "ok"

    def log_message(self, *a):
        pass

    def _do(self, body=True):
        Handler.seen.append((self.command, self.headers.get("User-Agent")))
        if self.path == "/missing":
            self.send_error(404)
        elif self.path == "/busy":
            self.send_error(503)
        else:
            data = b"hello-data" * 100
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Last-Modified", "Wed, 25 Nov 2026 00:08:00 GMT")
            self.end_headers()
            if body:
                self.wfile.write(data)

    def do_GET(self):
        self._do()

    def do_HEAD(self):
        self._do(body=False)


class Net(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        Handler.seen = []
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def test_download_sends_identifying_user_agent(self):
        dest = pathlib.Path(self.dir.name) / "f.bin"
        net.download(self.base + "/file", dest)
        self.assertEqual(dest.stat().st_size, 1000)
        self.assertFalse(dest.with_name("f.bin.part").exists())
        self.assertTrue(all(ua == net.USER_AGENT for _, ua in Handler.seen))
        self.assertNotIn("python-urllib", net.USER_AGENT.lower())

    def test_head_returns_last_modified(self):
        self.assertEqual(net.head(self.base + "/file")["Last-Modified"], "Wed, 25 Nov 2026 00:08:00 GMT")

    def test_404_fails_without_retrying(self):
        with self.assertRaises(net.FetchError):
            net.download(self.base + "/missing", pathlib.Path(self.dir.name) / "x")
        self.assertEqual(len(Handler.seen), 1)

    def test_503_retries_a_capped_number_of_times(self):
        with mock.patch.object(net, "RETRY_WAITS", (0, 0)):
            with self.assertRaises(net.FetchError):
                net.get_json(self.base + "/busy")
        self.assertEqual(len(Handler.seen), 3)


if __name__ == "__main__":
    unittest.main()
