"""End-to-end tests for skim on generated footage. Needs ffmpeg; opencv is optional."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKIM = os.path.join(HERE, "..", "skim", "skim.py")
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def skim(proj, *args):
    r = subprocess.run([sys.executable, "-P", SKIM, "-C", proj, *args], capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class SkimEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proj = tempfile.mkdtemp(prefix="moonroom-")
        raw = os.path.join(cls.proj, "raw")
        os.makedirs(raw)
        os.makedirs(os.path.join(cls.proj, "notes"))
        # three 3 s scenes: pattern / flat card / fractal, with tone, silence, tone
        ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3", "-f", "lavfi", "-i", "color=c=0x222222:s=640x360:r=30:d=3",
           "-f", "lavfi", "-i", "mandelbrot=s=640x360:r=30", "-f", "lavfi", "-i", "sine=f=440:d=3",
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-f", "lavfi", "-i", "sine=f=660:d=3",
           "-filter_complex", "[2:v]trim=0:3,setpts=PTS-STARTPTS[m];[0:v][1:v][m]concat=n=3:v=1:a=0[v];"
           "[4:a]atrim=0:3[s];[3:a][s][5:a]concat=n=3:v=0:a=1[a]",
           "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
           "-metadata", "creation_time=2026-12-17T20:00:00Z", os.path.join(raw, "talk.mp4"))
        ff("-f", "lavfi", "-i", "testsrc=s=640x360:r=30:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           os.path.join(raw, "broll.mp4"))
        with open(os.path.join(raw, "talk.srt"), "w") as f:
            f.write("1\n00:00:00,300 --> 00:00:02,500\nThis is where it clicked.\n\n2\n00:00:06,200 --> 00:00:08,500\n(laughs) the crow took it\n")
        with open(os.path.join(cls.proj, "notes", "2026-12-17 shoot.md"), "w") as f:
            f.write("- talk.mp4 @ 0:07 use this for the open\n- broll.mp4 @ 0:01 nice texture\n- talk.mp4 @ 9:00 way past the end\n")
        code, out, err = skim(cls.proj, "scan")
        assert code == 0, err
        with open(os.path.join(cls.proj, "skim", "index.json")) as f:
            cls.idx = json.load(f)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.proj, ignore_errors=True)

    def shots(self, clip):
        return next(c for c in self.idx["clips"] if c["id"] == clip)["shots"]

    def test_scene_cuts_split_shots(self):
        spans = [(s["in"], s["out"]) for s in self.shots("talk")]
        self.assertEqual(len(spans), 3, spans)
        self.assertAlmostEqual(spans[1][0], 3.0, delta=0.15)
        self.assertAlmostEqual(spans[2][0], 6.0, delta=0.15)

    def test_transcript_laughter_and_silence(self):
        s3 = self.shots("talk")[2]
        self.assertIn("crow", s3["said"])
        self.assertIn("laughter", s3["audio"])
        self.assertIn("funny", s3["kind"])
        self.assertIn("silence", self.shots("talk")[1]["audio"])

    def test_notes_land_on_the_right_shot(self):
        self.assertIn("use this for the open", self.shots("talk")[2]["notes"])
        self.assertIn("nice texture", self.shots("broll")[0]["notes"])
        # a note past the end goes to the nearest shot, never lost
        self.assertIn("way past the end", self.shots("talk")[-1]["notes"])

    def test_source_media_untouched_and_outputs_under_skim(self):
        self.assertEqual(sorted(os.listdir(os.path.join(self.proj, "raw"))), ["broll.mp4", "talk.mp4", "talk.srt"])
        for c in self.idx["clips"]:
            for s in c["shots"]:
                for st in s["stills"]:
                    self.assertTrue(st.startswith("skim/"), st)

    def test_quality_filter_drops_flat_card(self):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("opencv not installed")
        flat = self.shots("talk")[1]
        self.assertFalse(flat["quality"]["keep"])
        self.assertIn("soft", flat["quality"]["why_not"])

    def test_search(self):
        code, out, _ = skim(self.proj, "search", "crow open", "--json", "--all")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["shot"], "talk_s003")

    def test_import_descriptions(self):
        p = os.path.join(self.proj, "desc.json")
        with open(p, "w") as f:
            json.dump({"broll_s001": {"looks": "test card, static", "kind": ["b-roll"]}, "bogus": {"looks": "x"}}, f)
        code, out, _ = skim(self.proj, "describe", "--import", p)
        self.assertEqual(code, 0)
        self.assertIn("imported 1", out)

    def test_options_storyboard_cut_hyperframes(self):
        with open(os.path.join(self.proj, "skim", "options.json"), "w") as f:
            json.dump({"options": [
                {"id": "A", "title": "Cold open", "beats": [
                    {"shot": "talk_s003", "why": "laugh first", "text": "it took it"},
                    {"shot": "talk_s001", "why": "payoff", "broll": [{"shot": "broll_s001", "at": 0.5, "dur": 1.5}]}]},
                {"id": "B", "title": "Vertical", "format": "9:16", "beats": [{"clip": "talk", "in": 6.0, "out": 8.0}]}]}, f)
        code, out, err = skim(self.proj, "storyboard")
        self.assertEqual(code, 0, err)
        page = open(os.path.join(self.proj, "skim", "storyboard.html")).read()
        self.assertIn("Cold open", page)
        self.assertIn("laugh first", page)

        code, out, err = skim(self.proj, "cut", "A")
        self.assertEqual(code, 0, err)
        mp4 = os.path.join(self.proj, "skim", "out", "A-16x9-rough.mp4")
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", mp4],
                                         capture_output=True, text=True).stdout)
        self.assertAlmostEqual(float(info["format"]["duration"]), 6.0, delta=0.2)
        self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})
        # never overwritten
        code, _, err = skim(self.proj, "cut", "A")
        self.assertNotEqual(code, 0)
        self.assertIn("never overwritten", err)

        code, _, err = skim(self.proj, "cut", "B")
        self.assertEqual(code, 0, err)
        v = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-print_format", "json", "-show_streams",
                                       os.path.join(self.proj, "skim", "out", "B-9x16-rough.mp4")], capture_output=True, text=True).stdout)
        self.assertEqual((v["streams"][0]["width"], v["streams"][0]["height"]), (1080, 1920))

        code, _, err = skim(self.proj, "hyperframes", "A")
        self.assertEqual(code, 0, err)
        comp = open(os.path.join(self.proj, "skim", "hyperframes", "A-16x9", "index.html")).read()
        self.assertIn('data-composition-id="a-cold-open"', comp)
        self.assertIn('data-media-start="6.000"', comp)
        self.assertIn('data-track-index="1"', comp)
        self.assertIn('class="clip caption"', comp)
        self.assertTrue(os.path.islink(os.path.join(self.proj, "skim", "hyperframes", "A-16x9", "assets", "talk.mp4")))
        code, _, _ = skim(self.proj, "hyperframes", "A")
        self.assertNotEqual(code, 0)

    def test_bad_options_are_reported(self):
        d = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(self.proj, "skim"), os.path.join(d, "skim"), symlinks=True)
            with open(os.path.join(d, "skim", "options.json"), "w") as f:
                json.dump({"options": [{"id": "X", "beats": [{"shot": "nope"}, {"why": "no source"}]}]}, f)
            code, _, err = skim(d, "storyboard")
            self.assertNotEqual(code, 0)
            self.assertIn("unknown shot nope", err)
            self.assertIn("needs a shot id", err)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_ollama_backend_with_fake_server(self):
        import http.server
        import threading
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"models":[]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(body)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"response": json.dumps({"looks": "wide test shot", "kind": ["b-roll"]})}).encode())

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        d = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(self.proj, "skim"), os.path.join(d, "skim"), symlinks=True)
            for sub in ("raw",):
                os.symlink(os.path.join(self.proj, sub), os.path.join(d, sub))
            with open(os.path.join(d, "skim", "config.json"), "w") as f:
                json.dump({"vision": {"backend": "ollama", "ollama_url": f"http://127.0.0.1:{srv.server_port}", "model": "fake-vl"}}, f)
            code, out, err = skim(d, "describe", "--redo")
            self.assertEqual(code, 0, err)
            self.assertTrue(seen and seen[0]["model"] == "fake-vl" and seen[0]["images"])
            idx = json.load(open(os.path.join(d, "skim", "index.json")))
            looked = [s for c in idx["clips"] for s in c["shots"] if s.get("looks") == "wide test shot"]
            self.assertEqual(len(looked), len(seen))
        finally:
            srv.shutdown()
            shutil.rmtree(d, ignore_errors=True)

    def test_emotion_claude_path_flags_sarcasm(self):
        d = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(self.proj, "skim"), os.path.join(d, "skim"), symlinks=True)
            os.symlink(os.path.join(self.proj, "raw"), os.path.join(d, "raw"))
            code, out, err = skim(d, "emotion", "--backend", "claude")
            self.assertEqual(code, 0, err)
            todo = json.load(open(os.path.join(d, "skim", "emotion_todo.json")))["segments"]
            keys = {t["key"] for t in todo}
            self.assertEqual(keys, {"talk@0.30", "talk@6.20"})
            with open(os.path.join(d, "e.json"), "w") as f:
                json.dump({"talk@6.20": {"words": "amused", "voice": "annoyed", "tone": "sarcastic"}, "talk@0.30": {"words": "angry", "face": "angry"}}, f)
            home = tempfile.mkdtemp()
            r = subprocess.run([sys.executable, "-P", SKIM, "-C", d, "emotion", "--import", os.path.join(d, "e.json")],
                               capture_output=True, text=True, env={**os.environ, "MOONROOM_HOME": home})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("1 tone labels", r.stdout)
            lab = [json.loads(x) for x in open(os.path.join(home, "voice_labels.jsonl"))]
            self.assertEqual(lab[0]["tone"], "sarcastic")
            self.assertIsNotNone(lab[0]["contour"])
            self.assertEqual(os.stat(os.path.join(home, "voice_labels.jsonl")).st_mode & 0o777, 0o600)
            shutil.rmtree(home, ignore_errors=True)
            idx = json.load(open(os.path.join(d, "skim", "index.json")))
            shots = {s["id"]: s for c in idx["clips"] for s in c["shots"]}
            self.assertIn("possible-sarcasm", shots["talk_s003"]["emotion"]["tags"])
            self.assertIn("angry", shots["talk_s001"]["kind"])
            # re-import with a calmer reading: stale emotion kinds go away
            with open(os.path.join(d, "e2.json"), "w") as f:
                json.dump({"talk@0.30": {"words": "neutral", "face": "neutral"}}, f)
            skim(d, "emotion", "--import", os.path.join(d, "e2.json"))
            idx = json.load(open(os.path.join(d, "skim", "index.json")))
            s1 = next(s for c in idx["clips"] for s in c["shots"] if s["id"] == "talk_s001")
            self.assertNotIn("angry", s1["kind"])
            code, out, _ = skim(d, "search", "sarcasm", "--json", "--all")
            self.assertEqual(json.loads(out)[0]["shot"], "talk_s003")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_emotion_models_path_with_fake_voice_model(self):
        d = tempfile.mkdtemp()
        fake = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(fake, "funasr"))
            with open(os.path.join(fake, "funasr", "__init__.py"), "w") as f:
                f.write("class AutoModel:\n    def __init__(self, **kw): self.kw = kw\n"
                        "    def generate(self, path, **kw):\n"
                        "        import os; assert os.path.getsize(path) > 44\n"
                        "        return [{'labels': ['生气/angry', '中立/neutral'], 'scores': [0.8, 0.2]}]\n")
            shutil.copytree(os.path.join(self.proj, "skim"), os.path.join(d, "skim"), symlinks=True)
            os.symlink(os.path.join(self.proj, "raw"), os.path.join(d, "raw"))
            r = subprocess.run([sys.executable, "-P", SKIM, "-C", d, "emotion"], capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": fake})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("voice=on", r.stdout)
            idx = json.load(open(os.path.join(d, "skim", "index.json")))
            seg = idx["clips"][[c["id"] for c in idx["clips"]].index("talk")]["transcript"][0]
            self.assertEqual(seg["reading"]["voice"]["label"], "angry")
            self.assertIn("angry", seg["emotion"]["tags"])
        finally:
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(fake, ignore_errors=True)


class Pure(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.dirname(SKIM))
        import skim as mod
        self.m = mod

    def test_make_shots_folds_short_and_splits_long(self):
        self.assertEqual(self.m.make_shots([0.4, 5.0], 10.0, 1.0, 12.0), [(0.0, 5.0), (5.0, 10.0)])
        self.assertEqual(len(self.m.make_shots([], 30.0, 1.0, 12.0)), 3)

    def test_srt_parse(self):
        segs = self.m.parse_srt_like("1\n00:01:02,500 --> 00:01:04,000\nhi there\n")
        self.assertEqual(segs, [{"start": 62.5, "end": 64.0, "text": "hi there"}])

    def test_fuse_agreement_and_mismatch(self):
        f = self.m.fuse
        r = f({"words": "angry", "voice": {"label": "angry"}, "face": "angry"})
        self.assertEqual(r["confidence"], "high")
        self.assertEqual(r["flags"], [])
        r = f({"words": "happy", "voice": {"label": "angry"}})
        self.assertIn("possible-sarcasm", r["tags"])
        r = f({"words": "excited", "prosody": {"style": "flat"}})
        self.assertIn("possible-sarcasm", r["tags"])
        r = f({"prosody": {"style": "flat"}})
        self.assertEqual(r["tags"], ["deadpan"])
        r = f({"words": "excited", "prosody": {"style": "flat"}, "laugh": True})
        self.assertNotIn("possible-sarcasm", r["tags"])

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_prosody_flat_vs_animated(self):
        np = self.m.try_import("numpy")
        if not np:
            self.skipTest("numpy not installed")
        def pcm(expr):
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=16000:d=3",
                                "-ac", "1", "-f", "s16le", "-"], capture_output=True, check=True)
            return r.stdout
        flat = self.m.prosody(pcm("0.3*sin(2*PI*180*t)"), "one two three four five six", 3.0, np)
        lively = self.m.prosody(pcm("0.4*(0.6+0.4*sin(2*PI*1.5*t))*sin(2*PI*(130*t+60*t*t))"), "one two three", 3.0, np)
        self.assertEqual(flat["style"], "flat")
        self.assertAlmostEqual(flat["pitch"], 180, delta=10)
        self.assertEqual(flat["wps"], 2.0)
        self.assertEqual(lively["style"], "animated")

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_voice_features_contour_and_pauses(self):
        np = self.m.try_import("numpy")
        if not np:
            self.skipTest("numpy not installed")
        def pcm(expr, d=3):
            return subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=16000:d={d}",
                                   "-ac", "1", "-f", "s16le", "-"], capture_output=True, check=True).stdout
        rising = self.m.voice_features(pcm("0.4*sin(2*PI*(120*t+30*t*t))"), "a b c", 3.0, 1.2, np)
        self.assertGreater(rising["contour"]["pitch_change_st"], 4)
        gap = self.m.voice_features(pcm("0.4*sin(2*PI*200*t)*(lt(t,1)+gt(t,1.8))"), "a b", 3.0, None, np)
        self.assertAlmostEqual(gap["contour"]["pause_inside"], 0.8, delta=0.15)
        base = {"wps": (2.5, 0.3), "pitch_range_st": (4.0, 1.0)}
        words = self.m.voice_summary({"contour": {**rising["contour"], "wps": 1.2, "pitch_range_st": 0.5}}, base)
        self.assertIn("rises", words)
        self.assertIn("1.2 s pause before", words)
        self.assertIn("slow", words)
        self.assertIn("monotone", words)

    def test_learn_and_predict_personal_model(self):
        if not (self.m.try_import("numpy") and self.m.try_import("sklearn")):
            self.skipTest("numpy/scikit-learn not installed")
        import random
        home = tempfile.mkdtemp()
        try:
            rnd = random.Random(1)
            with open(os.path.join(home, "voice_labels.jsonl"), "w") as f:
                for i in range(40):
                    tone = "sarcastic" if i % 2 else "excited"
                    c = {k: rnd.gauss(0, 1) for k in self.m.CONTOUR_KEYS}
                    c["pitch_range_st"] = (1.0 if tone == "sarcastic" else 7.0) + rnd.gauss(0, 0.5)
                    c["pitch_change_st"] = (-4.0 if tone == "sarcastic" else 3.0) + rnd.gauss(0, 0.7)
                    f.write(json.dumps({"project": "/p", "key": f"k{i}", "speaker": "me", "tone": tone, "contour": c, "egemaps": None}) + "\n")
            env = {**os.environ, "MOONROOM_HOME": home}
            r = subprocess.run([sys.executable, "-P", SKIM, "learn"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            model = json.load(open(os.path.join(home, "voice-models", "me.json")))
            self.assertGreaterEqual(model["cv_accuracy"], 0.9)
            np = self.m.try_import("numpy")
            flat = {"contour": {k: 0.0 for k in self.m.CONTOUR_KEYS} | {"pitch_range_st": 1.2, "pitch_change_st": -3.5}}
            self.assertEqual(self.m.personal_predict(model, flat, np)["label"], "sarcastic")
            r = subprocess.run([sys.executable, "-P", SKIM, "learn", "--speaker", "nobody"], capture_output=True, text=True, env=env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not enough labelled lines", r.stderr)
        finally:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
