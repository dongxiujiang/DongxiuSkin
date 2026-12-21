"""DongxiuSkinMayhemIconMatcher - 视频关键帧 LOL 装备方形图标高置信视觉匹配器 (OpenCV + NumPy)。

核心设计原则（绝对零盲猜、零误报）：
  1. 针对抖音/B站专职出装教学视频常在画面中直接贴出一排装备图标（无文字标注或未逐一口播）的场景，
     复用本地腾讯 CDN 标准装备图标缓存（data/mayhem/icons/*.png）进行多特征联合匹配；
  2. 仅收录海克斯大乱斗真实可购买成装 / 二级鞋 / 守护者装备（彻底剔除 22xxxx/44xxxx 斗魂竞技场专属棱彩装与同图标克隆 ID，
     确保 top1-top2 区分度裕量真实有效）；
  3. 两阶段金字塔检索：
     - 粗检：多尺度金字塔向量化 8x8 无边框核心 ZNCC 全图全尺度滑窗（无视任意边框颜色/圆角/复杂团战背景，~40ms/帧）；
     - 精检：对粗检峰值做亚像素微调后，同时强制校验 32x32 RGB-ZNCC (>=0.78)、32x32 Sobel 梯度结构 ZNCC (>=0.66)、
       3D HSV 色彩直方图相关性 (>=0.78) 以及 Top1-Top2 显著性裕量 (>=0.075)；
  4. 空间一致性约束：优先采纳同尺寸成排 / 2x3 网格排列的出装展示区（2~7 件），自动整帧丢弃 >=10 件图标的 Tab 计分板帧。
"""
from __future__ import annotations

import ssl
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .mayhem_data import DongxiuSkinMayhemDataStore


@dataclass(frozen=True)
class MatchedIconBox:
    item_id: str
    name: str
    x: int
    y: int
    size: int
    score: float


