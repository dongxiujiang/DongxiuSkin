"""MayhemVideoExtractDialog - 客户端内置视频转文本（字幕/离线ASR）套路提取与核验弹窗。"""
from __future__ import annotations

import re
import threading
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.mayhem_auth import get_auth_status
from ..core.mayhem_data import DongxiuSkinMayhemDataStore
from ..core.mayhem_engine import DongxiuSkinMayhemEngine
from ..core.mayhem_video_extractor import (
    DongxiuSkinMayhemVideoExtractor,
    VideoExtractionResult,
    has_video_extractor_runtime,
)


class MayhemVideoExtractDialog(QDialog):
    """内置视频链接/单英雄教学自动提取套路对话框（支持 B站 & 抖音，全程后台线程不卡 UI）。"""

    _sig_progress = Signal(str)
    _sig_extracted = Signal(object)  # VideoExtractionResult
    _sig_search_done = Signal(list)

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        engine: DongxiuSkinMayhemEngine,
        champion_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.engine = engine
        self.champion_id = str(champion_id)
        self.champion_name = str((store.champions.get(self.champion_id) or {}).get("name") or self.champion_id)
        self._extractor = DongxiuSkinMayhemVideoExtractor(store)
        self._last_result: VideoExtractionResult | None = None
        self._busy = False

        self.setWindowTitle(f"📹 视频转文本提取【{self.champion_name}】真实套路")
        self.setMinimumSize(640, 560)
        self._build_ui()

        self._sig_progress.connect(self._on_progress)
        self._sig_extracted.connect(self._on_extracted)
        self._sig_search_done.connect(self._on_search_done)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 环境 + B站/抖音一键扫码登录状态条
        env_row = QHBoxLayout()
        env_row.setSpacing(8)
        rt = has_video_extractor_runtime()
        rt_ok = rt["yt_dlp"] and rt["faster_whisper"]
        rt_txt = (
            "✓ 视频提取 (yt-dlp + 本地中文ASR) 就绪"
            if rt_ok
            else "⚠️ 缺少 yt-dlp 或 faster-whisper"
        )
        self.lbl_env = QLabel(rt_txt, self)
        self.lbl_env.setWordWrap(True)
        self.lbl_env.setStyleSheet(
            f"color: {'#047857' if rt_ok else '#b45309'}; "
            f"background: {'rgba(16,185,129,18)' if rt_ok else 'rgba(245,158,11,22)'}; "
            "border-radius: 6px; padding: 5px 10px; font-size: 11px; font-weight: 600;"
        )
        self.btn_auth = QPushButton("🔑 B站/抖音扫码登录", self)
        self.btn_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auth.setToolTip("手机一键扫码登录 B站/抖音（免 412 限流、解锁 B站官方字幕与抖音链接）")
        self.btn_auth.setStyleSheet(
            "QPushButton { background: rgba(124,58,237,18); color: #6d28d9; border: 1px solid rgba(124,58,237,110); "
            "border-radius: 6px; padding: 5px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(124,58,237,34); }"
        )
        self.btn_auth.clicked.connect(self._open_auth_manager)
        env_row.addWidget(self.lbl_env, 1)
        env_row.addWidget(self.btn_auth)
        root.addLayout(env_row)
        self._refresh_auth_badge()

        # 1) 输入链接 / 搜索当前英雄教学
        in_row = QHBoxLayout()
        in_row.setSpacing(6)
        self.ed_url = QLineEdit(self)
        self.ed_url.setPlaceholderText("粘贴 B 站 BV 号 / 视频链接 / 抖音分享口令...")
        self.btn_extract = QPushButton("开始提取文本", self)
        self.btn_extract.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_extract.setStyleSheet(
            "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
            "border-radius: 6px; padding: 5px 12px; font-weight: 700; }"
        )
        self.btn_extract.clicked.connect(self._start_extract)

        self.btn_search_hero = QPushButton(f"🔍 搜{self.champion_name}B站教学", self)
        self.btn_search_hero.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_search_hero.setStyleSheet(
            "QPushButton { background: rgba(234,88,12,18); color: #c2410c; border: 1px solid rgba(234,88,12,110); "
            "border-radius: 6px; padding: 5px 10px; font-weight: 700; }"
        )
        self.btn_search_hero.clicked.connect(self._start_search_hero)

        in_row.addWidget(self.ed_url, 1)
        in_row.addWidget(self.btn_extract)
        in_row.addWidget(self.btn_search_hero)
        root.addLayout(in_row)

        # 候选教学视频列表容器（点一下直接填充并开始提取）
        self.cand_wrap = QFrame(self)
        self.cand_wrap.setObjectName("SubCard")
        self.cand_lay = QVBoxLayout(self.cand_wrap)
        self.cand_lay.setContentsMargins(8, 6, 8, 6)
        self.cand_lay.setSpacing(4)
        self.cand_wrap.hide()
        root.addWidget(self.cand_wrap)

        # 进度条提示
        self.lbl_status = QLabel("输入视频链接或点击右侧「搜B站教学」开始提取。", self)
        self.lbl_status.setObjectName("MutedLabel")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        # 2) 结构化核验编辑表单
        form_card = QFrame(self)
        form_card.setObjectName("SubCard")
        form = QFormLayout(form_card)
        form.setContentsMargins(10, 10, 10, 10)
        form.setSpacing(8)

        self.ed_name = QLineEdit(form_card)
        self.ed_name.setPlaceholderText("提取后自动填入，也可手动输入套路名")
        self.ed_name.textChanged.connect(self._update_save_enabled)
        self.ed_augs = QLineEdit(form_card)
        self.ed_augs.setPlaceholderText("国服海克斯名，顿号/逗号分隔（可手动增删改）")
        self.ed_items = QLineEdit(form_card)
        self.ed_items.setPlaceholderText("国服装备名，按出装顺序顿号/逗号分隔（可手动增删改）")
        self.ed_skill = QLineEdit(form_card)
        self.ed_skill.setPlaceholderText("原文未提及则留空，绝不盲猜（如：11级前不学W · 1级E主Q）")
        self.ed_skill_tip = QLineEdit(form_card)
        self.ed_skill_tip.setPlaceholderText("加点或玩法要点（可选）")

        src_row = QHBoxLayout()
        self.lbl_src_url = QLabel("（提取后自动填入可验真原链接）", form_card)
        self.lbl_src_url.setObjectName("MutedLabel")
        self.btn_open_src = QPushButton("📎 打开原视频", form_card)
        self.btn_open_src.setEnabled(False)
        self.btn_open_src.clicked.connect(self._open_source_url)
        src_row.addWidget(self.lbl_src_url, 1)
        src_row.addWidget(self.btn_open_src)

        form.addRow("套路名称：", self.ed_name)
        form.addRow("核心海克斯：", self.ed_augs)
        form.addRow("实证装备：", self.ed_items)
        form.addRow("技能加点：", self.ed_skill)
        form.addRow("加点要点：", self.ed_skill_tip)
        form.addRow("来源链接：", src_row)
        root.addWidget(form_card)

        # 3) 原文逐字稿与证据句核验框
        lbl_ev = QLabel("原文证据句与语音逐字稿（用于核对是否真实、无误识别）：", self)
        lbl_ev.setStyleSheet("font-size: 11px; font-weight: 700;")
        root.addWidget(lbl_ev)
        self.txt_transcript = QPlainTextEdit(self)
        self.txt_transcript.setReadOnly(True)
        self.txt_transcript.setMinimumHeight(130)
        self.txt_transcript.setPlaceholderText("提取完成后将在此展示语音转文本原话与命中的装备/加点证据句...")
        root.addWidget(self.txt_transcript, 1)

        # 4) 底部操作按钮
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_save = QPushButton("确认保存（标记已核对）", self)
        self.btn_save.setEnabled(False)
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.setStyleSheet(
            "QPushButton { background: #059669; color: #ffffff; border: 1px solid #059669; "
            "border-radius: 6px; padding: 6px 14px; font-weight: 700; }"
            "QPushButton:disabled { background: #94a3b8; border-color: #94a3b8; }"
        )
        self.btn_save.clicked.connect(self._save_and_close)
        btn_close = QPushButton("关闭", self)
        btn_close.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)

    def _refresh_auth_badge(self) -> None:
        st = get_auth_status(self.store.data_dir)
        b_s = "B站✓" if st["bilibili_logged_in"] else "B站未登"
        d_s = "抖音✓" if st["douyin_logged_in"] else "抖音未登"
        self.btn_auth.setText(f"🔑 {b_s} · {d_s}")

    def _open_auth_manager(self) -> None:
        from .mayhem_auth_dialog import MayhemAuthManagerDialog

        dlg = MayhemAuthManagerDialog(self.store.data_dir, parent=self)
        dlg.exec()
        self._refresh_auth_badge()

    def _update_save_enabled(self) -> None:
        self.btn_save.setEnabled((not self._busy) and bool(self.ed_name.text().strip()))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.btn_extract.setEnabled(not busy)
        self.btn_search_hero.setEnabled(not busy)
        self._update_save_enabled()

    def _start_search_hero(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.lbl_status.setText(f"正在检索 B 站【{self.champion_name}】高播海克斯教学视频...")

        def _worker() -> None:
            res = self._extractor.search_hero_teaching_videos(self.champion_id, limit=4)
            self._sig_search_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_search_done(self, videos: list[dict[str, Any]]) -> None:
        self._set_busy(False)
        while self.cand_lay.count():
            item = self.cand_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        if not videos:
            self.cand_wrap.hide()
            self.lbl_status.setText(f"未搜到【{self.champion_name}】高播 B 站教学视频，可直接粘贴抖音/B站链接提取。")
            return
        hdr = QLabel(f"找到 {len(videos)} 个高播教学候选（点击任意一条立即转写提取）：", self.cand_wrap)
        hdr.setStyleSheet("font-size: 11px; font-weight: 700;")
        self.cand_lay.addWidget(hdr)
        for v in videos:
            play_s = f"{v['play'] / 10000:.1f}万播" if v["play"] >= 10000 else f"{v['play']}播"
            dur_s = f"{v['duration_sec'] // 60}:{v['duration_sec'] % 60:02d}"
            btn = QPushButton(f"▶ [{play_s} · {dur_s}] {v['title'][:46]}", self.cand_wrap)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("QPushButton { text-align: left; padding: 4px 8px; font-size: 11px; }")
            btn.clicked.connect(lambda _=False, u=v["url"]: self._pick_and_extract(u))
            self.cand_lay.addWidget(btn)
        self.cand_wrap.show()
        self.lbl_status.setText("点击上方任意教学视频即可自动转写并分析出装/加点。")

    def _pick_and_extract(self, url: str) -> None:
        self.ed_url.setText(url)
        self._start_extract()

    def _start_extract(self) -> None:
        raw = self.ed_url.text().strip()
        if not raw or self._busy:
            return
        self._set_busy(True)
        self.btn_save.setEnabled(False)
        self.lbl_status.setText("正在启动提取任务...")

        def _worker() -> None:
            res = self._extractor.extract_from_url(
                raw,
                champion_id_hint=self.champion_id,
                on_progress=lambda msg: self._sig_progress.emit(msg),
            )
            self._sig_extracted.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_progress(self, msg: str) -> None:
        self.lbl_status.setText(f"⏳ {msg}")

    def _on_extracted(self, res: VideoExtractionResult) -> None:
        self._set_busy(False)
        self._last_result = res
        if not res.ok:
            err_raw = str(res.error or "未知错误")
            is_llm_timeout = (
                getattr(res, "error_code", "") == "llm_unavailable"
                or bool(getattr(res, "retryable", False))
                or any(k in err_raw.lower() for k in ("timeout", "timed out", "超时", "llm", "502", "504"))
            )
            if is_llm_timeout:
                self.lbl_status.setText(
                    f"⏱️ 模型响应超时或暂不可用（单次超时 90 秒）：{err_raw}。"
                    "可点击「开始提取文本」重试，或参考下方逐字稿手动修改装备和海克斯后直接保存。"
                )
            else:
                self.lbl_status.setText(f"❌ 提取失败：{err_raw}")

            if res.title and not self.ed_name.text().strip():
                self.ed_name.setText(res.title[:48])
            if res.source_url:
                self.lbl_src_url.setText(res.source_url)
                self.btn_open_src.setEnabled(True)
            fallback_blocks: list[str] = []
            if res.transcript_text:
                fallback_blocks.append("=== 已抓取的语音/字幕文本（可据此手动填写上方装备与海克斯） ===\n" + res.transcript_text)
            elif getattr(res, "burned_in_ocr", ""):
                fallback_blocks.append("=== 已抓取的画面字幕 ===\n" + str(res.burned_in_ocr))
            if fallback_blocks:
                self.txt_transcript.setPlainText("\n\n".join(fallback_blocks))
            self._update_save_enabled()
            return

        if "llm" in res.transcript_source and ("ocr" in res.transcript_source or "hud" in res.transcript_source):
            src_label = "画面OCR+HUD+AI闭集核验"
        elif "llm" in res.transcript_source:
            src_label = "字幕/ASR+AI闭集核验"
        else:
            src_label = {"subtitle": "平台字幕", "asr": "本地中文ASR转写", "metadata_only": "仅简介"}.get(res.transcript_source, res.transcript_source)
        self.lbl_status.setText(
            f"✅ 提取完成（来源：{src_label} · 命中 {len(res.core_augments)} 海克斯 / {len(res.core_item_ids)} 装备"
            + (f" / 加点：{res.skill_order}" if res.skill_order else " / 原文未提加点")
            + "）— 请核对后点保存"
        )
        self.ed_name.setText(res.style_name)
        self.ed_augs.setText("、".join(res.core_augments))
        self.ed_items.setText("、".join(res.core_item_names))
        self.ed_skill.setText(res.skill_order)
        self.ed_skill_tip.setText(res.skill_tip)
        self.lbl_src_url.setText(res.source_url)
        self.btn_open_src.setEnabled(bool(res.source_url))
        self._update_save_enabled()

        blocks: list[str] = []
        if res.core_stage_note:
            blocks.append(f"=== 出门与合成节奏 ===\n🧭 {res.core_stage_note}")
        if res.situational_options:
            blocks.append(
                "=== 看阵容 / 局势可选补装（已从必出装中拆出） ===\n"
                + "\n".join(f"• {o.get('name', '')} —— {o.get('condition', '')}" for o in res.situational_options)
            )
        if res.evidence_quotes:
            blocks.append("=== 关键证据句 ===\n" + "\n".join(f"• {q}" for q in res.evidence_quotes))
        if res.transcript_text:
            blocks.append("=== 完整语音/字幕/简介文本 ===\n" + res.transcript_text)
        else:
            blocks.append("（该视频未提取到语音文本，仅解析了标题与简介）")
        self.txt_transcript.setPlainText("\n\n".join(blocks))

    def _open_source_url(self) -> None:
        if self._last_result and self._last_result.source_url:
            QDesktopServices.openUrl(QUrl(self._last_result.source_url))

    def _save_and_close(self) -> None:
        title = self.ed_name.text().strip()
        if not title:
            self.lbl_status.setText("⚠️ 请填写套路名称后再保存。")
            return
        raw_augs = [t.strip() for t in re.split(r"[,，、/\s]+", self.ed_augs.text().strip()) if t.strip()]
        resolved_augs: list[str] = []
        unknown_augs: list[str] = []
        for tk in raw_augs:
            m = self.engine.match_augment_text(tk)
            if m and m.confidence >= 0.65:
                an = m.name
            else:
                an = tk
                unknown_augs.append(tk)
            if an not in resolved_augs:
                resolved_augs.append(an)

        raw_items = [t.strip() for t in re.split(r"[,，、/\s]+", self.ed_items.text().strip()) if t.strip()]
        resolved_item_ids: list[str] = []
        resolved_item_names: list[str] = []
        unknown_items: list[str] = []
        for tk in raw_items:
            matched_ids = self.engine._resolve_item_ids_from_names([tk])
            if matched_ids:
                iid = str(matched_ids[0])
                if iid not in resolved_item_ids:
                    resolved_item_ids.append(iid)
                    cname = str((self.store.items.get(iid) or {}).get("name") or tk)
                    resolved_item_names.append(cname)
            else:
                unknown_items.append(tk)

        if unknown_items or unknown_augs:
            warn_parts: list[str] = []
            if unknown_items:
                warn_parts.append("未识别装备：" + "、".join(unknown_items))
            if unknown_augs:
                warn_parts.append("未识别海克斯：" + "、".join(unknown_augs))
            self.lbl_status.setText("⚠️ 请先修正拼写后再保存（" + "；".join(warn_parts) + "）。")
            return

        if not resolved_item_ids and not resolved_augs:
            self.lbl_status.setText("⚠️ 请至少填写 1 件有效装备或 1 个有效海克斯后再保存。")
            return

        core_set = set(resolved_item_ids[:6])
        res = self._last_result
        sit_opts = [
            o for o in ((res.situational_options if res else None) or [])
            if isinstance(o, dict) and str(o.get("itemId") or "") not in core_set
        ]
        entry = {
            "name": title,
            "coreAugments": resolved_augs[:4],
            "coreItemIds": resolved_item_ids[:6],
            "coreItems": resolved_item_names[:6],
            "coreStageNote": (res.core_stage_note if res else ""),
            "situationalOptions": sit_opts,
            "situationalItemIds": [str(o["itemId"]) for o in sit_opts if o.get("itemId")],
            "skillOrder": self.ed_skill.text().strip(),
            "skillTip": self.ed_skill_tip.text().strip(),
            "summary": (res.summary if res and res.ok else f"手动核对保存：{title}"),
            "sourceUrl": (res.source_url if res else self.ed_url.text().strip()),
            "userVerified": True,
        }
        self.store.add_custom_playstyle(self.champion_id, entry)
        self.accept()
