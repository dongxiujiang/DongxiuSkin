"""亚索(157) B站+抖音 双平台最新30条提取聚合对比窗口：
  - Tab 1：全部原始提取方案聚合（展示全部提取出的套路，并标注哪些被原逻辑过滤及原因）
  - Tab 2：按原来提取逻辑(build_creator_playstyle_entries)最终留存的方案

用法:
  python scripts/show_yasuo_comparison_window.py [--json <path>]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from dongxiuskin.core.mayhem_data import DongxiuSkinMayhemDataStore  # noqa: E402
from dongxiuskin.core.mayhem_engine import format_situational_short_tag  # noqa: E402

DEFAULT_JSON = Path(r"C:\Users\xiu\.gemini\antigravity\brain\de785315-aeb7-4723-9102-eb3443697e13\scratch\yasuo_60_audit.json")


class YasuoComparisonWindow(QMainWindow):
    def __init__(self, json_path: Path) -> None:
        super().__init__()
        self.store = DongxiuSkinMayhemDataStore(ROOT / "data" / "mayhem")
        self._pm_cache: dict[str, QPixmap] = {}
        self.data = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
        self._filter_mode = "all"

        self.setWindowTitle("亚索(157) 双平台最新提取聚合对比 — 全量提取 vs 原逻辑留存")
        self.resize(1240, 840)
        self._build_ui()

    def _get_item_pm(self, iid: str) -> QPixmap | None:
        if iid in self._pm_cache:
            return self._pm_cache[iid]
        p = self.store.get_item_icon_path(iid, fetch_if_missing=True)
        if p and p.exists():
            pm = QPixmap(str(p))
            if not pm.isNull():
                pm = pm.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                self._pm_cache[iid] = pm
                return pm
        return None

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        central.setStyleSheet("background: #f1f5f9; font-family: 'Microsoft YaHei UI', sans-serif;")
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        extracted_map: dict[str, dict] = self.data.get("extracted") or {}
        orig_kept: list[dict] = self.data.get("original_kept") or []
        all_rows = list(extracted_map.values())
        bili_n = sum(1 for r in all_rows if r.get("platform") != "抖音")
        dy_n = sum(1 for r in all_rows if r.get("platform") == "抖音")
        ok_rows = [r for r in all_rows if r.get("ok") and (r.get("core_item_ids") or r.get("situational_options"))]
        dropped_ok = [r for r in ok_rows if not r.get("original_logic_kept")]
        rejected_rows = [r for r in all_rows if not r.get("ok")]

        # 顶部总览统计条
        banner = QFrame(central)
        banner.setStyleSheet("QFrame { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 10px; }")
        bl = QVBoxLayout(banner)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(4)
        lbl_h = QLabel(
            f"⚔️ 亚索(157) 双平台最新提取聚合对比审核  |  共扫描 {len(all_rows)} 条（B站 {bili_n} · 抖音 {dy_n}）",
            banner,
        )
        lbl_h.setStyleSheet("font-size: 15px; font-weight: 800; color: #0f172a; border: none;")
        lbl_s = QLabel(
            f"📦 全部成功提取出方案：{len(ok_rows)} 套  |  🎯 按原逻辑最终留存：{len(orig_kept)} 套  |  "
            f"⚠️ 提取成功但被原逻辑过滤：{len(dropped_ok)} 套  |  🚫 无出装/拦截未提取：{len(rejected_rows)} 条",
            banner,
        )
        lbl_s.setStyleSheet("font-size: 12px; font-weight: 600; color: #334155; border: none;")
        bl.addWidget(lbl_h)
        bl.addWidget(lbl_s)
        root.addWidget(banner)

        self.tabs = QTabWidget(central)
        self.tabs.setStyleSheet(
            "QTabBar::tab { padding: 8px 18px; font-size: 12.5px; font-weight: 700; border-radius: 6px 6px 0 0; } "
            "QTabBar::tab:selected { background: #0284c7; color: #ffffff; } "
            "QTabBar::tab:!selected { background: #e2e8f0; color: #334155; }"
        )

        # Tab 1: 全部原始提取方案聚合
        tab1 = QWidget(self.tabs)
        t1_lay = QVBoxLayout(tab1)
        t1_lay.setContentsMargins(8, 8, 8, 8)
        t1_lay.setSpacing(8)

        frow = QHBoxLayout()
        frow.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("all_ok", f"全部有效提取 ({len(ok_rows)})"),
            ("dropped_ok", f"⚠️ 被原逻辑过滤掉的 ({len(dropped_ok)})"),
            ("kept", f"✅ 原逻辑保留的 ({len(orig_kept)})"),
            ("bili", f"📺 仅B站 ({sum(1 for r in ok_rows if r.get('platform') != '抖音')})"),
            ("douyin", f"🎵 仅抖音 ({sum(1 for r in ok_rows if r.get('platform') == '抖音')})"),
            ("rejected", f"🚫 提取阶段拦截明细 ({len(rejected_rows)})"),
        ):
            b = QPushButton(label, tab1)
            b.setCheckable(True)
            b.setChecked(key == "all_ok")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            frow.addWidget(b)
            self._filter_btns[key] = b
        frow.addStretch(1)
        t1_lay.addLayout(frow)

        self.scroll_all = QScrollArea(tab1)
        self.scroll_all.setWidgetResizable(True)
        self.scroll_all.setFrameShape(QFrame.Shape.NoFrame)
        self.all_inner = QWidget()
        self.all_lay = QVBoxLayout(self.all_inner)
        self.all_lay.setContentsMargins(2, 2, 6, 8)
        self.all_lay.setSpacing(10)
        self.all_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_all.setWidget(self.all_inner)
        t1_lay.addWidget(self.scroll_all, 1)

        # Tab 2: 按原来提取逻辑最终显示的方案
        tab2 = QWidget(self.tabs)
        t2_lay = QVBoxLayout(tab2)
        t2_lay.setContentsMargins(8, 8, 8, 8)
        self.scroll_orig = QScrollArea(tab2)
        self.scroll_orig.setWidgetResizable(True)
        self.scroll_orig.setFrameShape(QFrame.Shape.NoFrame)
        orig_inner = QWidget()
        orig_lay = QVBoxLayout(orig_inner)
        orig_lay.setContentsMargins(2, 2, 6, 8)
        orig_lay.setSpacing(10)
        orig_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll_orig.setWidget(orig_inner)
        t2_lay.addWidget(self.scroll_orig, 1)

        for e in orig_kept:
            card = self._build_entry_card(orig_inner, e)
            orig_lay.addWidget(card)
        if not orig_kept:
            lbl_empty = QLabel("（按原逻辑最终留存 0 套方案）", orig_inner)
            lbl_empty.setStyleSheet("color: #64748b; padding: 24px; font-size: 13px;")
            orig_lay.addWidget(lbl_empty)
        orig_lay.addStretch(1)

        self.tabs.addTab(tab1, f"📦 全部原始提取聚合（{len(ok_rows)} 套有效 / {len(all_rows)} 条扫描）")
        self.tabs.addTab(tab2, f"🎯 按原逻辑最终显示方案（{len(orig_kept)} 套）")
        root.addWidget(self.tabs, 1)

        self._set_filter("all_ok")

    def _set_filter(self, key: str) -> None:
        self._filter_mode = key
        for k, b in self._filter_btns.items():
            b.setChecked(k == key)
            if k == key:
                b.setStyleSheet(
                    "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
                    "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700; }"
                )
            else:
                b.setStyleSheet(
                    "QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1; "
                    "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
                )
        self._render_all_tab()

    def _render_all_tab(self) -> None:
        while self.all_lay.count():
            it = self.all_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        rows = list((self.data.get("extracted") or {}).values())
        rows.sort(key=lambda r: (0 if r.get("ok") else 1, -(1 if r.get("original_logic_kept") else 0), -int(r.get("views") or 0)))

        if self._filter_mode == "all_ok":
            rows = [r for r in rows if r.get("ok") and (r.get("core_item_ids") or r.get("situational_options"))]
        elif self._filter_mode == "dropped_ok":
            rows = [r for r in rows if r.get("ok") and not r.get("original_logic_kept")]
        elif self._filter_mode == "kept":
            rows = [r for r in rows if r.get("original_logic_kept")]
        elif self._filter_mode == "bili":
            rows = [r for r in rows if r.get("ok") and r.get("platform") != "抖音"]
        elif self._filter_mode == "douyin":
            rows = [r for r in rows if r.get("ok") and r.get("platform") == "抖音"]
        elif self._filter_mode == "rejected":
            rows = [r for r in rows if not r.get("ok")]

        for r in rows:
            card = self._build_raw_card(self.all_inner, r)
            self.all_lay.addWidget(card)
            card.show()
        if not rows:
            lbl = QLabel("当前筛选条件下暂无记录。", self.all_inner)
            lbl.setStyleSheet("color: #64748b; padding: 24px; font-size: 13px;")
            self.all_lay.addWidget(lbl)
        self.all_lay.addStretch(1)

    def _render_items_inline(self, parent: QWidget, cl: QVBoxLayout, core_ids: list[str], sit_opts: list[dict]) -> None:
        _ord = ("①", "②", "③", "④", "⑤", "⑥")
        cells: list[tuple[str, str, str, str, int]] = []
        for idx, iid in enumerate(core_ids[:6]):
            nm = str((self.store.items.get(str(iid)) or {}).get("name") or iid)
            cells.append(("core", str(iid), nm, "", idx))
        for idx, opt in enumerate(sit_opts[:6]):
            iid = str(opt.get("itemId") or "")
            nm = str((self.store.items.get(iid) or {}).get("name") or opt.get("name") or iid)
            cond = str(opt.get("condition") or "看阵容选")
            cells.append(("sit", iid, nm, cond, idx))

        per_row = 6
        for start in range(0, len(cells), per_row):
            chunk = cells[start : start + per_row]
            row = QHBoxLayout()
            row.setSpacing(6)
            prev_k = ""
            for kind, iid, nm, cond, idx_k in chunk:
                if prev_k == "core" and kind == "sit":
                    sep = QLabel("可\n选\n>", parent)
                    sep.setFixedWidth(18)
                    sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    sep.setStyleSheet(
                        "border-left: 1.5px dashed rgba(99,102,241,150); color: #4f46e5; "
                        "font-size: 9px; font-weight: 800; background: transparent;"
                    )
                    row.addWidget(sep)
                cell = QFrame(parent)
                cell.setMinimumWidth(72)
                cell.setMaximumWidth(124)
                cell.setMinimumHeight(92)
                c_lay = QVBoxLayout(cell)
                c_lay.setContentsMargins(4, 6, 4, 5)
                c_lay.setSpacing(3)
                c_lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

                ico = QLabel(nm[:2], cell)
                ico.setFixedSize(34, 34)
                ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pm = self._get_item_pm(iid)
                if pm is not None:
                    ico.setPixmap(pm)
                ico.setStyleSheet("border: none; background: transparent; font-weight: 700; font-size: 11px;")

                lbl_n = QLabel(nm, cell)
                lbl_n.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                lbl_n.setWordWrap(True)
                lbl_n.setMinimumHeight(26)
                lbl_n.setStyleSheet("border: none; background: transparent; font-size: 10px; font-weight: 600; color: #1e293b;")

                if kind == "core":
                    cell.setStyleSheet(
                        "QFrame { border: 1.5px solid rgba(217,119,6,145); border-radius: 7px; background: rgba(254,243,199,68); }"
                        if idx_k == 0
                        else "QFrame { border: 1px solid #cbd5e1; border-radius: 7px; background: #f8fafc; }"
                    )
                    ord_s = _ord[idx_k] if idx_k < 6 else f"#{idx_k + 1}"
                    lbl_t = QLabel(f"{ord_s} 首件" if idx_k == 0 else f"{ord_s} 必出", cell)
                    lbl_t.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    lbl_t.setStyleSheet(f"border: none; background: transparent; color: {'#b45309' if idx_k == 0 else '#475569'}; font-size: 9px; font-weight: 700;")
                else:
                    st_lbl, st_col = format_situational_short_tag(cond, nm, compact=False)
                    cell.setStyleSheet("QFrame { border: 1.5px dashed rgba(99,102,241,150); border-radius: 7px; background: rgba(99,102,241,12); }")
                    lbl_t = QLabel(st_lbl, cell)
                    lbl_t.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    lbl_t.setStyleSheet(
                        f"border: none; background: rgba(255,255,255,190); color: {st_col}; "
                        "border-radius: 4px; padding: 0px 3px; font-size: 9px; font-weight: 700;"
                    )
                    cell.setToolTip(f"【可选补装】{nm}\n适用局势：{cond}")

                c_lay.addWidget(ico, 0, Qt.AlignmentFlag.AlignCenter)
                c_lay.addWidget(lbl_n)
                c_lay.addWidget(lbl_t)
                row.addWidget(cell, 1)
                prev_k = kind
            if len(chunk) < per_row:
                row.addStretch(1)
            cl.addLayout(row)

    def _build_raw_card(self, parent: QWidget, r: dict) -> QFrame:
        card = QFrame(parent)
        kept = bool(r.get("original_logic_kept"))
        ok = bool(r.get("ok"))
        bd_col = "#059669" if kept else ("#d97706" if ok else "#dc2626")
        card.setStyleSheet(f"QFrame {{ background: #ffffff; border: 1.5px solid {bd_col}; border-radius: 10px; }}")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)

        h1 = QHBoxLayout()
        title = str(r.get("style_name") or r.get("title") or r.get("video_id") or "")
        lbl_t = QLabel(title, card)
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet("font-size: 13px; font-weight: 800; color: #0f172a; border: none;")
        h1.addWidget(lbl_t, 1)

        st_txt = "✅ 原逻辑保留" if kept else (f"⚠️ 被原逻辑过滤：{r.get('original_logic_drop_reason', '')}" if ok else f"🚫 提取拦截：{r.get('error', '')}")
        lbl_st = QLabel(st_txt, card)
        lbl_st.setStyleSheet(
            f"color: {bd_col}; background: rgba(148,163,184,22); border-radius: 6px; padding: 2px 8px; font-size: 10.5px; font-weight: 700; border: none;"
        )
        h1.addWidget(lbl_st)

        surl = str(r.get("source_url") or "")
        if surl:
            btn_u = QPushButton("📎 原视频", card)
            btn_u.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_u.setStyleSheet("QPushButton { color: #2563eb; border: 1px solid #93c5fd; border-radius: 5px; padding: 2px 8px; font-size: 10.5px; font-weight: 700; }")
            btn_u.clicked.connect(lambda _=False, u=surl: QDesktopServices.openUrl(QUrl(u)))
            h1.addWidget(btn_u)
        cl.addLayout(h1)

        plat = str(r.get("platform") or "B站")
        views = int(r.get("views") or 0)
        v_s = f"{views/10000:.1f}万播" if views >= 10000 else f"{views}播"
        augs = " / ".join(r.get("core_augments") or []) or "(无明确海克斯)"
        sk = str(r.get("skill_order") or "")
        meta_s = f"{'🎵' if plat == '抖音' else '📺'} {plat} · {r.get('author','')} ({v_s} · {r.get('pubdate_str','')})  |  海克斯：{augs}" + (f"  |  ⚡加点：{sk}" if sk else "")
        lbl_m = QLabel(meta_s, card)
        lbl_m.setWordWrap(True)
        lbl_m.setStyleSheet("font-size: 11px; color: #475569; border: none;")
        cl.addWidget(lbl_m)

        stage = str(r.get("core_stage_note") or "").strip()
        if stage:
            lbl_sg = QLabel(f"🧭 出门与合成节奏：{stage}", card)
            lbl_sg.setWordWrap(True)
            lbl_sg.setStyleSheet("color: #0369a1; background: rgba(14,165,233,16); border: 1px solid rgba(14,165,233,80); border-radius: 6px; padding: 3px 8px; font-size: 10.5px; font-weight: 700;")
            cl.addWidget(lbl_sg)

        if r.get("core_item_ids") or r.get("situational_options"):
            self._render_items_inline(card, cl, list(r.get("core_item_ids") or []), list(r.get("situational_options") or []))

        tip = str(r.get("skill_tip") or "").strip()
        if tip:
            lbl_tip = QLabel(f"🎯 要点：{tip}", card)
            lbl_tip.setWordWrap(True)
            lbl_tip.setStyleSheet("font-size: 10.5px; color: #64748b; border: none;")
            cl.addWidget(lbl_tip)
        return card

    def _build_entry_card(self, parent: QWidget, e: dict) -> QFrame:
        fake_r = {
            "ok": True,
            "original_logic_kept": True,
            "style_name": e.get("name"),
            "platform": "抖音" if "抖音" in str(e.get("platform") or "") else "B站",
            "author": e.get("creator") or "",
            "views": 0,
            "pubdate_str": e.get("hotTag") or "",
            "core_augments": e.get("coreAugments") or [],
            "core_item_ids": e.get("coreItemIds") or [],
            "situational_options": e.get("situationalOptions") or [],
            "core_stage_note": e.get("coreStageNote") or "",
            "skill_order": e.get("skillOrder") or "",
            "skill_tip": e.get("skillTip") or "",
            "source_url": e.get("sourceUrl") or "",
        }
        return self._build_raw_card(parent, fake_r)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=str, default=str(DEFAULT_JSON))
    args = ap.parse_args()
    app = QApplication.instance() or QApplication([])
    win = YasuoComparisonWindow(Path(args.json))
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
