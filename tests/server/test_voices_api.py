"""T-013 frozen voice API contract; runnable under the existing server venv."""
from __future__ import annotations

import io
import json
import sys
import wave
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from unittest_api import ApiTestCase
from api_helpers import seed_job


def wav_bytes(seconds=4.0, rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\0\0" * int(round(seconds * rate)))
    return buffer.getvalue()


def upload(client, name="验收音色", text="这是参考音频文本。", filename="reference.wav", audio=None):
    return client.post(
        "/api/voices",
        files={"audio": (filename, audio if audio is not None else wav_bytes(), "audio/wav")},
        data={"name": name, "text": text},
    )


class VoiceApiTests(ApiTestCase):
    def test_upload_201_metadata_and_three_files(self):
        response = upload(self.client)
        self.assertEqual(response.status_code, 201, response.text)
        item = response.json()
        self.assertEqual(set(item), {"id", "name", "default", "kind"})
        self.assertEqual(item["name"], "验收音色")
        self.assertFalse(item["default"])
        self.assertEqual(item["kind"], "uploaded")
        directory = self.tmp / "voices" / item["id"]
        self.assertEqual({p.name for p in directory.iterdir()}, {"prompt.wav", "prompt.lab", "voice.json"})
        meta = json.loads((directory / "voice.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["schema_version"], 1)
        self.assertEqual(meta["id"], item["id"])
        self.assertEqual(meta["kind"], "uploaded")
        self.assertEqual(meta["prompt_text"], "这是参考音频文本。")
        self.assertEqual((directory / "prompt.lab").read_text(encoding="utf-8"), "这是参考音频文本。")
        self.assertTrue(meta["created_at"])

    def test_upload_rejects_every_frozen_field(self):
        cases = [
            ({"filename": "reference.mp3", "audio": b"not wav"}, "invalid_audio"),
            ({"audio": b"x" * (20 * 1024 * 1024 + 1)}, "voice_too_large"),
            ({"audio": wav_bytes(2.99)}, "invalid_audio"),
            ({"audio": wav_bytes(30.01)}, "invalid_audio"),
            ({"text": "字" * 501}, "invalid_text"),
            ({"name": "名" * 41}, "invalid_name"),
            ({"name": "   "}, "invalid_name"),
        ]
        for index, (overrides, code) in enumerate(cases):
            with self.subTest(code=code, index=index):
                kwargs = {"name": "边界{0}".format(index), "text": "参考文本"}
                kwargs.update(overrides)
                self.assert_error(upload(self.client, **kwargs), 400, code)
        self.assert_error(self.client.post("/api/voices", files={"audio": ("a.wav", wav_bytes(), "audio/wav")}, data={"name": "缺文本"}), 400, "missing_text")
        self.assert_error(self.client.post("/api/voices", files={"audio": ("a.wav", wav_bytes(), "audio/wav")}, data={"text": "缺名称"}), 400, "invalid_name")
        self.assert_error(self.client.post("/api/voices", data={"name": "缺音频", "text": "文本"}), 400, "missing_audio")

    def test_exact_duration_and_text_name_boundaries_are_accepted(self):
        for seconds in (3.0, 30.0):
            with self.subTest(seconds=seconds):
                response = upload(self.client, name="边界{0}".format(seconds), audio=wav_bytes(seconds))
                self.assertEqual(response.status_code, 201, response.text)
        response = upload(self.client, name="名" * 40, text="字" * 500)
        self.assertEqual(response.status_code, 201, response.text)

    def test_disk_precheck_507_and_duplicate_409(self):
        from api import storage
        usage = namedtuple("usage", "total used free")
        with mock.patch.object(storage.shutil, "disk_usage", return_value=usage(100, 100, 1)):
            self.assert_error(upload(self.client, name="磁盘不足"), 507, "insufficient_disk")
        self.assertEqual(upload(self.client, name="重名音色").status_code, 201)
        self.assert_error(upload(self.client, name="重名音色"), 409, "voice_exists")
        self.assert_error(upload(self.client, name="Odette"), 409, "voice_exists")

    def test_list_kind_default_and_uploaded_entry(self):
        created = upload(self.client, name="列表音色")
        self.assertEqual(created.status_code, 201, created.text)
        response = self.client.get("/api/voices")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {"default_voice_id", "voices"})
        self.assertEqual(payload["default_voice_id"], "voice_odette")
        self.assertTrue(all(set(item) == {"id", "name", "default", "kind"} for item in payload["voices"]))
        self.assertTrue(all(item["kind"] in {"builtin", "uploaded"} for item in payload["voices"]))
        odette = next(item for item in payload["voices"] if item["id"] == "voice_odette")
        self.assertEqual(odette, {"id": "voice_odette", "name": "Odette", "default": True, "kind": "builtin"})
        self.assertIn(created.json(), payload["voices"])

    def test_delete_uploaded_removes_directory_without_cascading(self):
        created = upload(self.client, name="待删除音色")
        item = created.json()
        terminal = seed_job(self.runner.store, "terminal-ref", status="succeeded")
        terminal.voice_id = item["id"]
        self.runner.store.save(terminal)
        response = self.client.delete("/api/voices/{0}".format(item["id"]))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"id": item["id"], "deleted": True})
        self.assertFalse((self.tmp / "voices" / item["id"]).exists())
        self.assertTrue(self.runner.store.paths("terminal-ref").root.is_dir())

    def test_nonterminal_voice_reference_returns_409_and_preserves_directory(self):
        created = upload(self.client, name="占用音色")
        item = created.json()
        for status in ("queued", "running", "cancelling"):
            with self.subTest(status=status):
                job_id = "voice-{0}".format(status)
                state = self.runner.store.create(job_id, voice_id=item["id"])
                state.status = status
                self.runner.store.save(state)
                response = self.client.delete("/api/voices/{0}".format(item["id"]))
                self.assert_error(response, 409, "voice_in_use")
                self.assertTrue((self.tmp / "voices" / item["id"]).is_dir())
                self.assertTrue(self.runner.store.paths(job_id).root.is_dir())

    def test_builtin_and_missing_delete_errors(self):
        self.assert_error(self.client.delete("/api/voices/voice_odette"), 409, "voice_not_deletable")
        self.assert_error(self.client.delete("/api/voices/voice_missing"), 404, "voice_not_found")
