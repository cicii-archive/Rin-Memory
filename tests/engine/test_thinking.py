import io
import json
import unittest
from unittest.mock import patch

from rin2.deepseek import DeepSeek, MODEL, Offline


class ThinkingSettings(unittest.TestCase):
    def test_only_graph_uses_low(self):
        client = DeepSeek()
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
        with patch.object(client, "_request", return_value=reply) as request:
            client.build([])
            client.step("合成查询", [])
        graph, step = [call.args[2] for call in request.call_args_list]
        self.assertEqual(graph["model"], MODEL)
        self.assertEqual(step["model"], MODEL)
        self.assertEqual(graph["thinking"], {"type": "enabled"})
        self.assertEqual(graph["reasoning_effort"], "low")
        self.assertEqual(graph["max_tokens"], 16384)
        self.assertEqual(step["max_tokens"], 2048)
        self.assertEqual([call.args[3] for call in request.call_args_list], [120, 15])
        self.assertEqual(step["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", step)

    def test_response_limits(self):
        client = DeepSeek()
        message = {"reasoning_content": "例" * 23000, "content": '{"events":[]}'}
        data = {"choices": [{"finish_reason": "stop", "message": message}]}
        raw = json.dumps(data, ensure_ascii=False).encode("utf8")
        self.assertGreater(len(raw), 64 * 1024)
        with patch("rin2.deepseek.read_key", return_value="synthetic"), \
             patch("rin2.deepseek.http.client.HTTPSConnection") as connect:
            res = connect.return_value.getresponse.return_value
            res.status = 200
            def supply(body):
                res.read.side_effect = io.BytesIO(body).read
            supply(raw)
            self.assertEqual(client.build([]), {"events": []})
            supply(raw)
            with self.assertRaises(Offline):
                client.step("sample", [])
            boundary = raw.ljust(256 * 1024)
            supply(boundary)
            self.assertEqual(client.build([], timeout=7), {"events": []})
            self.assertEqual(connect.call_args.kwargs["timeout"], 7)
            supply(boundary + b" ")
            with self.assertRaises(Offline):
                client.build([])
            data["choices"][0]["finish_reason"] = "length"
            supply(json.dumps(data).encode())
            with self.assertRaisesRegex(Offline, "incomplete output"):
                client.build([])
