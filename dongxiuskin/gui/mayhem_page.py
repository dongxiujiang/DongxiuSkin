"""MayhemExplorerPage - 海克斯大乱斗一体化英雄选择与整合推荐界面。

简洁两步交互（零冗余页签与嵌套按钮）：
  1. 英雄选择界面：搜索框 + 「夯 / 猛 / 中 / 偏拉 / 拉」强度筛选 + 高清英雄头像卡片网格；
  2. 点击任意英雄 → 立即进入该英雄的整合推荐详情页（多套社区流派一键切换 + 完整 6 件套出装 + 全部海克斯强化分级推荐 + 点击海克斯模拟联动出装）。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.mayhem_data import DongxiuSkinMayhemDataStore
from ..core.mayhem_engine import (
    DongxiuSkinMayhemEngine,
    DynamicBuildAdvice,
    TIER_RANK,
    format_situational_short_tag,
)
from ..core.mayhem_ocr import DEFAULT_MAYHEM_HOTKEYS, format_hotkey_label, get_ocr_backend_label, has_ocr_runtime
from .widgets import ToggleSwitch

RARITY_LABELS: dict[str, str] = {
    "prismatic": "棱彩",
    "gold": "黄金",
    "silver": "白银",
}

RARITY_HEX: dict[str, str] = {
    "prismatic": "#a855f7",
    "gold": "#d97706",
    "silver": "#64748b",
}

TIER_HEX: dict[str, str] = {
    "S": "#d97706",
    "A": "#0284c7",
    "B": "#059669",
    "C": "#64748b",
    "D": "#94a3b8",
}

# LOL 经典职业定位切换（与客户端选人界面一致）
LOL_ROLES: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("fighter", "战士"),
    ("mage", "法师"),
    ("assassin", "刺客"),
    ("tank", "坦克"),
    ("marksman", "射手"),
    ("support", "辅助"),
)

# 强度档位筛选下拉项
STRENGTH_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "全部强度"),
    ("hang", "夯 (54%+)"),
    ("meng", "猛 (52%+)"),
    ("zhong", "中 (50%+)"),
    ("pianla", "偏拉 (48%+)"),
    ("la", "拉 (<48%)"),
)

# 国服玩家高频外号 / 常用简称补全（叠加官方 keywords 与拼音首字母）
CHAMPION_CN_NICKNAMES: dict[str, str] = {
    "1": "安妮 火女 萝莉",
    "2": "奥拉夫 狂战士 疯狗",
    "3": "加里奥 正义巨像 城墙",
    "4": "卡牌 崔斯特 tf",
    "5": "赵信 菊花信 信爷",
    "6": "厄加特 螃蟹",
    "7": "乐芙兰 妖姬 lb",
    "8": "弗拉基米尔 吸血鬼",
    "9": "费德提克 稻草人 末日",
    "10": "凯尔 天使 审判天使",
    "11": "易 剑圣 js 无极剑圣",
    "12": "阿利斯塔 牛头 老牛",
    "13": "瑞兹 光头 法王 流浪法师",
    "14": "赛恩 塞恩 老司机 亡灵",
    "15": "希维尔 轮子妈 战争女神",
    "16": "索拉卡 奶妈 星妈",
    "17": "提莫 蘑菇 提百万",
    "18": "崔丝塔娜 小炮 麦林炮手",
    "19": "沃里克 狼人 嗜血猎手",
    "20": "努努 雪人 推雪球",
    "21": "厄运小姐 女枪 赏金 mf",
    "22": "艾希 寒冰 寒冰射手",
    "23": "泰达米尔 蛮王 蛮子 五秒真男人",
    "24": "贾克斯 武器 武器大师",
    "25": "莫甘娜 堕落天使",
    "26": "基兰 时光老头 时光",
    "27": "辛吉德 炼金 毒男",
    "28": "伊芙琳 寡妇 痛苦之拥",
    "29": "图奇 老鼠 瘟疫之源",
    "30": "卡尔萨斯 死歌 死亡颂唱者",
    "31": "科加斯 大虫子 虚空恐惧",
    "32": "阿木木 木木 殇之木乃伊",
    "33": "拉莫斯 龙龟 披甲龙龟",
    "34": "艾尼维亚 冰鸟 凤凰",
    "35": "萨科 小丑 恶魔小丑",
    "36": "蒙多 蒙多医生",
    "37": "娑娜 琴女 琴仙",
    "38": "卡萨丁 虚空行者 ksd",
    "39": "艾瑞莉娅 刀妹 刀锋舞者",
    "40": "迦娜 风女 风暴之怒",
    "41": "普朗克 船长 海洋之灾 gp",
    "42": "库奇 飞机 英勇投弹手",
    "43": "卡尔玛 扇子妈 天启者",
    "44": "塔里克 宝石 瓦洛兰之盾",
    "45": "维迦 小法 邪恶小法师",
    "48": "特朗德尔 巨魔 巨魔之王",
    "50": "斯维因 乌鸦 诺克萨斯统领",
    "51": "凯特琳 女警 皮城女警",
    "53": "布里茨 机器人 蒸汽机器人",
    "54": "墨菲特 石头人 熔岩巨兽",
    "55": "卡特琳娜 卡特 不祥之刃",
    "56": "魔腾 梦魇 永恒梦魇 noc",
    "57": "茂凯 大树 扭曲树精",
    "58": "雷克顿 鳄鱼 荒漠屠夫",
    "59": "嘉文四世 皇子 德玛西亚皇子 j4",
    "60": "伊莉丝 蜘蛛 蜘蛛女皇",
    "61": "奥莉安娜 发条 发条魔灵",
    "62": "孙悟空 猴子 齐天大圣",
    "63": "布兰德 火男 复仇焰魂",
    "64": "李青 盲僧 瞎子 僧",
    "67": "薇恩 vn 暗夜猎手",
    "68": "兰博 机械公敌 烤鱼",
    "69": "卡西奥佩娅 蛇女 魔蛇之拥",
    "72": "斯卡纳 蝎子 上古领主",
    "74": "黑默丁格 大头 发明家",
    "75": "内瑟斯 狗头 沙漠死神",
    "76": "奈德丽 豹女 狂野女猎手",
    "77": "乌迪尔 兽灵行者",
    "78": "波比 圣锤之毅",
    "79": "古拉加斯 酒桶 桶子",
    "80": "潘森 不屈之枪 斯巴达",
    "81": "伊泽瑞尔 ez 探险家 小黄毛",
    "82": "莫德凯撒 铁男 铁铠冥魂",
    "83": "约里克 掘墓 牧魂人",
    "84": "阿卡丽 离群之刺 akl",
    "85": "凯南 电耗子 狂暴之心",
    "86": "盖伦 德玛 德玛西亚之力 大宝剑",
    "89": "蕾欧娜 日女 曙光女神",
    "90": "玛尔扎哈 蚂蚱 虚空先知",
    "91": "泰隆 男刀 刀锋之影",
    "92": "锐雯 瑞文 放逐之刃",
    "96": "克格莫 大嘴 深渊巨口",
    "98": "慎 腰子 暮光之眼",
    "99": "拉克丝 光辉 光辉女郎",
    "101": "泽拉斯 远古巫灵 炮台",
    "102": "希瓦娜 龙女 龙血武姬",
    "103": "阿狸 狐狸 九尾妖狐",
    "104": "格雷福斯 男枪 法外狂徒",
    "105": "菲兹 小鱼人 潮汐海灵",
    "106": "沃利贝尔 狗熊 不灭狂雷",
    "107": "雷恩加尔 狮子狗 傲之追猎者",
    "110": "韦鲁斯 惩戒之箭",
    "111": "诺提勒斯 泰坦 深海泰坦",
    "112": "维克托 三只手 机械先驱",
    "113": "瑟庄妮 猪妹 北地之怒",
    "114": "菲奥娜 剑姬 无双剑姬",
    "115": "吉格斯 炸弹人 爆破鬼才",
    "117": "璐璐 露露 仙灵女巫",
    "119": "德莱文 文森特 荣耀行刑官",
    "120": "赫卡里姆 人马 战争之影",
    "121": "卡兹克 螳螂 虚空掠夺者",
    "122": "德莱厄斯 诺手 诺克萨斯之手 小学生之手",
    "126": "杰斯 未来守护者",
    "127": "丽桑卓 冰女 冰霜女巫",
    "131": "黛安娜 皎月 皎月女神",
    "133": "奎因 鸟人 德玛西亚之翼",
    "134": "辛德拉 球女 暗黑元首",
    "136": "奥瑞利安索尔 龙王 铸星龙王",
    "141": "凯隐 影流之镰 蓝凯 红凯",
    "142": "佐伊 暮光星灵",
    "143": "婕拉 荆棘之兴 花女",
    "145": "卡莎 虚空之女",
    "147": "萨勒芬妮 歌姬 星籁歌姬",
    "150": "纳尔 迷失之牙",
    "154": "扎克 翔战士 生化魔人",
    "157": "亚索 压缩 托儿索 风男 疾风剑豪 快乐风男",
    "161": "维克兹 大眼 虚空之眼",
    "163": "塔莉垭 岩雀 岩雀",
    "164": "卡蜜尔 青钢影 剪刀腿",
    "166": "阿克尚 影哨 复活男",
    "200": "卑尔维斯 大卑 虚空女皇",
    "201": "布隆 弗雷尔卓德之心",
    "202": "烬 戏命师 瘸子",
    "203": "千珏 永猎双子",
    "221": "泽丽 祖安花火",
    "222": "金克丝 暴走萝莉 jinx",
    "223": "塔姆 蛤蟆 河流之王",
    "234": "佛耶戈 破败王 破败之王",
    "235": "赛娜 涤魂圣枪",
    "236": "卢锡安 奥巴马 圣枪游侠",
    "238": "劫 影流之主 火影劫",
    "240": "克烈 暴怒骑士",
    "245": "艾克 时间刺客",
    "246": "奇亚娜 元素女皇",
    "254": "蔚 皮城执法官",
    "266": "亚托克斯 剑魔 暗裔剑魔",
    "267": "娜美 唤潮鲛姬 美人鱼",
    "268": "阿兹尔 沙皇 沙漠皇帝",
    "350": "悠米 猫咪 魔法猫咪",
    "360": "莎弥拉 沙漠玫瑰",
    "412": "锤石 魂锁典狱长",
    "420": "俄洛伊 触手妈 海兽祭司",
    "421": "雷克塞 挖掘机 虚空遁地兽",
    "427": "艾翁 翠神 树人",
    "429": "卡莉丝塔 滑板鞋 复仇之矛",
    "432": "巴德 星界游神",
    "497": "洛 幻翎",
    "498": "霞 逆羽",
    "516": "奥恩 山隐之焰 打铁",
    "517": "塞拉斯 偷男 解脱者",
    "518": "妮蔻 万花通灵",
    "523": "厄斐琉斯 月男 残月之肃",
    "526": "芮尔 镕铁少女",
    "555": "派克 血港鬼影",
    "711": "薇古丝 熬夜波比 愁云使者",
    "777": "永恩 封魔剑魂 亚索哥哥",
    "799": "安蓓萨 狼母 铁血狼母",
    "800": "梅尔 镜花水月",
    "875": "瑟提 腕豪 劲夫",
    "876": "莉莉娅 小鹿 含羞蓓蕾",
    "887": "格温 剪刀妹 灵罗娃娃",
    "888": "烈娜塔 炼金男爵",
    "895": "尼菈 欢悦之刃",
    "897": "奎桑提 纳祖芒荣耀 黑哥",
    "901": "斯莫德 小火龙 炽炎雏龙",
    "902": "米利欧 明烛",
    "910": "彗 画师 异画师",
    "950": "娜菲莉 狗子 百裂冥犬",
}


def _strength_tag(wr: float) -> tuple[str, str]:
    if wr >= 0.54:
        return "夯", "#ea580c"
    if wr >= 0.52:
        return "猛", "#d97706"
    if wr >= 0.50:
        return "中", "#059669"
    if wr >= 0.48:
        return "偏拉", "#64748b"
    return "拉", "#94a3b8"


class _HeroCard(QFrame):
    """英雄选择网格中的单个英雄卡片（点击进入整合详情页，带悬停高亮反馈）。"""

    clicked = Signal(str)

    def __init__(self, cid: str, name: str, wr: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cid = cid
        self.setObjectName("HeroGridCard")
        self.setFixedSize(112, 132)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 7)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_avatar = QLabel(name[:2], self)
        self.lbl_avatar.setFixedSize(64, 64)
        self.lbl_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_avatar.setStyleSheet(
            "background: rgba(148,163,184,35); border-radius: 10px; font-weight: 700; font-size: 16px;"
        )

        short = name[:6] + ("…" if len(name) > 6 else "")
        lbl_name = QLabel(short, self)
        lbl_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_name.setStyleSheet("font-size: 12px; font-weight: 700;")

        tag_txt, tag_col = _strength_tag(wr)
        lbl_wr = QLabel(f"{tag_txt} · {wr * 100:.1f}%", self)
        lbl_wr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_wr.setStyleSheet(f"color: {tag_col}; font-size: 10.5px; font-weight: 700;")

        lay.addWidget(self.lbl_avatar, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl_name)
        lay.addWidget(lbl_wr)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.cid)
        super().mousePressEvent(event)


class MayhemExplorerPage(QWidget):
    """一体化海克斯大乱斗页面：英雄头像网格选择 -> 英雄整合推荐详情。"""

    _sig_item_icon = Signal(str, str)   # item_id, path
    _sig_champ_icon = Signal(str, str)  # champ_id, path
    _sig_hero_sync_progress = Signal(str)
    _sig_hero_sync_done = Signal(str, bool, str)  # champ_id, ok, msg
    _sig_auth_checked = Signal(object)  # auth_status dict

    def __init__(
        self,
        store: DongxiuSkinMayhemDataStore,
        initial_enabled: bool,
        on_toggle_overlay: Callable[[bool], None],
        on_check_update: Callable[[], None],
        on_install_ocr: Callable[[], None],
        on_preview_overlay: Callable[[int], None],
        get_current_champion_id: Callable[[], int],
        on_apply_playstyle: Callable[[int, str, list[str]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.engine = DongxiuSkinMayhemEngine(store)
        self._on_toggle_overlay = on_toggle_overlay
        self._on_check_update = on_check_update
        self._on_install_ocr = on_install_ocr
        self._on_preview_overlay = on_preview_overlay
        self._get_current_champion_id = get_current_champion_id
        self._on_apply_playstyle = on_apply_playstyle
        self._applied_style_id: str = ""

        self._selected_champ_id: str = ""
        self._selected_style_id: str = ""
        self._source_filter: str = "trending"  # trending(默认B站/抖音实证) | stats(AramHex统计) | all
        self._hero_syncing: bool = False
        self._sim_picked_ids: list[str] = []
        self._role_filter: str = "all"
        self._strength_filter: str = "all"
        self._rarity_filter: str = "all"

        self._all_champs_sorted: list[tuple[str, str, str, float, list[str], str]] = []
        self._item_pm_cache: dict[str, QPixmap] = {}
        self._champ_pm_cache: dict[str, QPixmap] = {}
        self._item_icon_targets: dict[str, list[QLabel]] = {}
        self._champ_icon_targets: dict[str, list[QLabel]] = {}
        self._fetching_items: set[str] = set()
        self._fetching_champs: set[str] = set()
        self._grid_rendered: bool = False
        self._auth_alert_dismissed: bool = False
        self._auth_online_checked: bool = False
        self._auth_alert_platform: str = "bilibili"
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="MayhemIcon")
        self._hero_search_timer = QTimer(self)
        self._hero_search_timer.setSingleShot(True)
        self._hero_search_timer.setInterval(120)
        self._hero_search_timer.timeout.connect(self._render_hero_grid)
        self._aug_search_timer = QTimer(self)
        self._aug_search_timer.setSingleShot(True)
        self._aug_search_timer.setInterval(80)
        self._aug_search_timer.timeout.connect(self._render_augment_table)

        self._sig_item_icon.connect(self._on_item_icon_loaded)
        self._sig_champ_icon.connect(self._on_champ_icon_loaded)
        self._sig_hero_sync_progress.connect(self._on_hero_sync_progress)
        self._sig_hero_sync_done.connect(self._on_hero_sync_done)
        self._sig_auth_checked.connect(self._apply_platform_auth_status)

        self._build_ui(initial_enabled)
        self.reload_data(defer_grid=True)

    def shutdown(self) -> None:
        """关闭页面后台图标加载线程池，防止退出时线程泄漏。"""
        self._hero_search_timer.stop()
        self._aug_search_timer.stop()
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._grid_rendered:
            self._grid_rendered = True
            self._render_hero_grid()
        if not self._auth_online_checked:
            self._auth_online_checked = True
            self._refresh_platform_auth_btn(verify_online=True)

    def _build_ui(self, initial_enabled: bool) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(10)

        # ---- 1. 顶部极简一行工具栏 ----
        bar = QFrame(self)
        bar.setObjectName("Card")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(14, 8, 14, 8)
        b_lay.setSpacing(10)

        self.sw_overlay = ToggleSwitch(initial_enabled, bar)
        self.sw_overlay.toggled.connect(self._on_toggle_overlay)
        lbl_sw = QLabel("局内透明浮层", bar)
        lbl_sw.setStyleSheet("font-size: 13px; font-weight: 700;")

        self.lbl_ver = QLabel("", bar)
        self.lbl_ver.setObjectName("MutedLabel")
        self.lbl_ver.setMinimumWidth(0)

        self.btn_install_ocr = QPushButton("安装 OCR 组件", bar)
        self.btn_install_ocr.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install_ocr.clicked.connect(self._on_install_ocr)

        self.btn_platform_auth = QPushButton("🔑 B站/抖音登录", bar)
        self.btn_platform_auth.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_platform_auth.setToolTip("一键手机扫码登录 B站 / 抖音（解锁无 412 限流、官方字幕与抖音视频抓取）")
        self.btn_platform_auth.clicked.connect(self._open_platform_auth_dialog)

        self.btn_update = QPushButton("手动更新数据", bar)
        self.btn_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update.clicked.connect(self._on_check_update)

        self.btn_preview = QPushButton("预览局内浮层", bar)
        self.btn_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_preview.clicked.connect(self._handle_preview)

        self.btn_sync_champ = QPushButton("定位当前英雄", bar)
        self.btn_sync_champ.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync_champ.clicked.connect(self._sync_from_game_champion)

        b_lay.addWidget(self.sw_overlay)
        b_lay.addWidget(lbl_sw)
        b_lay.addWidget(self.lbl_ver, 1)
        b_lay.addWidget(self.btn_install_ocr)
        b_lay.addWidget(self.btn_platform_auth)
        b_lay.addWidget(self.btn_update)
        b_lay.addWidget(self.btn_preview)
        b_lay.addWidget(self.btn_sync_champ)
        root.addWidget(bar)

        # ---- 1.5 登录态过期/即将过期非侵入式警示条（正常状态隐藏） ----
        self.auth_alert_bar = QFrame(self)
        self.auth_alert_bar.setObjectName("AuthAlertBar")
        aa_lay = QHBoxLayout(self.auth_alert_bar)
        aa_lay.setContentsMargins(12, 6, 10, 6)
        aa_lay.setSpacing(8)
        self.lbl_auth_alert = QLabel("", self.auth_alert_bar)
        self.lbl_auth_alert.setWordWrap(True)
        self.lbl_auth_alert.setStyleSheet("border: none; background: transparent; font-size: 11.5px; font-weight: 700;")
        self.btn_auth_quick_qr = QPushButton("📱 立即扫码续期", self.auth_alert_bar)
        self.btn_auth_quick_qr.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auth_quick_qr.clicked.connect(self._open_quick_qr_renew)
        btn_auth_dismiss = QPushButton("×", self.auth_alert_bar)
        btn_auth_dismiss.setFixedSize(22, 22)
        btn_auth_dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_auth_dismiss.setToolTip("暂时关闭提示")
        btn_auth_dismiss.setStyleSheet(
            "QPushButton { border: none; background: transparent; font-size: 14px; font-weight: 700; color: #64748b; }"
            "QPushButton:hover { color: #0f172a; }"
        )
        btn_auth_dismiss.clicked.connect(self._dismiss_auth_alert)
        aa_lay.addWidget(self.lbl_auth_alert, 1)
        aa_lay.addWidget(self.btn_auth_quick_qr)
        aa_lay.addWidget(btn_auth_dismiss)
        self.auth_alert_bar.hide()
        root.addWidget(self.auth_alert_bar)

        self._refresh_platform_auth_btn(verify_online=False)

        # ---- 2. 主视图栈：0 = 英雄选择网格，1 = 英雄整合详情（出装+海克斯）----
        self.inner_stack = QStackedWidget(self)
        self.inner_stack.addWidget(self._build_hero_grid_view())
        self.inner_stack.addWidget(self._build_hero_detail_view())
        root.addWidget(self.inner_stack, 1)

    # ---- 视图 0：一体化英雄选择网格 ----
    def _build_hero_grid_view(self) -> QWidget:
        view = QFrame(self)
        view.setObjectName("Card")
        v_lay = QVBoxLayout(view)
        v_lay.setContentsMargins(16, 14, 16, 14)
        v_lay.setSpacing(12)

        # 搜索 + LOL 职业定位切换（战士/法师/刺客/坦克/射手/辅助）+ 强度档位下拉
        top = QHBoxLayout()
        top.setSpacing(8)
        self.ed_champ_search = QLineEdit(view)
        self.ed_champ_search.setPlaceholderText("搜索英雄名 / 外号（如 剑圣、盲僧、石头人、压缩、EZ、女警、火男）/ 拼音首字母...")
        self.ed_champ_search.setClearButtonEnabled(True)
        self.ed_champ_search.setMinimumHeight(34)
        self.ed_champ_search.textChanged.connect(lambda _=None: self._hero_search_timer.start())
        top.addWidget(self.ed_champ_search, 1)

        self.cmb_strength = QComboBox(view)
        self.cmb_strength.setMinimumHeight(34)
        self.cmb_strength.setFixedWidth(116)
        for key, label in STRENGTH_OPTIONS:
            self.cmb_strength.addItem(label, key)
        self.cmb_strength.currentIndexChanged.connect(self._on_strength_changed)
        top.addWidget(self.cmb_strength)
        v_lay.addLayout(top)

        grp_row = QHBoxLayout()
        grp_row.setSpacing(6)
        self._role_btns: dict[str, QPushButton] = {}
        for key, label in LOL_ROLES:
            btn = QPushButton(label, view)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self._set_role_filter(k))
            self._role_btns[key] = btn
            grp_row.addWidget(btn)
        grp_row.addStretch(1)
        self.lbl_hero_count = QLabel("", view)
        self.lbl_hero_count.setObjectName("MutedLabel")
        grp_row.addWidget(self.lbl_hero_count)
        v_lay.addLayout(grp_row)

        # 英雄头像滚动网格（固定行高避免 150% 高 DPI 下卡片纵向挤压）
        self.grid_scroll = QScrollArea(view)
        self.grid_scroll.setWidgetResizable(True)
        self.grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.grid_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.grid_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._grid_container = QWidget()
        self._grid_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._grid_lay = QGridLayout(self._grid_container)
        self._grid_lay.setContentsMargins(4, 4, 4, 8)
        self._grid_lay.setSpacing(10)
        self._grid_lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.grid_scroll.setWidget(self._grid_container)
        v_lay.addWidget(self.grid_scroll, 1)

        self._style_role_buttons()
        return view

    # ---- 视图 1：点击英雄后的整合推荐详情页（左：勾选我的海克斯 | 右：多套匹配流派与出装）----
    def _build_hero_detail_view(self) -> QWidget:
        page = QWidget(self)
        p_lay = QVBoxLayout(page)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(10)

        # 1) 顶部紧凑英雄信息 + 已选「我的海克斯」胶囊行（绝不横向溢出）
        top_card = QFrame(page)
        top_card.setObjectName("Card")
        t_lay = QVBoxLayout(top_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        btn_back = QPushButton("← 返回", top_card)
        btn_back.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_back.clicked.connect(lambda: self.inner_stack.setCurrentIndex(0))

        self.lbl_detail_avatar = QLabel("", top_card)
        self.lbl_detail_avatar.setFixedSize(40, 40)
        self.lbl_detail_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_detail_avatar.setStyleSheet("border-radius: 8px; background: rgba(148,163,184,35); font-weight: 700;")

        self.lbl_champ_header = QLabel("", top_card)
        self.lbl_champ_header.setStyleSheet("font-size: 15px; font-weight: 700;")
        self.lbl_champ_wr = QLabel("", top_card)
        self.lbl_champ_wr.setObjectName("MutedLabel")

        hdr.addWidget(btn_back)
        hdr.addWidget(self.lbl_detail_avatar)
        hdr.addWidget(self.lbl_champ_header)
        hdr.addStretch(1)
        hdr.addWidget(self.lbl_champ_wr)
        t_lay.addLayout(hdr)

        sim_row = QHBoxLayout()
        sim_row.setSpacing(6)
        lbl_sim = QLabel("我的海克斯：", top_card)
        lbl_sim.setStyleSheet("font-weight: 700; font-size: 12px;")
        sim_row.addWidget(lbl_sim)

        self.sim_chips_lay = QHBoxLayout()
        self.sim_chips_lay.setSpacing(5)
        sim_row.addLayout(self.sim_chips_lay)
        sim_row.addStretch(1)

        self.chk_only_matched = QCheckBox("只看匹配流派", top_card)
        self.chk_only_matched.setChecked(False)
        self.chk_only_matched.toggled.connect(lambda _=False: self._render_current_champion())
        sim_row.addWidget(self.chk_only_matched)

        self.btn_clear_sim = QPushButton("清空", top_card)
        self.btn_clear_sim.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_sim.clicked.connect(self._clear_sim_augments)
        sim_row.addWidget(self.btn_clear_sim)
        t_lay.addLayout(sim_row)
        p_lay.addWidget(top_card)

        # 2) 主体左右分栏：左侧勾选海克斯（~35%）| 右侧匹配的多套流派与出装（~65%）
        split = QHBoxLayout()
        split.setSpacing(10)

        # 左侧：海克斯符文筛选器
        aug_card = QFrame(page)
        aug_card.setObjectName("Card")
        aug_card.setMinimumWidth(286)
        aug_card.setMaximumWidth(328)
        a_lay = QVBoxLayout(aug_card)
        a_lay.setContentsMargins(10, 10, 10, 10)
        a_lay.setSpacing(6)

        lbl_a = QLabel("勾选我的海克斯（悬停看效果 · 点击联动右侧）", aug_card)
        lbl_a.setObjectName("SectionTitle")
        a_lay.addWidget(lbl_a)

        self.ed_aug_search = QLineEdit(aug_card)
        self.ed_aug_search.setPlaceholderText("搜索海克斯名称（Ctrl+F 聚焦）...")
        self.ed_aug_search.setClearButtonEnabled(True)
        self.ed_aug_search.textChanged.connect(lambda _=None: self._aug_search_timer.start())
        a_lay.addWidget(self.ed_aug_search)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.cmb_rarity = QComboBox(aug_card)
        self.cmb_rarity.addItem("全部层级", "all")
        self.cmb_rarity.addItem("棱彩", "prismatic")
        self.cmb_rarity.addItem("黄金", "gold")
        self.cmb_rarity.addItem("白银", "silver")
        self.cmb_rarity.currentIndexChanged.connect(self._on_rarity_changed)

        self.cmb_tier = QComboBox(aug_card)
        self.cmb_tier.addItem("全部梯度", "all")
        self.cmb_tier.addItem("S / A 级", "SA")
        self.cmb_tier.addItem("仅 S 级", "S")
        self.cmb_tier.currentIndexChanged.connect(self._render_augment_table)

        filter_row.addWidget(self.cmb_rarity, 1)
        filter_row.addWidget(self.cmb_tier, 1)
        a_lay.addLayout(filter_row)

        self.tbl_augs = QTableWidget(0, 5, aug_card)
        self.tbl_augs.setHorizontalHeaderLabels(["选", "级", "海克斯符文", "层级", "胜率"])
        self.tbl_augs.verticalHeader().setVisible(False)
        self.tbl_augs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_augs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_augs.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_augs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_augs.setShowGrid(False)
        self.tbl_augs.setAlternatingRowColors(False)
        self.tbl_augs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tbl_augs.setStyleSheet(
            "QTableWidget { background: transparent; border: 1px solid rgba(148,163,184,55); border-radius: 8px; }"
            "QTableWidget::item { padding: 2px 2px; border-bottom: 1px solid rgba(148,163,184,28); }"
            "QTableWidget::item:hover { background: rgba(2,132,199,18); }"
            "QHeaderView::section { background: rgba(148,163,184,28); border: none; "
            "border-bottom: 1px solid rgba(148,163,184,60); padding: 4px 2px; font-size: 11px; font-weight: 700; }"
        )
        hdr_tbl = self.tbl_augs.horizontalHeader()
        hdr_tbl.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr_tbl.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr_tbl.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr_tbl.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_augs.setColumnWidth(0, 26)
        self.tbl_augs.setColumnWidth(1, 26)
        self.tbl_augs.setColumnWidth(3, 40)
        self.tbl_augs.setColumnWidth(4, 58)
        self.tbl_augs.cellClicked.connect(self._on_augment_row_clicked)
        a_lay.addWidget(self.tbl_augs, 1)
        split.addWidget(aug_card)

        # 右侧：多套匹配流派与出装独立滚动区
        builds_card = QFrame(page)
        builds_card.setObjectName("Card")
        bc_lay = QVBoxLayout(builds_card)
        bc_lay.setContentsMargins(14, 10, 10, 10)
        bc_lay.setSpacing(8)

        self.lbl_builds_title = QLabel("多站整合流派与出装推荐", builds_card)
        self.lbl_builds_title.setObjectName("SectionTitle")
        bc_lay.addWidget(self.lbl_builds_title)

        # 来源快捷筛选栏：默认 B站/抖音实证，AramHex 统计退居独立 Tab 互不混杂
        src_filter_row = QHBoxLayout()
        src_filter_row.setSpacing(6)
        self._src_filter_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("trending", "🔥 实证"),
            ("stats", "数据统计"),
            ("all", "全部"),
        ):
            fb = QPushButton(label, builds_card)
            fb.setCursor(Qt.CursorShape.PointingHandCursor)
            fb.setCheckable(True)
            fb.setChecked(key == "trending")
            fb.clicked.connect(lambda _=False, k=key: self._set_source_filter(k))
            src_filter_row.addWidget(fb)
            self._src_filter_btns[key] = fb
        src_filter_row.addStretch(1)

        self.btn_hero_sync = QPushButton("🔍 搜本英雄", builds_card)
        self.btn_hero_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hero_sync.setToolTip("针对当前英雄一键定向搜索多套最新 B站/抖音 教学视频并提取入库")
        self.btn_hero_sync.setStyleSheet(
            "QPushButton { background: rgba(245,158,11,22); color: #b45309; border: 1px solid rgba(245,158,11,130); "
            "border-radius: 6px; padding: 3px 8px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(245,158,11,42); }"
        )
        self.btn_hero_sync.clicked.connect(self._sync_current_hero_videos)
        src_filter_row.addWidget(self.btn_hero_sync)

        self.btn_video_extract = QPushButton("📹 提取", builds_card)
        self.btn_video_extract.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_video_extract.setToolTip("粘贴单条 B 站 / 抖音视频链接，转文本分析出装与加点")
        self.btn_video_extract.setStyleSheet(
            "QPushButton { background: rgba(14,165,233,20); color: #0369a1; border: 1px solid rgba(14,165,233,120); "
            "border-radius: 6px; padding: 3px 8px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(14,165,233,38); }"
        )
        self.btn_video_extract.clicked.connect(self._open_video_extract_dialog)
        src_filter_row.addWidget(self.btn_video_extract)

        self.btn_add_custom = QPushButton("+ 自建", builds_card)
        self.btn_add_custom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_custom.setStyleSheet(
            "QPushButton { background: rgba(16,185,129,22); color: #047857; border: 1px solid rgba(16,185,129,120); "
            "border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(16,185,129,42); }"
        )
        self.btn_add_custom.clicked.connect(self._open_add_custom_playstyle_dialog)
        src_filter_row.addWidget(self.btn_add_custom)
        bc_lay.addLayout(src_filter_row)
        self._refresh_source_filter_styles()

        self.builds_scroll = QScrollArea(builds_card)
        self.builds_scroll.setWidgetResizable(True)
        self.builds_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.builds_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        b_inner = QWidget()
        b_inner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.builds_list_lay = QVBoxLayout(b_inner)
        self.builds_list_lay.setContentsMargins(0, 0, 6, 4)
        self.builds_list_lay.setSpacing(10)
        self.builds_list_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.builds_scroll.setWidget(b_inner)
        bc_lay.addWidget(self.builds_scroll, 1)
        split.addWidget(builds_card, 1)

        p_lay.addLayout(split, 1)
        return page

    # ---- 外部接口 ----
    def refresh_status(self, hotkeys: dict[str, str] | None = None) -> None:
        ocr_ok = has_ocr_runtime()
        self.btn_install_ocr.setVisible(not ocr_ok)
        if self.store.loaded:
            hk = {**DEFAULT_MAYHEM_HOTKEYS, **(hotkeys or getattr(self, "_hotkeys", None) or {})}
            ocr_txt = get_ocr_backend_label()
            k_pick = format_hotkey_label(hk["scan_picked"])
            k_next = format_hotkey_label(hk["next_style"])
            k_cards = format_hotkey_label(hk["scan_cards"])
            k_tog = format_hotkey_label(hk["toggle_overlay"])
            self.lbl_ver.setText(
                f"v{self.store.patch} · {len(self.store.champions)}英雄 · {ocr_txt} · {k_pick}扫 / {k_next}切 / {k_tog}隐"
            )
            sync_at = str(self.store.manifest.get("live_sync_at") or "").replace("T", " ").replace("Z", " UTC")
            sync_line = f"\n最近自动同步：{sync_at}" if sync_at else ""
            self.lbl_ver.setToolTip(
                f"数据版本 v{self.store.patch} · {len(self.store.champions)} 英雄 · {len(self.store.augments)} 符文 · {ocr_txt}{sync_line}\n"
                f"快捷键：{k_pick} 扫已选海克斯 / {k_next} 切换方案 / {k_cards} 重扫三选一 / {k_tog} 显隐浮层 / 按住 Alt 拖动"
            )
        else:
            self.lbl_ver.setText("未加载数据，请点击「手动更新数据」")

    def reload_data(self, defer_grid: bool = False) -> None:
        self.refresh_status()
        champs: list[tuple[str, str, str, float, list[str], str]] = []
        for cid, info in self.store.champions.items():
            cid_s = str(cid)
            name = str(info.get("name") or f"英雄#{cid_s}")
            title = str(info.get("title") or "")
            alias = str(info.get("alias") or "")
            roles = [str(r).lower() for r in (info.get("roles") or [])]
            wr = float(info.get("win_rate") or 0.5)
            # 构造完整搜索索引：中文名 + 称号 + 英文名 + 官方拼音/首字母 + 国服高频外号 + ID
            search_blob = " ".join([
                cid_s,
                name,
                title,
                alias,
                str(info.get("keywords") or ""),
                CHAMPION_CN_NICKNAMES.get(cid_s, ""),
            ]).lower()
            champs.append((cid_s, name, title, wr, roles, search_blob))
        champs.sort(key=lambda x: (-x[3], x[1]))
        self._all_champs_sorted = champs
        if not defer_grid or self.isVisible():
            self._grid_rendered = True
            self._render_hero_grid()
        if self._selected_champ_id and self.inner_stack.currentIndex() == 1:
            self._render_current_champion()

    def select_champion_by_id(self, champion_id: int | str) -> bool:
        target = str(champion_id)
        if target not in self.store.champions:
            return False
        self._selected_champ_id = target
        self._selected_style_id = ""
        self._sim_picked_ids.clear()
        self._render_current_champion()
        self.inner_stack.setCurrentIndex(1)
        return True

    # ---- 英雄网格筛选与渲染 ----
    def _set_role_filter(self, key: str) -> None:
        self._role_filter = key
        self._style_role_buttons()
        self._render_hero_grid()

    def _on_strength_changed(self) -> None:
        self._strength_filter = str(self.cmb_strength.currentData() or "all")
        self._render_hero_grid()

    def _style_role_buttons(self) -> None:
        for key, _ in LOL_ROLES:
            btn = self._role_btns[key]
            if key == self._role_filter:
                btn.setStyleSheet(
                    "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
                    "border-radius: 7px; padding: 4px 14px; font-weight: 700; }"
                )
            else:
                btn.setStyleSheet("QPushButton { padding: 4px 12px; }")

    def _matches_strength(self, wr: float) -> bool:
        f = self._strength_filter
        if f == "all":
            return True
        if f == "hang":
            return wr >= 0.54
        if f == "meng":
            return 0.52 <= wr < 0.54
        if f == "zhong":
            return 0.50 <= wr < 0.52
        if f == "pianla":
            return 0.48 <= wr < 0.50
        return wr < 0.48

    def _render_hero_grid(self) -> None:
        while self._grid_lay.count():
            item = self._grid_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._champ_icon_targets.clear()

        kw = self.ed_champ_search.text().strip().lower()
        tokens = [t for t in kw.split() if t]
        filtered = [
            (cid, name, title, wr)
            for cid, name, title, wr, roles, blob in self._all_champs_sorted
            if (self._role_filter == "all" or self._role_filter in roles)
            and self._matches_strength(wr)
            and (not tokens or all(t in blob for t in tokens))
        ]
        self.lbl_hero_count.setText(f"共 {len(filtered)} 位英雄")

        cols = 7
        for idx, (cid, name, _title, wr) in enumerate(filtered):
            card = _HeroCard(cid, name, wr, self._grid_container)
            card.clicked.connect(self.select_champion_by_id)
            self._request_champ_icon(cid, card.lbl_avatar, 64)
            self._grid_lay.addWidget(card, idx // cols, idx % cols)
        rows = (len(filtered) + cols - 1) // cols if filtered else 1
        self._grid_container.setFixedHeight(max(160, rows * (132 + 10) + 12))

    # ---- 图标异步缓存加载 ----
    def _request_champ_icon(self, cid: str, lbl: QLabel, size: int) -> None:
        if cid in self._champ_pm_cache:
            pm = self._champ_pm_cache[cid]
            if pm.width() != size:
                pm = pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            lbl.setPixmap(pm)
            return
        self._champ_icon_targets.setdefault(cid, []).append(lbl)
        if cid in self._fetching_champs:
            return
        self._fetching_champs.add(cid)

        def _job() -> None:
            p = self.store.get_champion_icon_path(cid, fetch_if_missing=True)
            if p and p.exists():
                self._sig_champ_icon.emit(cid, str(p))

        self._pool.submit(_job)

    def _on_champ_icon_loaded(self, cid: str, path_str: str) -> None:
        self._fetching_champs.discard(cid)
        pm = QPixmap(path_str)
        if pm.isNull():
            return
        pm64 = pm.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._champ_pm_cache[cid] = pm64
        for lbl in self._champ_icon_targets.pop(cid, []):
            try:
                w = lbl.width() or 64
                lbl.setPixmap(pm64 if w == 64 else pm.scaled(w, w, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            except RuntimeError:
                pass

    def _request_item_icon(self, item_id: str, lbl: QLabel) -> None:
        if item_id in self._item_pm_cache:
            lbl.setPixmap(self._item_pm_cache[item_id])
            return
        self._item_icon_targets.setdefault(item_id, []).append(lbl)
        if item_id in self._fetching_items:
            return
        self._fetching_items.add(item_id)

        def _job() -> None:
            p = self.store.get_item_icon_path(item_id, fetch_if_missing=True)
            if p and p.exists():
                self._sig_item_icon.emit(item_id, str(p))

        self._pool.submit(_job)

    def _on_item_icon_loaded(self, item_id: str, path_str: str) -> None:
        self._fetching_items.discard(item_id)
        pm = QPixmap(path_str)
        if pm.isNull():
            return
        pm42 = pm.scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._item_pm_cache[item_id] = pm42
        for lbl in self._item_icon_targets.pop(item_id, []):
            try:
                lbl.setPixmap(pm42)
            except RuntimeError:
                pass

    # ---- 详情页交互与渲染 ----
    def _handle_preview(self) -> None:
        cid = int(self._selected_champ_id) if self._selected_champ_id.isdigit() else 1
        self._on_preview_overlay(cid)

    def _sync_from_game_champion(self) -> None:
        cid = self._get_current_champion_id()
        if cid > 0:
            self.select_champion_by_id(cid)

    def _set_source_filter(self, key: str) -> None:
        self._source_filter = key if key in ("all", "trending", "stats") else "all"
        self._refresh_source_filter_styles()
        self._render_current_champion()

    def _refresh_source_filter_styles(self) -> None:
        for k, btn in getattr(self, "_src_filter_btns", {}).items():
            active = (k == self._source_filter)
            btn.setChecked(active)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            if active:
                bg = "#e11d48" if k == "trending" else "#0284c7"
                btn.setStyleSheet(
                    f"QPushButton {{ background: {bg}; color: #ffffff; border: 1px solid {bg}; "
                    f"border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(148,163,184,26); "
                    "border: 1px solid rgba(148,163,184,75); border-radius: 6px; "
                    "padding: 3px 9px; font-size: 11px; font-weight: 600; }"
                )

    def _select_playstyle(self, style_id: str) -> None:
        self._selected_style_id = style_id
        self._render_current_champion()

    def _handle_apply_playstyle(self, style_id: str) -> None:
        if not self._selected_champ_id.isdigit():
            return
        if self._applied_style_id == style_id:
            self._applied_style_id = ""
            if self._on_apply_playstyle:
                self._on_apply_playstyle(int(self._selected_champ_id), "", list(self._sim_picked_ids))
        else:
            self._applied_style_id = style_id
            if self._on_apply_playstyle:
                self._on_apply_playstyle(int(self._selected_champ_id), style_id, list(self._sim_picked_ids))
        self._render_current_champion()

    def _delete_custom_playstyle(self, style_id: str) -> None:
        if not self._selected_champ_id:
            return
        if self.store.delete_custom_playstyle(self._selected_champ_id, style_id):
            self._render_current_champion()

    def _dismiss_auth_alert(self) -> None:
        self._auth_alert_dismissed = True
        self.auth_alert_bar.hide()

    def _open_quick_qr_renew(self) -> None:
        from .mayhem_auth_dialog import MayhemQrLoginDialog

        plat = self._auth_alert_platform if self._auth_alert_platform in ("bilibili", "douyin") else "bilibili"
        dlg = MayhemQrLoginDialog(self.store.data_dir, plat, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._auth_alert_dismissed = False
        self._refresh_platform_auth_btn(verify_online=True)

    def check_auth_expiration_banner(self, force_show: bool = False) -> dict[str, Any]:
        """立即刷新登录态与过期警示条（手动更新数据前调用可重新唤起提示）。"""
        if force_show:
            self._auth_alert_dismissed = False
        from ..core.mayhem_auth import get_auth_status

        st = get_auth_status(self.store.data_dir)
        self._apply_platform_auth_status(st)
        return st

    def _apply_platform_auth_status(self, st: dict[str, Any]) -> None:
        b_ok = bool(st.get("bilibili_logged_in"))
        d_ok = bool(st.get("douyin_logged_in"))
        b_exp = bool(st.get("bilibili_expired"))
        d_exp = bool(st.get("douyin_expired"))
        b_soon = bool(st.get("bilibili_expiring_soon"))
        d_soon = bool(st.get("douyin_expiring_soon"))
        alert_level = str(st.get("alert_level") or "")
        alert_msg = str(st.get("alert_message") or "")
        self._auth_alert_platform = str(st.get("alert_platform") or "bilibili")

        if b_exp or d_exp:
            if b_exp and d_exp:
                btn_txt = "⚠️ 登录已过期"
            elif b_exp:
                btn_txt = "⚠️ B站已过期"
            else:
                btn_txt = "⚠️ 抖音已过期"
            self.btn_platform_auth.setText(btn_txt)
            self.btn_platform_auth.setToolTip(alert_msg or "登录态已过期，请点击重新扫码登录")
            self.btn_platform_auth.setStyleSheet(
                "QPushButton { background: rgba(239,68,68,22); color: #b91c1c; border: 1px solid rgba(239,68,68,140); "
                "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
            )
        elif b_soon or d_soon:
            btn_txt = "⏰ B站即将过期" if b_soon else "⏰ 抖音即将过期"
            self.btn_platform_auth.setText(btn_txt)
            self.btn_platform_auth.setToolTip(alert_msg or "登录态即将过期，建议提前扫码续期")
            self.btn_platform_auth.setStyleSheet(
                "QPushButton { background: rgba(245,158,11,24); color: #b45309; border: 1px solid rgba(245,158,11,145); "
                "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
            )
        elif b_ok and d_ok:
            if st.get("douyin_verify_required"):
                self.btn_platform_auth.setText("🔑 B站✓ · 抖音✓(待解锁)")
                self.btn_platform_auth.setToolTip("B站与抖音已登录，但抖音待滑动解锁一次网页风控（点击打开登录管理 → 点「🔓 抖音滑块解锁」，免重新扫码）")
                self.btn_platform_auth.setStyleSheet(
                    "QPushButton { background: rgba(245,158,11,22); color: #b45309; border: 1px solid rgba(245,158,11,130); "
                    "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
                )
            else:
                self.btn_platform_auth.setText("🔑 B站✓ · 抖音✓")
                self.btn_platform_auth.setToolTip("B站与抖音登录态有效（点击可管理或重新扫码）")
                self.btn_platform_auth.setStyleSheet(
                    "QPushButton { background: rgba(16,185,129,20); color: #047857; border: 1px solid rgba(16,185,129,110); "
                    "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
                )
        elif b_ok or d_ok:
            b_s = "B站✓" if b_ok else "B站未登"
            d_s = "抖音✓" if d_ok else "抖音未登"
            self.btn_platform_auth.setText(f"🔑 {b_s} · {d_s}")
            self.btn_platform_auth.setToolTip("点击管理 B站 / 抖音 纯二维码扫码登录")
            self.btn_platform_auth.setStyleSheet(
                "QPushButton { background: rgba(14,165,233,18); color: #0369a1; border: 1px solid rgba(14,165,233,110); "
                "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
            )
        else:
            self.btn_platform_auth.setText("🔑 B站/抖音登录")
            self.btn_platform_auth.setToolTip("一键手机扫码登录 B站 / 抖音（仅展示二维码）")
            self.btn_platform_auth.setStyleSheet(
                "QPushButton { background: rgba(124,58,237,16); color: #6d28d9; border: 1px solid rgba(124,58,237,100); "
                "border-radius: 6px; padding: 4px 10px; font-weight: 700; }"
            )

        if alert_level in ("expired", "expiring_soon") and alert_msg and not self._auth_alert_dismissed:
            plat_cn = "B站" if self._auth_alert_platform == "bilibili" else "抖音"
            if alert_level == "expired":
                self.auth_alert_bar.setStyleSheet(
                    "QFrame#AuthAlertBar { background: rgba(239,68,68,18); border: 1px solid rgba(239,68,68,125); border-radius: 8px; }"
                )
                self.lbl_auth_alert.setStyleSheet("border: none; background: transparent; color: #b91c1c; font-size: 11.5px; font-weight: 700;")
                self.lbl_auth_alert.setText(f"❌ {alert_msg}")
                self.btn_auth_quick_qr.setText(f"📱 重新扫码登录{plat_cn}")
                self.btn_auth_quick_qr.setStyleSheet(
                    "QPushButton { background: #dc2626; color: #ffffff; border: 1px solid #dc2626; "
                    "border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }"
                )
            else:
                self.auth_alert_bar.setStyleSheet(
                    "QFrame#AuthAlertBar { background: rgba(245,158,11,22); border: 1px solid rgba(245,158,11,130); border-radius: 8px; }"
                )
                self.lbl_auth_alert.setStyleSheet("border: none; background: transparent; color: #b45309; font-size: 11.5px; font-weight: 700;")
                self.lbl_auth_alert.setText(f"⏰ {alert_msg}")
                self.btn_auth_quick_qr.setText(f"📱 扫码续期{plat_cn}")
                self.btn_auth_quick_qr.setStyleSheet(
                    "QPushButton { background: #d97706; color: #ffffff; border: 1px solid #d97706; "
                    "border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }"
                )
            self.auth_alert_bar.show()
        else:
            self.auth_alert_bar.hide()

    def _refresh_platform_auth_btn(self, verify_online: bool = False) -> None:
        from ..core.mayhem_auth import get_auth_status, verify_auth_online

        st = get_auth_status(self.store.data_dir)
        self._apply_platform_auth_status(st)
        if verify_online:
            def _bg() -> None:
                live_st = verify_auth_online(self.store.data_dir, timeout=6.0)
                try:
                    self._sig_auth_checked.emit(live_st)
                except RuntimeError:
                    pass

            threading.Thread(target=_bg, daemon=True, name="MayhemAuthVerify").start()

    def _open_platform_auth_dialog(self) -> None:
        from .mayhem_auth_dialog import MayhemAuthManagerDialog

        dlg = MayhemAuthManagerDialog(self.store.data_dir, parent=self)
        dlg.exec()
        self._auth_alert_dismissed = False
        self._refresh_platform_auth_btn(verify_online=True)

    def _open_video_extract_dialog(self) -> None:
        cid = self._selected_champ_id
        if not cid or cid not in self.store.champions:
            return
        from .mayhem_video_dialog import MayhemVideoExtractDialog

        dlg = MayhemVideoExtractDialog(self.store, self.engine, cid, parent=self)
        res = dlg.exec()
        self._refresh_platform_auth_btn()
        if res == QDialog.DialogCode.Accepted:
            self._render_current_champion()

    def _open_add_custom_playstyle_dialog(self) -> None:
        cid = self._selected_champ_id
        if not cid or cid not in self.store.champions:
            return
        cname = str(self.store.champions[cid].get("name") or cid)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"新增【{cname}】自定义套路")
        dlg.setMinimumWidth(420)
        form = QFormLayout(dlg)
        form.setSpacing(10)

        ed_name = QLineEdit(dlg)
        ed_name.setPlaceholderText("如：居家办公流 / 泰坦变大流 / 提莫种田流")

        default_augs = "、".join(
            str((self.store.augments.get(aid) or {}).get("name") or "")
            for aid in self._sim_picked_ids
            if aid in self.store.augments
        )
        ed_augs = QLineEdit(default_augs, dlg)
        ed_augs.setPlaceholderText("多个海克斯用逗号或空格分隔（如：尤里卡, 炼狱导管）")

        ed_items = QLineEdit(dlg)
        ed_items.setPlaceholderText("核心装备中文名，逗号/空格分隔（留空则自动补全）")

        ed_skill = QLineEdit(dlg)
        ed_skill.setPlaceholderText("如：主W副E · 有R点R（留空则自动推断）")

        ed_summary = QLineEdit(dlg)
        ed_summary.setPlaceholderText("一句话玩法思路或适用场景（可选）")

        form.addRow("套路名称 *：", ed_name)
        form.addRow("核心海克斯：", ed_augs)
        form.addRow("核心装备：", ed_items)
        form.addRow("技能加点：", ed_skill)
        form.addRow("玩法备注：", ed_summary)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dlg)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("保存到本地")
        btns.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        title = ed_name.text().strip()
        if not title:
            return

        import re as _re
        raw_aug_tokens = [t.strip() for t in _re.split(r"[,，、/\s]+", ed_augs.text().strip()) if t.strip()]
        resolved_augs: list[str] = []
        for tk in raw_aug_tokens:
            m = self.engine.match_augment_text(tk)
            an = m.name if (m and m.confidence >= 0.65) else tk
            if an not in resolved_augs:
                resolved_augs.append(an)

        raw_item_tokens = [t.strip() for t in _re.split(r"[,，、/\s]+", ed_items.text().strip()) if t.strip()]
        resolved_item_ids = self.engine._resolve_item_ids_from_names(raw_item_tokens)

        self.store.add_custom_playstyle(
            cid,
            {
                "name": title,
                "coreAugments": resolved_augs[:4],
                "coreItemIds": resolved_item_ids[:5],
                "coreItems": raw_item_tokens[:5],
                "skillOrder": ed_skill.text().strip(),
                "summary": ed_summary.text().strip() or f"{cname}自定义收藏套路。",
            },
        )
        self._render_current_champion()

    def _on_rarity_changed(self) -> None:
        self._rarity_filter = str(self.cmb_rarity.currentData() or "all")
        self._render_augment_table()

    def _clear_sim_augments(self) -> None:
        if self._sim_picked_ids:
            self._sim_picked_ids.clear()
            self._render_current_champion()

    def _toggle_sim_augment(self, aug_id: str) -> None:
        if aug_id in self._sim_picked_ids:
            self._sim_picked_ids.remove(aug_id)
        else:
            if len(self._sim_picked_ids) >= 4:
                self._sim_picked_ids.pop(0)
            self._sim_picked_ids.append(aug_id)
        self._selected_style_id = ""
        self._render_current_champion()

    def _on_augment_row_clicked(self, row: int, _col: int) -> None:
        it = self.tbl_augs.item(row, 2)
        if it is None:
            return
        aug_id = str(it.data(Qt.ItemDataRole.UserRole) or "")
        if aug_id:
            self._toggle_sim_augment(aug_id)

    @staticmethod
    def _clear_layout(lay) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_current_champion(self) -> None:
        cid = self._selected_champ_id
        if not cid or cid not in self.store.champions:
            return
        champ = self.store.champions[cid]
        name = str(champ.get("name") or f"英雄#{cid}")
        title = str(champ.get("title") or "")
        wr = float(champ.get("win_rate") or 0.5)
        games = int(champ.get("games") or 0)

        self.lbl_detail_avatar.setText(name[:2])
        self._request_champ_icon(cid, self.lbl_detail_avatar, 44)

        advice: DynamicBuildAdvice = self.engine.recommend_build(
            cid,
            self._sim_picked_ids,
            [],
        )
        tag_txt, _ = _strength_tag(wr)
        self.lbl_champ_header.setText(f"{name} · {title}" if title else name)
        self.lbl_champ_wr.setText(f"{tag_txt} · 胜率 {wr * 100:.1f}% · {games // 10000}万场" if games >= 10000 else f"{tag_txt} · 胜率 {wr * 100:.1f}%")

        # 我的海克斯胶囊
        self._clear_layout(self.sim_chips_lay)
        if not advice.picked_augments:
            empty = QLabel("未选（点击左侧任意海克斯即可实时筛选匹配流派）", self)
            empty.setObjectName("MutedLabel")
            self.sim_chips_lay.addWidget(empty)
        else:
            for aug in advice.picked_augments:
                aid = aug["id"]
                color = RARITY_HEX.get(aug.get("rarity", "silver"), "#64748b")
                btn = QPushButton(f"{aug['name']} ×", self)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                ainfo_c = self.store.augments.get(aid) or {}
                desc_c = str(ainfo_c.get("desc") or "").strip()
                tip_c = f"【{aug['name']}】\n效果：{desc_c}\n（点击移除）" if desc_c else f"【{aug['name']}】（点击移除）"
                btn.setToolTip(tip_c)
                btn.setStyleSheet(
                    f"QPushButton {{ color: {color}; border: 1.5px solid {color}; "
                    f"border-radius: 6px; padding: 1px 7px; font-size: 11px; font-weight: 700; }}"
                )
                btn.clicked.connect(lambda _=False, x=aid: self._toggle_sim_augment(x))
                self.sim_chips_lay.addWidget(btn)

        # 平铺多站整合流派与出装卡片（多匹配流派全部筛选展示）
        b_container = self.builds_scroll.widget() if hasattr(self, "builds_scroll") else None
        if b_container is not None:
            b_container.setUpdatesEnabled(False)
        self._clear_layout(self.builds_list_lay)
        self._item_icon_targets.clear()

        all_styles = list(advice.playstyles)

        def _is_trending(ps) -> bool:
            return bool(ps.platform) or ("抖音" in ps.source) or ("B站" in ps.source)

        trending_count = sum(1 for ps in all_styles if _is_trending(ps))
        if "trending" in getattr(self, "_src_filter_btns", {}):
            self._src_filter_btns["trending"].setText(f"🔥 实证 ({trending_count})")

        if self._source_filter == "trending":
            filtered_styles = [ps for ps in all_styles if _is_trending(ps)]
        elif self._source_filter == "stats":
            filtered_styles = [ps for ps in all_styles if not _is_trending(ps)]
        else:
            filtered_styles = all_styles

        matched_styles = [ps for ps in filtered_styles if ps.matched_augments]
        if self._sim_picked_ids and self.chk_only_matched.isChecked() and matched_styles:
            playstyles = matched_styles
            self.lbl_builds_title.setText(
                f"⚡ 按已选 {len(self._sim_picked_ids)} 个符文推荐出装（匹配 {len(playstyles)} 套 / 共 {len(all_styles)} 套）"
            )
        else:
            playstyles = filtered_styles
            if self._source_filter == "trending" and not playstyles:
                self.lbl_builds_title.setText(
                    "该英雄暂无 B站/抖音 实证套路（可一键定向搜抓，或切去「数据统计(AramHex)」参考）"
                )
            elif self._sim_picked_ids:
                self.lbl_builds_title.setText(
                    f"⚡ 按已选 {len(self._sim_picked_ids)} 个符文排序展示（共 {len(playstyles)} 套 · 专属推荐置顶）"
                )
            else:
                self.lbl_builds_title.setText(
                    f"海克斯大乱斗实证方案（共 {len(playstyles)} 套 · 按博主与前提独立展示）"
                    if self._source_filter == "trending"
                    else f"国服海克斯大乱斗出装方案（共 {len(playstyles)} 套 · 左侧点选符文或局内按 F6 自动重排）"
                )

        card_parent = b_container or self
        if self._source_filter == "trending" and not playstyles:
            empty_card = QFrame(card_parent)
            empty_card.setObjectName("SubCard")
            el = QVBoxLayout(empty_card)
            el.setContentsMargins(16, 18, 16, 18)
            el.setSpacing(10)
            lbl_e = QLabel(
                "当前英雄尚未抓取到 B站/抖音 实证套路。\n"
                "点击下方按钮即可定向搜索该英雄多套最新 B站/抖音 教学视频并提取真实出装与加点：",
                empty_card,
            )
            lbl_e.setWordWrap(True)
            lbl_e.setStyleSheet("font-size: 12px; color: #475569;")
            el.addWidget(lbl_e)
            erow = QHBoxLayout()
            btn_go = QPushButton("🔍 立即搜索本英雄 B站/抖音 套路", empty_card)
            btn_go.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_go.setStyleSheet(
                "QPushButton { background: #d97706; color: #ffffff; border: 1px solid #d97706; "
                "border-radius: 6px; padding: 6px 14px; font-size: 12px; font-weight: 700; }"
            )
            btn_go.clicked.connect(self._sync_current_hero_videos)
            btn_stat = QPushButton("临时查看数据统计(AramHex)", empty_card)
            btn_stat.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_stat.clicked.connect(lambda: self._set_source_filter("stats"))
            erow.addWidget(btn_go)
            erow.addWidget(btn_stat)
            erow.addStretch(1)
            el.addLayout(erow)
            self.builds_list_lay.addWidget(empty_card)
            empty_card.show()

        for ps in playstyles:
            card = QFrame(card_parent)
            card.setObjectName("SubCard")
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            is_tr = _is_trending(ps)
            if ps.matched_augments:
                card.setStyleSheet("QFrame#SubCard { border: 1.5px solid #059669; border-radius: 10px; }")
            elif is_tr:
                card.setStyleSheet("QFrame#SubCard { border: 1.2px solid rgba(225,29,72,95); border-radius: 10px; }")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 9, 10, 9)
            cl.setSpacing(6)

            # 第 1 行：流派标题 + 胜率 + 固定右对齐「应用到浮层」按钮（绝不横向裁切）
            ch1 = QHBoxLayout()
            ch1.setSpacing(6)
            lbl_t = QLabel(ps.title, card)
            lbl_t.setStyleSheet("font-size: 13px; font-weight: 700;")
            lbl_t.setWordWrap(True)
            ch1.addWidget(lbl_t, 1)

            if ps.win_rate > 0:
                lbl_w = QLabel(f"胜率 {ps.win_rate * 100:.1f}%", card)
                lbl_w.setStyleSheet("color: #d97706; font-weight: 700; font-size: 11px;")
                ch1.addWidget(lbl_w)

            is_applied = (ps.style_id == self._applied_style_id)
            btn_apply = QPushButton("🔒 已锁定 · 解锁" if is_applied else "🔒 锁定到浮层", card)
            btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_apply.setFixedHeight(25)
            btn_apply.setToolTip(
                "已锁定为赌套路模式：出装、加点与三选一均围绕此套路（再次点击切回随缘模式）"
                if is_applied
                else "应用并锁定此套路到局内浮层，死等目标海克斯时三选一会优先标红核心卡"
            )
            if is_applied:
                btn_apply.setStyleSheet(
                    "QPushButton { background: #d97706; color: #ffffff; border: 1px solid #d97706; "
                    "border-radius: 6px; padding: 0px 9px; font-size: 11px; font-weight: 700; }"
                )
            else:
                btn_apply.setStyleSheet(
                    "QPushButton { background: #0284c7; color: #ffffff; border: 1px solid #0284c7; "
                    "border-radius: 6px; padding: 0px 9px; font-size: 11px; font-weight: 600; }"
                )
            btn_apply.clicked.connect(
                lambda _=False, sid=ps.style_id: self._handle_apply_playstyle(sid)
            )
            if ps.platform == "我的套路" or ps.source.startswith("我的收藏"):
                btn_del = QPushButton("删除", card)
                btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_del.setFixedHeight(25)
                btn_del.setStyleSheet(
                    "QPushButton { background: rgba(239,68,68,18); color: #dc2626; border: 1px solid rgba(239,68,68,90); "
                    "border-radius: 6px; padding: 0px 7px; font-size: 11px; font-weight: 600; }"
                )
                btn_del.clicked.connect(lambda _=False, sid=ps.style_id: self._delete_custom_playstyle(sid))
                ch1.addWidget(btn_del)
            ch1.addWidget(btn_apply)
            cl.addLayout(ch1)

            # 第 2 行：已核对/未核对标记 + 来源 / 热门标签 / 匹配符文胶囊
            ch2 = QHBoxLayout()
            ch2.setSpacing(5)
            is_uv = bool(getattr(ps, "user_verified", False))
            lbl_uv = QLabel("✓ 已核对" if is_uv else "未核对", card)
            lbl_uv.setToolTip(
                "你已人工核对并确认的套路（优先显示）"
                if is_uv
                else "尚未经你人工核对的套路（仅供参考）"
            )
            if is_uv:
                lbl_uv.setStyleSheet(
                    "color: #047857; background: rgba(16,185,129,28); border: 1px solid rgba(16,185,129,110); "
                    "padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                )
            else:
                lbl_uv.setStyleSheet(
                    "color: #92400e; background: rgba(245,158,11,20); border: 1px solid rgba(245,158,11,90); "
                    "padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                )
            ch2.addWidget(lbl_uv)

            if "抖音·B站" in ps.source:
                src_col, src_bg = "#ea580c", "rgba(234,88,12,24)"
            elif "抖音" in ps.source:
                src_col, src_bg = "#e11d48", "rgba(225,29,72,22)"
            elif "B站" in ps.source:
                src_col, src_bg = "#db2777", "rgba(219,39,119,22)"
            elif "海斗" in ps.source or "联动" in ps.source or "动态" in ps.source:
                src_col, src_bg = "#9333ea", "rgba(147,51,234,20)"
            else:
                src_col, src_bg = "#0284c7", "rgba(2,132,199,18)"
            lbl_src = QLabel(ps.source, card)
            lbl_src.setStyleSheet(
                f"color: {src_col}; background: {src_bg}; padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
            )
            ch2.addWidget(lbl_src)

            if ps.hot_tag:
                tag_col = "#b45309" if "T0" in ps.hot_tag else ("#7c3aed" if "黑科技" in ps.hot_tag else "#0f766e")
                lbl_tag = QLabel(ps.hot_tag, card)
                lbl_tag.setStyleSheet(
                    f"color: {tag_col}; background: rgba(148,163,184,26); padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                )
                ch2.addWidget(lbl_tag)

            if ps.skill_order:
                lbl_sk = QLabel(f"⚡ 加点：{ps.skill_order}", card)
                lbl_sk.setToolTip(ps.skill_tip or ps.skill_order)
                lbl_sk.setStyleSheet(
                    "color: #0f766e; background: rgba(13,148,136,22); border: 1px solid rgba(13,148,136,75); "
                    "padding: 1px 7px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                )
                ch2.addWidget(lbl_sk)

            if ps.source_url:
                btn_src = QPushButton("📎 原视频验真", card)
                btn_src.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_src.setToolTip(f"点击在浏览器打开原始验证链接：\n{ps.source_url}")
                btn_src.setStyleSheet(
                    "QPushButton { color: #2563eb; background: rgba(37,99,235,16); border: 1px solid rgba(37,99,235,80); "
                    "border-radius: 5px; padding: 1px 7px; font-size: 10px; font-weight: 700; }"
                    "QPushButton:hover { background: rgba(37,99,235,34); }"
                )
                btn_src.clicked.connect(lambda _=False, u=ps.source_url: QDesktopServices.openUrl(QUrl(u)))
                ch2.addWidget(btn_src)

            if ps.matched_augments:
                lbl_m = QLabel("✓ 匹配 " + "+".join(ps.matched_augments[:2]), card)
                lbl_m.setStyleSheet(
                    "color: #059669; background: rgba(5,150,105,24); padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                )
                ch2.addWidget(lbl_m)
            ch2.addStretch(1)
            cl.addLayout(ch2)

            # 第 2.5 行：关键前提标签（明确区分有无纯粹主义者、回归基本功、居家办公等，避免混淆）
            prereqs = list(getattr(ps, "prerequisite_tags", []) or [])
            if prereqs:
                ch_pre = QHBoxLayout()
                ch_pre.setSpacing(5)
                for pt in prereqs[:5]:
                    if "需纯粹主义" in pt or pt.startswith("⚡"):
                        p_col, p_bg, p_bd = "#b45309", "rgba(245,158,11,24)", "rgba(245,158,11,110)"
                    elif "无纯粹主义" in pt:
                        p_col, p_bg, p_bd = "#047857", "rgba(16,185,129,20)", "rgba(16,185,129,90)"
                    elif "回归基本功" in pt:
                        p_col, p_bg, p_bd = "#be123c", "rgba(225,29,72,18)", "rgba(225,29,72,95)"
                    else:
                        p_col, p_bg, p_bd = "#4338ca", "rgba(99,102,241,18)", "rgba(99,102,241,85)"
                    lbl_pt = QLabel(pt, card)
                    lbl_pt.setStyleSheet(
                        f"color: {p_col}; background: {p_bg}; border: 1px solid {p_bd}; "
                        "padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 700;"
                    )
                    ch_pre.addWidget(lbl_pt)
                ch_pre.addStretch(1)
                cl.addLayout(ch_pre)

            info_parts: list[str] = []
            if ps.summary:
                info_parts.append(ps.summary)
            if ps.key_augments:
                info_parts.append("核心：" + " / ".join(ps.key_augments[:4]))
            extra_parts: list[str] = []
            if ps.when_to_use:
                extra_parts.append(f"✅ 适用：{ps.when_to_use}")
            if ps.when_not_to_use:
                extra_parts.append(f"⚠️ 避坑：{ps.when_not_to_use}")
            txt = "  |  ".join(info_parts) + ("\n" + "  ".join(extra_parts) if extra_parts else "")
            if txt.strip():
                lbl_info = QLabel(txt, card)
                lbl_info.setObjectName("MutedLabel")
                lbl_info.setStyleSheet("font-size: 11px;")
                lbl_info.setWordWrap(True)
                cl.addWidget(lbl_info)

            # 第 3 行（可选）：出门散件 / 卖鞋 / 前N件固定节奏说明条
            stage_note = str(getattr(ps, "core_stage_note", "") or "").strip()
            if stage_note:
                lbl_stage = QLabel(f"🧭 出门与合成节奏：{stage_note}", card)
                lbl_stage.setWordWrap(True)
                lbl_stage.setStyleSheet(
                    "color: #0369a1; background: rgba(14,165,233,16); border: 1px solid rgba(14,165,233,85); "
                    "border-radius: 6px; padding: 3px 8px; font-size: 10.5px; font-weight: 700;"
                )
                cl.addWidget(lbl_stage)

            # 第 3.5 行：【固定必出核心装 ①~⑥】紧跟【可选补装（带图标 + AP多/AD多等场景短签）】一体化网格
            _ord_syms = ("①", "②", "③", "④", "⑤", "⑥")
            all_cells: list[tuple[str, Any, int]] = [("core", it, idx_it) for idx_it, it in enumerate(ps.items)]
            sit_list = list(ps.situational_items[:6])
            for idx_s, sit_it in enumerate(sit_list):
                all_cells.append(("sit", sit_it, idx_s))

            per_row = 6
            row_start = 0
            while row_start < len(all_cells):
                chunk = all_cells[row_start : row_start + per_row]
                i_row = QHBoxLayout()
                i_row.setSpacing(6)
                prev_kind = ""
                for kind, it_obj, idx_in_kind in chunk:
                    if prev_kind == "core" and kind == "sit":
                        # 固定必出与可选补装之间的竖向醒目分隔线
                        sep_wrap = QFrame(card)
                        sep_wrap.setFixedWidth(18)
                        sep_wrap.setStyleSheet("QFrame { border: none; background: transparent; }")
                        sep_lay = QVBoxLayout(sep_wrap)
                        sep_lay.setContentsMargins(0, 8, 0, 8)
                        sep_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
                        sep_lbl = QLabel("可\n选\n>", sep_wrap)
                        sep_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                        sep_lbl.setStyleSheet(
                            "border-left: 1.5px dashed rgba(99,102,241,140); padding-left: 3px; "
                            "color: #4f46e5; font-size: 9px; font-weight: 800; background: transparent;"
                        )
                        sep_lay.addWidget(sep_lbl)
                        i_row.addWidget(sep_wrap)

                    cell = QFrame(card)
                    cell.setMinimumWidth(68)
                    cell.setMinimumHeight(92)
                    cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                    if len(chunk) < per_row:
                        cell.setMaximumWidth(118)

                    c_lay = QVBoxLayout(cell)
                    c_lay.setContentsMargins(4, 6, 4, 5)
                    c_lay.setSpacing(3)
                    c_lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

                    ico = QLabel(it_obj.name[:2], cell)
                    ico.setFixedSize(34, 34)
                    ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    ico.setStyleSheet("border: none; background: transparent; font-weight: 700; font-size: 11px;")
                    self._request_item_icon(it_obj.item_id, ico)

                    disp_name = f"{it_obj.name} / {it_obj.alt_name}" if getattr(it_obj, "alt_name", "") else it_obj.name
                    lbl_n = QLabel(disp_name, cell)
                    lbl_n.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                    lbl_n.setWordWrap(True)
                    lbl_n.setMinimumHeight(26)
                    lbl_n.setStyleSheet("border: none; background: transparent; font-size: 10px; font-weight: 600; color: #1e293b;")

                    if kind == "core":
                        is_ord_inc = bool(getattr(ps, "order_incomplete", False))
                        if it_obj.synergy_reason:
                            cell.setStyleSheet("QFrame { border: 1.5px solid #a855f7; border-radius: 7px; background: rgba(168,85,247,14); }")
                        elif idx_in_kind == 0 and not it_obj.is_boot and not is_ord_inc:
                            cell.setStyleSheet("QFrame { border: 1.5px solid rgba(217,119,6,145); border-radius: 7px; background: rgba(254,243,199,68); }")
                        else:
                            cell.setStyleSheet("QFrame { border: 1px solid rgba(148,163,184,80); border-radius: 7px; background: rgba(248,250,252,175); }")
                        ord_s = _ord_syms[idx_in_kind] if idx_in_kind < len(_ord_syms) else f"#{idx_in_kind + 1}"
                        if is_ord_inc:
                            tag_t, tag_c = "核心·序未全", "#64748b"
                        elif getattr(it_obj, "alt_name", ""):
                            tag_t, tag_c = f"{ord_s} 二选一", "#b45309"
                        elif it_obj.synergy_reason:
                            tag_t, tag_c = f"{ord_s} ★联动", "#9333ea"
                        elif it_obj.is_boot:
                            tag_t, tag_c = f"{ord_s} 鞋", "#0284c7"
                        elif idx_in_kind == 0:
                            tag_t, tag_c = f"{ord_s} 首件", "#b45309"
                        else:
                            tag_t, tag_c = f"{ord_s} 必出", "#475569"
                        lbl_tag = QLabel(tag_t, cell)
                        lbl_tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
                        lbl_tag.setFixedHeight(15)
                        lbl_tag.setStyleSheet(f"border: none; background: transparent; color: {tag_c}; font-size: 9px; font-weight: 700;")
                        cell.setToolTip(
                            f"第{idx_in_kind + 1}件必出核心：{it_obj.name}\n{it_obj.synergy_reason}"
                            if it_obj.synergy_reason
                            else f"第{idx_in_kind + 1}件必出核心：{it_obj.name}"
                        )
                    else:
                        short_tag, tag_c = format_situational_short_tag(it_obj.synergy_reason, it_obj.name, compact=False)
                        cell.setStyleSheet(
                            "QFrame { border: 1.5px dashed rgba(99,102,241,145); border-radius: 7px; background: rgba(99,102,241,11); }"
                        )
                        lbl_tag = QLabel(short_tag, cell)
                        lbl_tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
                        lbl_tag.setFixedHeight(16)
                        lbl_tag.setStyleSheet(
                            f"border: none; background: rgba(255,255,255,180); color: {tag_c}; "
                            "border-radius: 4px; padding: 0px 3px; font-size: 9px; font-weight: 700;"
                        )
                        raw_cond = str(it_obj.synergy_reason or "按对面阵容灵活选择").strip()
                        cell.setToolTip(f"【可选补装】{it_obj.name}\n适用局势：{raw_cond}")

                    c_lay.addWidget(ico, 0, Qt.AlignmentFlag.AlignCenter)
                    c_lay.addWidget(lbl_n)
                    c_lay.addWidget(lbl_tag)
                    i_row.addWidget(cell, 1)
                    prev_kind = kind
                if len(chunk) < per_row:
                    i_row.addStretch(1)
                cl.addLayout(i_row)
                row_start += per_row

            # 第 4 行（图例提示）：明确区分固定必出 vs 紧跟其后的可选补装（悬停看原话条件）
            if sit_list:
                lbl_sit_hint = QLabel(
                    "💡 实线格为固定必出核心装（按 ①→⑥ 合成）；右侧虚线紫格为按对面阵容可选补装（如 AP多/暴击多/缺吸血/打肉，悬停看原话）",
                    card,
                )
                lbl_sit_hint.setWordWrap(True)
                lbl_sit_hint.setStyleSheet("color: #4f46e5; font-size: 10px; font-weight: 600;")
                cl.addWidget(lbl_sit_hint)

            # 第 5 行：口播核心打法 / 加点要点
            if ps.skill_tip:
                lbl_foot = QLabel(f"🎯 打法/加点要点：{ps.skill_tip}", card)
                lbl_foot.setObjectName("MutedLabel")
                lbl_foot.setStyleSheet("font-size: 10.5px;")
                lbl_foot.setWordWrap(True)
                cl.addWidget(lbl_foot)

            self.builds_list_lay.addWidget(card)
            card.show()

        self.builds_list_lay.addStretch(1)
        if hasattr(self, "builds_scroll"):
            # 立即激活并同步滚动区容器真实高度，避免切换英雄时出现首帧纵向挤压与滚动条归零闪烁
            self.builds_list_lay.invalidate()
            self.builds_list_lay.activate()
            if b_container is not None:
                vp = self.builds_scroll.viewport()
                sb_w = self.builds_scroll.verticalScrollBar().sizeHint().width() if len(playstyles) >= 2 else 0
                vp_w = max(320, vp.width() - (sb_w if not self.builds_scroll.verticalScrollBar().isVisible() else 0))
                b_container.setMinimumHeight(0)
                hfw = self.builds_list_lay.heightForWidth(vp_w) if self.builds_list_lay.hasHeightForWidth() else 0
                min_cards_h = max(hfw, b_container.minimumSizeHint().height())
                target_h = max(vp.height(), min_cards_h)
                b_container.setMinimumHeight(min_cards_h)
                b_container.resize(vp_w, target_h)
                b_container.updateGeometry()
                b_container.setUpdatesEnabled(True)
            self.builds_scroll.verticalScrollBar().setValue(0)
        self._render_augment_table()

    def _render_augment_table(self) -> None:
        cid = self._selected_champ_id
        if not cid or cid not in self.store.champions:
            self.tbl_augs.setRowCount(0)
            return

        champ = self.store.champions[cid]
        champ_augs: dict[str, dict[str, Any]] = champ.get("augments") or {}
        kw = self.ed_aug_search.text().strip().lower()
        tier_filter = str(self.cmb_tier.currentData() or "all")

        rows: list[tuple[int, float, int, int, str, dict[str, Any], dict[str, Any] | None]] = []
        rarity_order = {"prismatic": 3, "gold": 2, "silver": 1}
        for aid, ainfo in self.store.augments.items():
            aname = str(ainfo.get("name") or "")
            if not aname:
                continue
            rarity = str(ainfo.get("rarity") or "silver")
            stat = champ_augs.get(aid)
            has_stat = stat is not None
            tier = str(stat.get("t") or "B") if stat else "-"
            if self._rarity_filter != "all" and rarity != self._rarity_filter:
                continue
            if tier_filter == "SA" and tier not in ("S", "A"):
                continue
            if tier_filter == "S" and tier != "S":
                continue
            if kw and kw not in aname.lower():
                continue
            swr = float(stat.get("swr") or 0.5) if stat else 0.0
            picked_flag = 1 if aid in self._sim_picked_ids else 0
            rows.append((picked_flag, 1.0 if has_stat else 0.0, swr, TIER_RANK.get(tier, 0) if has_stat else rarity_order.get(rarity, 0), aid, ainfo, stat))

        rows.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3], str(x[5].get("name") or "")))

        self.tbl_augs.setRowCount(len(rows))
        for r_idx, (_, _, _, _, aid, ainfo, stat) in enumerate(rows):
            picked = aid in self._sim_picked_ids
            has_stat = stat is not None
            tier = str(stat.get("t") or "B") if stat else "—"
            rarity = str(ainfo.get("rarity") or "silver")
            wr = float(stat.get("wr") or 0.5) if stat else 0.0
            games = int(stat.get("g") or 0) if stat else 0

            it_pick = QTableWidgetItem("☑" if picked else "☐")
            it_pick.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if picked:
                it_pick.setForeground(QColor("#059669"))

            it_tier = QTableWidgetItem(tier)
            it_tier.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            f_bold = QFont()
            f_bold.setBold(True)
            it_tier.setFont(f_bold)
            it_tier.setForeground(QColor(TIER_HEX.get(tier, "#94a3b8")))

            aname_disp = str(ainfo.get("name") or "")
            agg_t = str(stat.get("agg") or "") if stat else ""
            base_wr = float(champ.get("win_rate") or 0.5)
            swr = float(stat.get("swr") or base_wr) if stat else base_wr
            if has_stat and swr - base_wr >= 0.045 and games >= 500:
                aname_disp = f"🔥 {aname_disp}"
            it_name = QTableWidgetItem(aname_disp)
            it_name.setData(Qt.ItemDataRole.UserRole, aid)
            it_name.setFont(f_bold)
            syn_hint = self.engine.get_augment_synergy_hint(cid, aid)
            aug_desc = str(ainfo.get("desc") or "").strip()
            rar_cn = RARITY_LABELS.get(rarity, rarity)
            tier_lbl = f"{tier}级" if has_stat else "全池符文"
            tip_parts = [f"【{ainfo.get('name') or ''}】({rar_cn} · {tier_lbl})"]
            if aug_desc:
                tip_parts.append(f"效果：{aug_desc}")
            if has_stat:
                tip_parts.append(f"胜率：{wr * 100:.1f}% · 样本 {games:,} 场")
            else:
                tip_parts.append("胜率：暂无该英雄统计样本（勾选仍可触发联动推荐）")
            if agg_t:
                tip_parts.append(f"ARAMGG 评级：{agg_t}")
            if syn_hint != "-":
                tip_parts.append(f"联动装备：{syn_hint}")
            full_tip = "\n".join(tip_parts)

            it_rar = QTableWidgetItem(rar_cn)
            it_rar.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_rar.setForeground(QColor(RARITY_HEX.get(rarity, "#64748b")))

            it_wr = QTableWidgetItem(f"{wr * 100:.1f}%" if has_stat else "—")
            it_wr.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if not has_stat:
                it_wr.setForeground(QColor("#94a3b8"))

            row_bg = QColor(236, 253, 245) if picked else (QColor(248, 250, 252) if r_idx % 2 == 1 else QColor(255, 255, 255))
            for col_idx, cell_item in enumerate((it_pick, it_tier, it_name, it_rar, it_wr)):
                cell_item.setBackground(row_bg)
                cell_item.setToolTip(full_tip)
                self.tbl_augs.setItem(r_idx, col_idx, cell_item)
            self.tbl_augs.setRowHeight(r_idx, 30)

    def _sync_current_hero_videos(self) -> None:
        if self._hero_syncing or not self._selected_champ_id:
            return
        cid = self._selected_champ_id
        self._hero_syncing = True
        self.btn_hero_sync.setEnabled(False)
        self.btn_hero_sync.setText("⏳ 正在搜抓...")

        def _worker() -> None:
            try:
                from ..core.mayhem_video_extractor import sync_single_champion_videos

                res = sync_single_champion_videos(
                    self.store,
                    cid,
                    max_videos=4,
                    whisper_model="small",
                    on_progress=lambda m: self._sig_hero_sync_progress.emit(m),
                )
                self._sig_hero_sync_done.emit(cid, bool(res.get("ok")), str(res.get("message") or ""))
            except Exception as exc:  # noqa: BLE001
                self._sig_hero_sync_done.emit(cid, False, f"搜抓失败：{exc}")

        threading.Thread(target=_worker, daemon=True, name="MayhemHeroSync").start()

    def _on_hero_sync_progress(self, msg: str) -> None:
        short = msg if len(msg) <= 22 else msg[:21] + "…"
        self.btn_hero_sync.setText(f"⏳ {short}")
        self.lbl_builds_title.setText(f"⏳ {msg}")

    def _on_hero_sync_done(self, cid: str, ok: bool, msg: str) -> None:
        self._hero_syncing = False
        self.btn_hero_sync.setEnabled(True)
        self.btn_hero_sync.setText("🔍 搜本英雄套路")
        if ok:
            self.store.load_local()
        if cid == self._selected_champ_id:
            self._render_current_champion()
            if msg:
                self.lbl_builds_title.setText(f"{'✅ ' if ok else '⚠️ '}{msg}")
