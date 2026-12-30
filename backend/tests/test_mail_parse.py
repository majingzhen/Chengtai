import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest import TestCase

from chengtai.plugins.mail.parse import parse


SAMPLES = Path(__file__).parent / "mail_samples"
ADDRESS = "box@sample.invalid"
STAMP = datetime(2026, 12, 18, tzinfo=timezone.utc)


def sample(name):
    return (SAMPLES / (name + ".eml")).read_bytes().replace(b"[[long-body]]", b"x" * 20100)


class ParseTest(TestCase):
    def read(self, name):
        return parse(sample(name), ADDRESS, STAMP)

    def test_each_sample_is_deterministic(self):
        files = list(SAMPLES.glob("*.eml"))
        self.assertGreaterEqual(len(files), 10)
        for file in files:
            with self.subTest(file.stem):
                first = self.read(file.stem)
                second = self.read(file.stem)
                encode = lambda value: json.dumps(value, ensure_ascii=False,
                                                  default=lambda b: base64.b64encode(b).decode()).encode()
                self.assertEqual(encode(first), encode(second))
                self.assertLessEqual(len(first["content"]), 20000)
                self.assertNotIn("account_id", first)
                self.assertNotIn("source", first)

    def test_text_reply_and_headers(self):
        root, reply = self.read("plain"), self.read("reply")
        self.assertEqual(root["content"], "主题：Schedule\n\n请确认新版清单。")
        self.assertEqual((root["chat_id"], root["chat_type"], root["sender_id"], root["sender"]),
                         ("<root@sample.invalid>", "p2p", "a@sample.invalid", "Unit-A"))
        self.assertEqual(root["msg_time"], "2026-12-18T01:02:03+00:00")
        shifted = sample("plain").replace(b"01:02:03 +0000", b"09:02:03 +0800")
        self.assertEqual(parse(shifted, ADDRESS, STAMP)["msg_time"], root["msg_time"])
        self.assertEqual(reply["reply_to"], root["external_id"])
        self.assertEqual(reply["chat_id"], root["chat_id"])
        self.assertEqual(reply["chat_name"], root["chat_name"])
        self.assertEqual(reply["content"], "主题：Re: Fwd: Schedule\n\n正文回复")
        self.assertFalse(root["bulk"])
        self.assertEqual(root["direction"], "in")
        self.assertEqual(self.read("self")["direction"], "out")
        self.assertEqual(self.read("self")["chat_type"], "group")

    def test_body_charset_fallback_attachment_and_limits(self):
        html = self.read("html")
        self.assertEqual(html["content"], "主题：HTML\n\n第一段 & 通知\n第二段")
        self.assertEqual(html["body_html"], "<style>.hide{margin:0}</style><p>第一段 &amp; 通知</p><div>第二段</div>")
        self.assertIsNone(self.read("plain")["body_html"])
        self.assertEqual(self.read("gbk")["content"], "主题：中文\n\n中文")
        attachment = self.read("attachment")
        self.assertEqual(attachment["content"], "主题：File\n\nDraft\n附件：notes.txt")
        self.assertEqual(attachment["attachments"], [{
            "filename": "notes.txt", "content_type": "text/plain", "data": b"Private attachment",
        }])
        self.assertTrue(self.read("long")["content"].endswith("正文过长，已截断"))
        no_id = self.read("missing")
        self.assertRegex(no_id["external_id"], r"^nomid:[a-f0-9]{64}$")
        self.assertEqual(no_id["chat_id"], "subject:report")
        self.assertEqual(no_id["msg_time"], STAMP.isoformat())
        for encoding in ["utf-8", "gb18030"]:
            raw = b"Content-Type: text/plain; charset=unknown\r\n\r\n" + "中文".encode(encoding)
            self.assertTrue(parse(raw, ADDRESS, STAMP)["content"].endswith("中文"))

    def test_html_display_survives_meta_and_void_tags_in_head(self):
        raw = (
            b"From: Unit-A <a@sample.invalid>\r\nTo: box@sample.invalid\r\nSubject: Meta\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n\r\n"
            b"<!doctype html><html><head><meta charset=\"utf-8\"><link rel=\"stylesheet\" href=\"https://x/a.css\">"
            b"<base href=\"https://x/\"><title>t</title></head><body><p>\xe6\xad\xa3\xe6\x96\x87</p></body></html>"
        )
        data = parse(raw, ADDRESS, STAMP)
        self.assertIn("<p>正文</p>", data["body_html"])
        self.assertNotIn("meta", data["body_html"])
        self.assertNotIn("stylesheet", data["body_html"])

    def test_html_display_is_sanitized_and_keeps_plain_alternative(self):
        raw = (
            b"From: Unit-A <a@sample.invalid>\r\nTo: box@sample.invalid\r\nSubject: Safe\r\n"
            b"Content-Type: multipart/alternative; boundary=cut\r\n\r\n"
            b"--cut\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nplain text\r\n"
            b"--cut\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            b"<html><head><style>p{color:red;background:url(https://tracker.example/a.png)}</style></head>"
            b"<body onload=\"evil()\"><p onclick=\"evil()\">Hi <a href=\"javascript:alert(1)\">bad</a> "
            b"<a href=\"https://example.com\">good</a></p><script>evil()</script>"
            b"<img src=\"https://tracker.example/p.gif\" onerror=\"evil()\"></body></html>"
            b"\r\n--cut--\r\n"
        )
        data = parse(raw, ADDRESS, STAMP)
        self.assertEqual(data["content"], "主题：Safe\n\nplain text")
        html = data["body_html"]
        self.assertIn("<p>Hi ", html)
        self.assertIn('href="https://example.com"', html)
        self.assertIn('target="_blank"', html)
        self.assertNotIn("evil", html)
        self.assertNotIn("javascript", html)
        self.assertNotIn("tracker.example", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("onload", html)
        self.assertNotIn("<img", html)
        self.assertIn("background:none", html)

    def test_history_boundaries_and_bulk_headers(self):
        for boundary in ("在 周五 写道：", "-----原始邮件-----", "-----Original Message-----", "发件人：A"):
            raw = ("Subject: text\n\n收到\n" + boundary + "\n原文").encode()
            self.assertEqual(parse(raw, ADDRESS, STAMP)["content"], "主题：text\n\n收到")
        self.assertTrue(self.read("subscription")["bulk"])
        self.assertTrue(self.read("notification")["bulk"])
        for header in (b"List-Id: x", b"Precedence: junk", b"Auto-Submitted: auto-replied"):
            self.assertTrue(parse(header + b"\n" + sample("plain"), ADDRESS, STAMP)["bulk"])
        self.assertFalse(parse(b"Auto-Submitted: no\n" + sample("plain"), ADDRESS, STAMP)["bulk"])
