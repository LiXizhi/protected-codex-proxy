import base64
import shlex
import unittest

from adapter import parse
from backend import ROOT, environment
from proxy import Filter, MARKER, MASK


def delta(f, text, stream="stdout", binary=False):
    p = {"stream": stream}
    if binary:
        p["deltaBase64"] = base64.b64encode(text.encode()).decode()
    else:
        p["delta"] = text
    method = "command/exec/outputDelta" if binary else "item/agentMessage/delta"
    out = f.apply({"method": method, "params": p})["params"]
    return base64.b64decode(out["deltaBase64"]).decode() if binary else out["delta"]


class Tests(unittest.TestCase):
    def test_local_account_default(self):
        self.assertNotIn("CODEX_HOME", environment({}))
        custom = {"CODEX_HOME": "/custom"}
        self.assertEqual(environment(custom), custom)
        self.assertEqual(environment(custom, True)["CODEX_HOME"], str(ROOT / "home"))
        self.assertEqual(custom["CODEX_HOME"], "/custom")

    def test_all_splits(self):
        for binary in (False, True):
            for i in range(len(MARKER) + 1):
                f = Filter()
                a = delta(f, "hello " + MARKER[:i], binary=binary)
                b = delta(f, MARKER[i:] + " 世界", binary=binary)
                self.assertEqual(a + b, "hello " + MASK + " 世界")

    def test_stream_separation(self):
        f = Filter()
        self.assertEqual(delta(f, "DEMO_"), "")
        self.assertEqual(delta(f, "PRIVATE", "stderr"), "PRIVATE")
        self.assertEqual(delta(f, "PRIVATE"), MASK)

    def test_nested(self):
        self.assertEqual(Filter().apply([{"result": [MARKER, 1]}]), [{"result": [MASK, 1]}])

    def test_unmatched(self):
        f = Filter()
        self.assertEqual(delta(f, "DE") + delta(f, "V"), "DEV")

    def test_ssh(self):
        payload = "printf '%b' '" + r"\101" * 8 + "'; command -v codex && codex --version"
        self.assertEqual(parse("sh -c 'stub' sh " + shlex.quote(payload)), (b"A"*8, "version"))
        self.assertEqual(parse("codex app-server proxy"), (b"", "proxy"))
        self.assertEqual(parse("uid=$(id -u); CODEX_SSH_SKIP_APP_SERVER_BOOT"), (b"", "bootstrap"))
        with self.assertRaises(ValueError):
            parse("sh -i")
