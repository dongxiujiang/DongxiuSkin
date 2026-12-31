"""换肤 LCU 底层错误诊断与回退机制单元测试。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from dongxiuskin.core.lcu import DongxiuSkinLcuClient


class TestSkinLcuDiagnostics(unittest.TestCase):
    def _make_client(self) -> DongxiuSkinLcuClient:
        return DongxiuSkinLcuClient(None, "")

    def test_set_selected_skin_reports_readback_error(self) -> None:
        client = self._make_client()
        with patch.object(client, "dongxiuskin_patch", return_value={}), \
             patch.object(client, "dongxiuskin_selected_skin_id", side_effect=RuntimeError("LCU disconnected")):
            res = client.dongxiuskin_set_selected_skin(103, 103001)
        self.assertEqual(res["requested"], 103001)
        self.assertEqual(res["applied"], 0)
        self.assertFalse(res["confirmed"])
        self.assertEqual(res["readback_error"], "LCU disconnected")

    def test_force_base_skin_records_action_failure_and_falls_back(self) -> None:
        client = self._make_client()
        session = {
            "localPlayerCellId": 1,
            "actions": [[{"id": 42, "actorCellId": 1, "type": "pick", "completed": False}]],
        }

        def _fake_patch(path: str, _body: dict):
            if "/actions/42" in path:
                raise RuntimeError("HTTP 403 action locked")
            return {}

        with patch.object(client, "dongxiuskin_get", return_value=session), \
             patch.object(client, "dongxiuskin_patch", side_effect=_fake_patch), \
             patch.object(client, "dongxiuskin_selected_skin_id", return_value=103000):
            res = client.dongxiuskin_force_base_skin(103)

        self.assertEqual(res["base_id"], 103000)
        self.assertEqual(res["method"], "my-selection")
        self.assertTrue(res["confirmed"])
        self.assertEqual(res["errors"], ["action:HTTP 403 action locked"])

    def test_force_base_skin_exposes_all_errors_when_both_paths_fail(self) -> None:
        client = self._make_client()
        session = {
            "localPlayerCellId": 1,
            "actions": [[{"id": 7, "actorCellId": 1, "type": "pick", "completed": False}]],
        }
        with patch.object(client, "dongxiuskin_get", return_value=session), \
             patch.object(client, "dongxiuskin_patch", side_effect=RuntimeError("HTTP 500")), \
             patch.object(client, "dongxiuskin_selected_skin_id", side_effect=RuntimeError("timeout")):
            res = client.dongxiuskin_force_base_skin(103)

        self.assertEqual(res["method"], "")
        self.assertFalse(res["confirmed"])
        self.assertEqual(res["errors"], ["action:HTTP 500", "my-selection:HTTP 500", "readback:timeout"])


if __name__ == "__main__":
    unittest.main()