class MayhemItemIconMatcher:
    """线程安全的 LOL 海克斯大乱斗装备图标视觉识别器（懒加载内存模板库）。"""

    _COARSE_OUTER = 11  # 金字塔缩放后完整方形图标尺寸 11x11，内部 [1:9, 1:9] 恰好为 8x8 核心 (~10%..82% 去边框)
    _COARSE_INNER = 8
    _PATCH_SIZE = 32
    _HUD_SLOT_SIZE = 20
    _CROP_LO = 0.12
    _CROP_HI = 0.88

    def __init__(self, store: DongxiuSkinMayhemDataStore) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._ready = False
        self._item_ids: list[str] = []
        self._item_names: list[str] = []
        self._coarse_mat: np.ndarray | None = None  # (M, 192)  float32 L2-normalized zero-mean
        self._rgb_mat: np.ndarray | None = None     # (M, 3072) float32 L2-normalized zero-mean
        self._grad_mat: np.ndarray | None = None    # (M, 1024) float32 L2-normalized zero-mean
        self._hsv_mat: np.ndarray | None = None     # (M, 288)  float32 L2-normalized zero-mean
        self._hud_mat: np.ndarray | None = None     # (M, 1842) float32 L2-normalized stack-digit-masked RGB+LAB

    def _select_unique_mayhem_items(self) -> list[tuple[str, str, str]]:
        """筛选海克斯大乱斗真实可出成装/鞋子/守护者装，按中文名去重（彻底排除 22xxxx/44xxxx 斗魂专属装）。"""
        used_ids: set[str] = set()
        for c in self.store.champions.values():
            for b in (c.get("core_builds") or []):
                for x in (b.get("items") or []):
                    used_ids.add(str(x))
        for m in self.store.augment_items.values():
            for lst in m.values():
                for e in lst:
                    if e.get("item"):
                        used_ids.add(str(e["item"]))

        ranked: list[tuple[int, int, int, str, str, str]] = []
        for iid_raw, info in self.store.items.items():
            iid = str(iid_raw).strip()
            name = str(info.get("name") or "").strip()
            if len(name) < 2 or iid == "1001" or name == "鞋子":
                continue
            # 仅允许标准 4 位国服装备 ID 或海斗统计库实际出现过的装备 ID（如 123430 毁坏仪式 / 126697 狂妄）
            is_std_4 = iid.isdigit() and len(iid) == 4
            if not is_std_4 and iid not in used_ids:
                continue
            cat = str(info.get("category") or "")
            total = int(info.get("total") or 0)
            is_boot = bool(info.get("is_boot")) or ("boots" in (info.get("tags") or []))
            if total >= 3900 and iid not in used_ids:
                continue
            is_valid = (
                iid in used_ids
                or (cat == "complete_equipment" and total >= 1800)
                or (is_boot and total >= 900)
                or total == 950
            )
            if not is_valid:
                continue
            in_used_rank = 0 if iid in used_ids else 1
            std_rank = 0 if is_std_4 else 1
            icon_url = str(info.get("icon") or f"https://game.gtimg.cn/images/lol/act/img/item/{iid}.png")
            ranked.append((in_used_rank, std_rank, -total, name, iid, icon_url))

        ranked.sort()
        by_name: dict[str, tuple[str, str]] = {}
        for _, _, _, name, iid, icon_url in ranked:
            by_name.setdefault(name, (iid, icon_url))
        return [(iid, name, url) for name, (iid, url) in by_name.items()]

    def _ensure_icons_downloaded(self, candidates: list[tuple[str, str, str]]) -> dict[str, Path]:
        icons_dir = self.store.icons_dir
        icons_dir.mkdir(parents=True, exist_ok=True)
        missing: list[tuple[str, str, Path]] = []
        available: dict[str, Path] = {}
        for iid, _name, url in candidates:
            p = icons_dir / f"{iid}.png"
            if p.exists() and p.stat().st_size > 200:
                available[iid] = p
            else:
                missing.append((iid, url, p))

        if missing:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
            )

            def _fetch_one(task: tuple[str, str, Path]) -> tuple[str, Path | None]:
                iid_t, url_t, dst_t = task
                try:
                    req = urllib.request.Request(url_t, headers={"User-Agent": "Mozilla/5.0"})
                    with opener.open(req, timeout=5.0) as resp:
                        raw = resp.read()
                    if len(raw) > 200:
                        tmp = dst_t.parent / f".{iid_t}.icon.tmp"
                        tmp.write_bytes(raw)
                        tmp.replace(dst_t)
                        return iid_t, dst_t
                except Exception:
                    pass
                return iid_t, None

            with ThreadPoolExecutor(max_workers=10, thread_name_prefix="ItemIconSync") as pool:
                for iid_r, path_r in pool.map(_fetch_one, missing):
                    if path_r is not None:
                        available[iid_r] = path_r
        return available

    @classmethod
    def _extract_coarse_vec(cls, rgb_patch: np.ndarray) -> np.ndarray | None:
        h, w = rgb_patch.shape[:2]
        if h < 16 or w < 16:
            return None
        y0 = int(round(h * cls._CROP_LO))
        y1 = max(y0 + 8, int(round(h * cls._CROP_HI)))
        x0 = int(round(w * cls._CROP_LO))
        x1 = max(x0 + 8, int(round(w * cls._CROP_HI)))
        core = rgb_patch[y0:y1, x0:x1]
        small = cv2.resize(core, (cls._COARSE_INNER, cls._COARSE_INNER), interpolation=cv2.INTER_AREA).astype(np.float32)
        vec = small.reshape(-1)
        vec = vec - vec.mean()
        n = float(np.linalg.norm(vec))
        if n < 1e-5:
            return None
        return vec / n

    @classmethod
    def _extract_patch_features(cls, rgb_patch: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        """提取单个方形区域内部无边框核心的 (rgb_vec, grad_vec, hsv_vec)，全部零均值 L2 归一化。"""
        h, w = rgb_patch.shape[:2]
        if h < 18 or w < 18:
            return None
        y0 = int(round(h * cls._CROP_LO))
        y1 = max(y0 + 8, int(round(h * cls._CROP_HI)))
        x0 = int(round(w * cls._CROP_LO))
        x1 = max(x0 + 8, int(round(w * cls._CROP_HI)))
        core = rgb_patch[y0:y1, x0:x1]
        if core.size == 0:
            return None

        resized = cv2.resize(core, (cls._PATCH_SIZE, cls._PATCH_SIZE), interpolation=cv2.INTER_AREA)
        rgb_f = resized.astype(np.float32)
        if float(rgb_f.std()) < 14.0:
            return None

        rgb_vec = rgb_f.reshape(-1)
        rgb_vec = rgb_vec - rgb_vec.mean()
        rgb_norm = float(np.linalg.norm(rgb_vec))
        if rgb_norm < 1e-5:
            return None
        rgb_vec = rgb_vec / rgb_norm

        gray = cv2.cvtColor(resized, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy).reshape(-1)
        mag = mag - mag.mean()
        mag_norm = float(np.linalg.norm(mag))
        if mag_norm < 1e-5:
            return None
        grad_vec = mag / mag_norm

        hsv = cv2.cvtColor(resized, cv2.COLOR_RGB2HSV)
        hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 6, 6], [0, 180, 0, 256, 0, 256]).astype(np.float32).reshape(-1)
        hist = hist - hist.mean()
        hist_norm = float(np.linalg.norm(hist))
        if hist_norm < 1e-5:
            return None
        hsv_vec = hist / hist_norm

        return rgb_vec, grad_vec, hsv_vec

    @classmethod
    def _extract_hud_slot_vec(cls, rgb_patch: np.ndarray) -> np.ndarray | None:
        """提取底部 HUD 装备栏单格特征（自动掩码右下角层数/充能白字如 328 / 8，适配低分辨率视频压缩）。"""
        h, w = rgb_patch.shape[:2]
        if h < 16 or w < 16:
            return None
        y0 = int(round(h * cls._CROP_LO))
        y1 = max(y0 + 8, int(round(h * cls._CROP_HI)))
        x0 = int(round(w * cls._CROP_LO))
        x1 = max(x0 + 8, int(round(w * cls._CROP_HI)))
        core = rgb_patch[y0:y1, x0:x1]
        if core.size == 0:
            return None
        sz = cls._HUD_SLOT_SIZE
        low = cv2.resize(core, (sz, sz), interpolation=cv2.INTER_AREA)
        low_f = low.astype(np.float32)
        if float(low_f.std()) < 11.5:
            return None
        lab_f = cv2.cvtColor(low, cv2.COLOR_RGB2LAB).astype(np.float32)
        mask = np.ones((sz, sz), dtype=bool)
        mask[int(sz * 0.55):, int(sz * 0.45):] = False
        feat = np.concatenate([low_f[mask].reshape(-1), lab_f[mask].reshape(-1)])
        feat = feat - feat.mean()
        norm = float(np.linalg.norm(feat))
        if norm < 1e-5:
            return None
        return feat / norm

    def ensure_ready(self) -> bool:
        if self._ready:
            return self._rgb_mat is not None and len(self._item_ids) > 0
        with self._lock:
            if self._ready:
                return self._rgb_mat is not None and len(self._item_ids) > 0
            cands = self._select_unique_mayhem_items()
            icon_paths = self._ensure_icons_downloaded(cands)

            ids: list[str] = []
            names: list[str] = []
            coarse_list: list[np.ndarray] = []
            rgb_list: list[np.ndarray] = []
            grad_list: list[np.ndarray] = []
            hsv_list: list[np.ndarray] = []
            hud_list: list[np.ndarray] = []

            for iid, name, _url in cands:
                p = icon_paths.get(iid)
                if p is None:
                    continue
                try:
                    raw_arr = np.fromfile(str(p), dtype=np.uint8)
                    bgr = cv2.imdecode(raw_arr, cv2.IMREAD_COLOR)
                    if bgr is None:
                        continue
                    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                    cvec = self._extract_coarse_vec(rgb)
                    feats = self._extract_patch_features(rgb)
                    hvec = self._extract_hud_slot_vec(rgb)
                    if cvec is None or feats is None or hvec is None:
                        continue
                    ids.append(iid)
                    names.append(name)
                    coarse_list.append(cvec)
                    rgb_list.append(feats[0])
                    grad_list.append(feats[1])
                    hsv_list.append(feats[2])
                    hud_list.append(hvec)
                except Exception:
                    continue

            if rgb_list:
                self._item_ids = ids
                self._item_names = names
                self._coarse_mat = np.vstack(coarse_list).astype(np.float32)
                self._rgb_mat = np.vstack(rgb_list).astype(np.float32)
                self._grad_mat = np.vstack(grad_list).astype(np.float32)
                self._hsv_mat = np.vstack(hsv_list).astype(np.float32)
                self._hud_mat = np.vstack(hud_list).astype(np.float32)
            self._ready = True
            return self._rgb_mat is not None and len(self._item_ids) > 0

    def _propose_pyramid_peaks(self, rgb_frame: np.ndarray, max_peaks: int = 140) -> list[tuple[int, int, int, float]]:
        """在多尺度图像金字塔上执行全向量化 8x8 核心 ZNCC 检索，返回全图任意位置/尺寸的粗检峰值。"""
        if self._coarse_mat is None:
            return []
        fh, fw = rgb_frame.shape[:2]
        if fh < 120 or fw < 120:
            return []

        min_s = max(28, int(round(min(fh, fw) * 0.036)))
        max_s = min(176, int(round(min(fh, fw) * 0.28)))

        # 以 1.13 倍等比步进覆盖 [min_s .. max_s] 所有可能图标尺寸（相邻尺度误差 <= 6.5%）
        scales: list[int] = []
        cur = float(min_s)
        while cur <= max_s + 1.0:
            scales.append(int(round(cur)))
            cur *= 1.13

        # 8x8 核心对应外框尺寸约为 8 / 0.76 = 10.526 px
        core_ratio = self._COARSE_HI_SPAN = self._CROP_HI - self._CROP_LO
        peaks: list[tuple[float, int, int, int]] = []
        k = self._COARSE_INNER  # 8

        for s in scales:
            # 缩放整帧使得尺寸为 s 的原图图标，其内部 76% 核心恰好缩放到 8x8 像素
            scale_factor = float(k) / (float(s) * core_ratio)
            sh = int(round(fh * scale_factor))
            sw = int(round(fw * scale_factor))
            if sh < k + 2 or sw < k + 2:
                continue
            small = cv2.resize(rgb_frame, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32)
            # sliding_window_view: shape (sh - k + 1, sw - k + 1, 1, k, k, 3)
            wins = sliding_window_view(small, (k, k, 3))[:, :, 0, :, :, :]
            gh, gw = wins.shape[:2]
            flat = wins.reshape(-1, k * k * 3)

            means = flat.mean(axis=1, keepdims=True)
            centered = flat - means
            norms = np.linalg.norm(centered, axis=1)
            # 标准差阈值：std >= 14 <=> norm >= 14 * sqrt(192) = 194
            active_idx = np.flatnonzero(norms >= 185.0)
            if active_idx.size == 0:
                continue

            normed = centered[active_idx] / norms[active_idx, None]
            scores = normed @ self._coarse_mat.T
            max_scores = scores.max(axis=1)
            hit_mask = max_scores >= 0.74
            if not np.any(hit_mask):
                continue

            hit_positions = active_idx[hit_mask]
            hit_vals = max_scores[hit_mask]
            # 每个尺度仅保留前 35 个局部高分点进入 32x32 精检
            if hit_vals.size > 35:
                top_k = np.argpartition(hit_vals, -35)[-35:]
                hit_positions = hit_positions[top_k]
                hit_vals = hit_vals[top_k]

            pad_px = int(round(s * self._CROP_LO))
            for pos_flat, sc_val in zip(hit_positions.tolist(), hit_vals.tolist()):
                gy_i, gx_i = divmod(int(pos_flat), gw)
                core_x = int(round(gx_i / scale_factor))
                core_y = int(round(gy_i / scale_factor))
                ox = max(0, min(fw - s, core_x - pad_px))
                oy = max(0, min(fh - s, core_y - pad_px))
                peaks.append((float(sc_val), ox, oy, s))

        if not peaks:
            return []
        peaks.sort(key=lambda t: -t[0])
        dedup_peaks: list[tuple[int, int, int, float]] = []
        seen_q: set[tuple[int, int, int]] = set()
        for sc_val, ox, oy, s in peaks:
            qk = (ox // max(4, s // 6), oy // max(4, s // 6), s // 6)
            if qk not in seen_q:
                seen_q.add(qk)
                dedup_peaks.append((ox, oy, s, sc_val))
                if len(dedup_peaks) >= max_peaks:
                    break
        return dedup_peaks

    def _score_boxes(
        self,
        rgb_frame: np.ndarray,
        boxes: list[tuple[int, int, int]],
        strict_rgb: float = 0.78,
        strict_grad: float = 0.66,
        strict_hsv: float = 0.78,
        strict_margin: float = 0.075,
    ) -> list[MatchedIconBox]:
        if not boxes or self._rgb_mat is None or self._grad_mat is None or self._hsv_mat is None:
            return []

        fh, fw = rgb_frame.shape[:2]
        valid_boxes: list[tuple[int, int, int]] = []
        rgb_vecs: list[np.ndarray] = []
        grad_vecs: list[np.ndarray] = []
        hsv_vecs: list[np.ndarray] = []

        for bx, by, bs in boxes:
            if bx < 0 or by < 0 or bx + bs > fw or by + bs > fh or bs < 20:
                continue
            patch = rgb_frame[by : by + bs, bx : bx + bs]
            feats = self._extract_patch_features(patch)
            if feats is None:
                continue
            valid_boxes.append((bx, by, bs))
            rgb_vecs.append(feats[0])
            grad_vecs.append(feats[1])
            hsv_vecs.append(feats[2])

        if not valid_boxes:
            return []

        P_rgb = np.vstack(rgb_vecs).astype(np.float32)
        P_grad = np.vstack(grad_vecs).astype(np.float32)
        P_hsv = np.vstack(hsv_vecs).astype(np.float32)

        S_rgb = P_rgb @ self._rgb_mat.T
        S_grad = P_grad @ self._grad_mat.T
        S_hsv = P_hsv @ self._hsv_mat.T
        S_comb = 0.50 * S_rgb + 0.25 * S_grad + 0.25 * S_hsv

        hits: list[MatchedIconBox] = []
        if S_comb.shape[1] < 2:
            return []

        for idx, (bx, by, bs) in enumerate(valid_boxes):
            row = S_comb[idx]
            top2_idx = np.argpartition(row, -2)[-2:]
            if row[top2_idx[0]] >= row[top2_idx[1]]:
                best_j, second_j = int(top2_idx[0]), int(top2_idx[1])
            else:
                best_j, second_j = int(top2_idx[1]), int(top2_idx[0])

            best_score = float(row[best_j])
            margin = best_score - float(row[second_j])
            if margin < strict_margin:
                continue
            if float(S_rgb[idx, best_j]) < strict_rgb:
                continue
            if float(S_grad[idx, best_j]) < strict_grad:
                continue
            if float(S_hsv[idx, best_j]) < strict_hsv:
                continue

            hits.append(
                MatchedIconBox(
                    item_id=self._item_ids[best_j],
                    name=self._item_names[best_j],
                    x=bx,
                    y=by,
                    size=bs,
                    score=best_score,
                )
            )
        return hits

    @staticmethod
    def _nms_boxes(hits: list[MatchedIconBox], iou_thresh: float = 0.30) -> list[MatchedIconBox]:
        if not hits:
            return []
        ordered = sorted(hits, key=lambda h: -h.score)
        kept: list[MatchedIconBox] = []
        for h in ordered:
            overlap = False
            for k in kept:
                ix0 = max(h.x, k.x)
                iy0 = max(h.y, k.y)
                ix1 = min(h.x + h.size, k.x + k.size)
                iy1 = min(h.y + h.size, k.y + k.size)
                iw = max(0, ix1 - ix0)
                ih = max(0, iy1 - iy0)
                inter = float(iw * ih)
                if inter > 0:
                    union = float(h.size * h.size + k.size * k.size) - inter
                    if union > 0 and (inter / union) > iou_thresh:
                        overlap = True
                        break
            if not overlap:
                kept.append(h)
        return kept

    def match_frame(self, rgb_frame: np.ndarray) -> list[MatchedIconBox]:
        """在单帧 RGB 画面中识别同组排列的 LOL 装备图标（按从上到下、从左到右排序）。"""
        if rgb_frame is None or rgb_frame.ndim != 3 or not self.ensure_ready():
            return []

        coarse_peaks = self._propose_pyramid_peaks(rgb_frame)
        if not coarse_peaks:
            return []

        # 围绕每个粗检峰值做局部亚像素/微尺度 (3x3x3) 精细对齐后执行 32x32 三重特征强校验
        fine_boxes: list[tuple[int, int, int]] = []
        seen_f: set[tuple[int, int, int]] = set()
        for ox, oy, s, _sc in coarse_peaks[:70]:
            delta = max(2, s // 16)
            dsize = max(2, s // 14)
            for ds in (-dsize, 0, dsize):
                ns = s + ds
                for dy in (-2 * delta, -delta, 0, delta, 2 * delta):
                    for dx in (-2 * delta, -delta, 0, delta, 2 * delta):
                        fk = (ox + dx, oy + dy, ns)
                        if fk not in seen_f:
                            seen_f.add(fk)
                            fine_boxes.append(fk)

        merged = self._nms_boxes(self._score_boxes(rgb_frame, fine_boxes))
        if not merged:
            return []

        # 若单帧同时识别出 >= 10 个不同位置装备图标，极大概率是 10 人 Tab 计分板，直接整帧丢弃防串装！
        if len(merged) >= 10:
            return []

        # 空间一致性聚类：寻找同尺寸 (相差 <= 26%) 且处于同一水平带或 2x3 网格的出装簇
        best_cluster: list[MatchedIconBox] = []
        best_cluster_score = 0.0
        for anchor in merged:
            cluster: list[MatchedIconBox] = []
            for cand in merged:
                size_diff = abs(cand.size - anchor.size) / float(max(cand.size, anchor.size))
                if size_diff > 0.26:
                    continue
                dy = abs((cand.y + cand.size * 0.5) - (anchor.y + anchor.size * 0.5))
                dx = abs((cand.x + cand.size * 0.5) - (anchor.x + anchor.size * 0.5))
                if dy <= anchor.size * 1.65 and dx <= anchor.size * 8.2:
                    cluster.append(cand)
            if 2 <= len(cluster) <= 7:
                c_score = sum(x.score for x in cluster)
                if c_score > best_cluster_score:
                    best_cluster_score = c_score
                    best_cluster = cluster

        if best_cluster:
            chosen = best_cluster
        else:
            ultra = [h for h in merged if h.score >= 0.88]
            if len(ultra) > 7:
                return []
            chosen = ultra

        # 按真实行高容差 (<= 0.45 * size) 聚合同行后从左到右排序，彻底消除整数桶边界抖动
        by_y = sorted(chosen, key=lambda b: b.y)
        rows: list[list[MatchedIconBox]] = []
        for b in by_y:
            placed = False
            for r in rows:
                mean_y = sum(x.y for x in r) / float(len(r))
                if abs(b.y - mean_y) <= max(14.0, b.size * 0.45):
                    r.append(b)
                    placed = True
                    break
            if not placed:
                rows.append([b])
        ordered_boxes: list[MatchedIconBox] = []
        for r in rows:
            r.sort(key=lambda b: b.x)
            ordered_boxes.extend(r)

        deduped: list[MatchedIconBox] = []
        seen_ids: set[str] = set()
        for b in ordered_boxes:
            if b.item_id not in seen_ids:
                seen_ids.add(b.item_id)
                deduped.append(b)
            if len(deduped) >= 6:
                break
        return deduped

    def match_hud_inventory(
        self,
        rgb_frame: np.ndarray,
        act_y0: int | None = None,
        act_y1: int | None = None,
    ) -> list[MatchedIconBox]:
        """定位并识别对局画面底部主播自身 HUD 3x2 装备栏实穿成装（天然排除敌方装备与前期已卖过渡装）。"""
        if rgb_frame is None or rgb_frame.ndim != 3 or not self.ensure_ready() or self._hud_mat is None:
            return []
        fh, fw = rgb_frame.shape[:2]
        if fh < 200 or fw < 200:
            return []

        if act_y0 is None or act_y1 is None or act_y1 - act_y0 < 120:
            row_b = rgb_frame.mean(axis=(1, 2))
            non_black = np.flatnonzero(row_b > 12.0)
            y0_eff = int(non_black[0]) if non_black.size else 0
            y1_eff = int(non_black[-1]) + 1 if non_black.size else fh
        else:
            y0_eff, y1_eff = max(0, act_y0), min(fh, act_y1)
        act_h = y1_eff - y0_eff
        if act_h < 140:
            return []

        hy0 = max(y0_eff, y0_eff + int(act_h * 0.80))
        hx0 = int(fw * 0.35)
        hx1 = int(fw * 0.96)
        hud_crop = rgb_frame[hy0:y1_eff, hx0:hx1]
        if hud_crop.size == 0 or hud_crop.shape[0] < 24 or hud_crop.shape[1] < 80:
            return []

        scale = max(1, min(4, int(round(3000.0 / float(max(act_h, 360))))))
        if scale > 1:
            hud_up = cv2.resize(
                hud_crop,
                (hud_crop.shape[1] * scale, hud_crop.shape[0] * scale),
                interpolation=cv2.INTER_CUBIC,
            )
        else:
            hud_up = hud_crop

        uh, uw = hud_up.shape[:2]
        peaks = self._propose_pyramid_peaks(hud_up, max_peaks=50)
        anchors = [(ox, oy, s, sc) for ox, oy, s, sc in peaks if 32 <= s <= 105 and sc >= 0.82]
        if not anchors:
            return []

        best_grid_hits: list[MatchedIconBox] = []
        best_grid_total = 0.0

        for ax, ay, s, _sc in anchors[:14]:
            px = max(s + 2, int(round(s * 1.135)))
            py = max(s + 2, int(round(s * 1.105)))
            for r_anc in (0, 1):
                for c_anc in (0, 1, 2):
                    gx0 = ax - c_anc * px
                    gy0 = ay - r_anc * py
                    if gx0 < -4 or gy0 < -4 or gx0 + 2 * px + s > uw + 4 or gy0 + py + s > uh + 4:
                        continue
                    grid_hits: list[MatchedIconBox] = []
                    seen_g: set[str] = set()
                    for gr in (0, 1):
                        for gc in (0, 1, 2):
                            sx = max(0, min(uw - s, gx0 + gc * px))
                            sy = max(0, min(uh - s, gy0 + gr * py))
                            patch = hud_up[sy : sy + s, sx : sx + s]
                            vec = self._extract_hud_slot_vec(patch)
                            if vec is None:
                                continue
                            scores = self._hud_mat @ vec
                            top2 = np.argpartition(scores, -2)[-2:]
                            j1, j2 = (int(top2[0]), int(top2[1])) if scores[top2[0]] >= scores[top2[1]] else (int(top2[1]), int(top2[0]))
                            sc1 = float(scores[j1])
                            margin = sc1 - float(scores[j2])
                            if sc1 >= 0.75 and margin >= 0.20:
                                iid = self._item_ids[j1]
                                if iid not in seen_g:
                                    seen_g.add(iid)
                                    grid_hits.append(
                                        MatchedIconBox(
                                            item_id=iid,
                                            name=self._item_names[j1],
                                            x=hx0 + sx // scale,
                                            y=hy0 + sy // scale,
                                            size=max(16, s // scale),
                                            score=sc1,
                                        )
                                    )
                    if len(grid_hits) >= 2:
                        tot = sum(h.score for h in grid_hits)
                        if tot > best_grid_total:
                            best_grid_total = tot
                            best_grid_hits = grid_hits

        return best_grid_hits[:6]


_MATCHER_LOCK = threading.Lock()
_SHARED_MATCHER: MayhemItemIconMatcher | None = None
_SHARED_DATA_DIR: str = ""


def get_shared_item_icon_matcher(store: DongxiuSkinMayhemDataStore) -> MayhemItemIconMatcher:
    global _SHARED_MATCHER, _SHARED_DATA_DIR
    key = str(Path(store.data_dir).resolve())
    with _MATCHER_LOCK:
        if _SHARED_MATCHER is None or _SHARED_DATA_DIR != key:
            _SHARED_MATCHER = MayhemItemIconMatcher(store)
            _SHARED_DATA_DIR = key
        return _SHARED_MATCHER
