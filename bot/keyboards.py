"""Persian reply keyboards (phase-1 cleanup 1405-07-18).

Menu tree (role-filtered through ``services.permissions``)::

    منوی اصلی
    ├─ 📥 موجودی روزانه سایت      ├─ 🧾 گزارش تاندیش
    ├─ 🛒 درخواست مواد            ├─ ↩️ برگشت به انبار
    ├─ 📊 گزارش‌ها  →  پیش بینی مواد بر حسب تناژ تولید
    ├─ 📤 ورود فایل‌ها → 📦 منبع اصلی
    └─ ⚙️ تنظیمات (مالک/مدیر)     └─ ❓ راهنما

Every keyboard carries a private ``_menu`` key (stripped before sending) so the
bot knows where the user is; the uniform last row «⬅️ بازگشت» (one level up via
``MENU_PARENT``) + «🏠 منوی اصلی» works everywhere. Multi-step flows use
«✖️ انصراف». Old button labels stay usable through ``LEGACY_ALIASES`` (renamed)
and ``REMOVED_HINTS`` (removed features → short hint).
"""
from __future__ import annotations

from config import FILE_TYPES, SITE_STOCK_GROUPS, TUNDISH_TYPES
from bot.bale_api import BaleClient
from services import permissions as perm

# ---------------------------------------------------------------------------
# Uniform navigation
# ---------------------------------------------------------------------------
BTN_BACK = "⬅️ بازگشت"
BTN_HOME = "🏠 منوی اصلی"
BTN_CANCEL = "✖️ انصراف"
MAIN_MENU_TEXT = "🏠 منوی اصلی — یک گزینه را انتخاب کنید."
NAV_ROW = [BTN_BACK, BTN_HOME]

# menu key → parent menu key (``None`` = top). Flow keyboards use key "flow" and
# return to the menu that opened them.
MENU_PARENT: dict[str, str | None] = {
    "main": None,
    "site_stock": "main",
    "tundish_report": "main",
    "reports": "main",
    "critical": "reports",
    "inbound_history": "reports",
    "main_goal": "reports",
    "mg_inputs": "main_goal",
    "mg_history": "main_goal",
    "files": "main",
    "main_source": "files",
    "settings": "main",
    "users": "settings",
    "tr_settings": "settings",
    "tr_section_settings": "tr_settings",
    "reminders": "settings",
    "contractor_rep": "settings",
    "stock_group": "settings",
    "appearance": "settings",
    "assistant": "settings",
    "assistant_ask": "main",
    "backup": "settings",
    "update": "settings",
    "appearance_item": "appearance",
    "role_perms": "settings",
    "letterhead": "appearance",
    "guide_roles": "users",
    "intro_doc": "users",
    "role_guide": "guide_roles",
    "material_request": "main",
    "warehouse_return": "main",
}


def _kb(rows: list[list[str]], menu: str | None = None, *, nav: bool = True) -> dict:
    """Reply keyboard + optional uniform nav row + private ``_menu`` marker.

    When the owner has enabled the voice assistant, «🤖 از دستیار بپرس» is added
    here — every menu built with ``_kb`` gets it, including ones added later.
    The main menu never gets «⬅️ بازگشت» / «🏠 منوی اصلی».
    """
    rows = [list(r) for r in rows if r]
    if rows and rows[-1] == list(NAV_ROW):
        rows.pop()
        nav = True
    if assistant_menu_on() and not any(BTN_ASK_ASSISTANT in r for r in rows):
        rows.append([BTN_ASK_ASSISTANT])
    if nav and menu != "main":
        present = {b for r in rows for b in r}
        need = [b for b in NAV_ROW if b not in present]
        if need:
            rows.append(need)
    markup = BaleClient.reply_keyboard(rows)
    if menu:
        markup["_menu"] = menu
    return markup


def _pairs(buttons: list[str]) -> list[list[str]]:
    """Two-column layout."""
    return [buttons[i : i + 2] for i in range(0, len(buttons), 2)]


def keyboard_texts(markup: dict | None) -> list[str]:
    """All button texts of a reply keyboard (for tests / dispatch checks)."""
    out: list[str] = []
    for row in (markup or {}).get("keyboard") or []:
        for b in row:
            out.append(b.get("text") if isinstance(b, dict) else str(b))
    return out


# ---------------------------------------------------------------------------
# Main menu
# ---------------------------------------------------------------------------
BTN_TANK = FILE_TYPES["tank_consumption"]["button"]  # «📥 موجودی روزانه سایت»
BTN_SITE_STOCK = BTN_TANK
BTN_TR_MENU = "🧾 گزارش تاندیش"
BTN_MATERIAL_REQUEST = "🛒 درخواست مواد"
BTN_WAREHOUSE_RETURN = "↩️ برگشت به انبار"
BTN_ANALYTICS = "📊 گزارش‌ها"
BTN_MAIN_GOAL = "پیش بینی مواد بر حسب تناژ تولید"
BTN_MG_MENU = BTN_MAIN_GOAL
BTN_UPLOAD_MENU = "📤 ورود فایل‌ها"
BTN_BOT_SETTINGS = "⚙️ تنظیمات"
BTN_HELP = "❓ راهنما"

# ---------------------------------------------------------------------------
# 📤 ورود فایل‌ها + 📦 منبع اصلی
# ---------------------------------------------------------------------------
BTN_WAREHOUSE_STOCK = "📥 به‌روزرسانی موجودی انبار"
BTN_MONTHLY = "📥 مصرف ماهیانه اقلام"
# v1.7.23: multi-file / multi-year monthly upload — finish the batch and get the summary
BTN_MONTHLY_BATCH_DONE = "✅ پایان آپلود مصرف ماهیانه"
BTN_SEQUENCE_REPORT = "📤 گزارش جامع تاندیش در سکوئنس"
# v1.7.22: the manual «📝 آمار تولید» entry was removed (production comes from the three per-section
# monthly consumption files' PRODUCT row). The label stays only so an old cached keyboard button
# gets a clear explanation instead of silence.
BTN_PRODUCTION_STATS = "📝 آمار تولید"
BTN_MAIN_SOURCE_FILE = "📦 منبع اصلی"
BTN_INV_MENU = BTN_MAIN_SOURCE_FILE
BTN_FULL_REPLACE = "📦 جایگزینی کامل منبع اصلی"
BTN_FULL_REPLACE_CONFIRM = "✅ تأیید جایگزینی کامل"
BTN_INV_UPLOAD = BTN_FULL_REPLACE
BTN_INV = BTN_FULL_REPLACE
BTN_INV_DOWNLOAD = "📄 دانلود اکسل منبع اصلی"
BTN_INV_ADD_RECORD = "➕ افزودن رکورد"
BTN_INV_EDIT_RECORD = "✏️ ویرایش رکورد"
BTN_INV_ADD_CATEGORY = "➕ افزودن کد دسته"
BTN_INV_LIST_CATEGORIES = "📋 کدهای دسته"
BTN_CANCEL_PENDING = BTN_CANCEL
BTN_FILE_GUIDE = "❓ راهنمای تهیهٔ فایل"

# ---------------------------------------------------------------------------
# 📊 گزارش‌ها
# ---------------------------------------------------------------------------
BTN_DAILY = "📈 مصرف روزانه مواد"
BTN_COMPREHENSIVE = "📊 گزارش جامع"
BTN_GENERATE = BTN_COMPREHENSIVE
BTN_ANALYTICS_PDF = BTN_COMPREHENSIVE
BTN_PERIOD = "📅 گزارش مصرف بازه‌ای"
BTN_REMAINING = "⚠️ پوشش کوتاه‌مدت موجودی سایت"
BTN_CRITICAL_ITEMS = "🚨 اقلام بحرانی (نیاز ۳/۶ ماه)"
BTN_N_TUNDISH = "🧮 نیاز مواد برای N تاندیش"
BTN_SURPLUS = "📦 گزارش مواد مازاد"
BTN_INBOUND = "📄 گزارش اقلام ورودی به انبار"
BTN_MONTHLY_SUMMARY = "📄 دریافت خلاصه مصرف ماهیانه"
# v1.5.0: گزارش موجودی انبار (mode → segment → format) + one-format delivery of every report
BTN_STOCK_REPORT = "📦 گزارش موجودی انبار"
BTN_STOCK_TODAY = "📅 گزارش روز"
BTN_STOCK_MONTH_END = "🗓 موجودی پایان ماه گذشته"
BTN_SEG_CONTRACTOR = "👷 اقلام پیمانکار"
BTN_SEG_COMPANY = "🏭 اقلام شرکت"
BTN_SEG_BOTH = "🔀 هر دو"
BTN_OUT_PDF = "📄 خروجی PDF"
BTN_OUT_XLSX = "📊 خروجی اکسل"
BTN_CRITICAL_COUNTS = "📝 ثبت تعداد تاندیش ماهانه"
BTN_CRITICAL_REPORT = "📄 تولید گزارش اقلام بحرانی"
BTN_CRITICAL_ARCHIVE = "🗂 گزارش‌های تأییدشده اقلام بحرانی"
# v1.7.23: all settings of the «سیستم پایش انبار» method (counts, days, rates, types …)
BTN_CRITICAL_PAYESH_SETTINGS = "⚙️ تنظیمات اقلام بحرانی (روش پایش)"

# section step (مصرف روزانه / گزارش جامع / مصرف بازه‌ای) + N-tundish
BTN_SEC_ALL = "همه بخش‌ها"
BTN_SEC_SLAB = "اسلب"
BTN_SEC_BLOOM = "بلوم"
BTN_SEC_BILLET = "بیلت"
SECTION_STEP_BUTTONS = {
    BTN_SEC_ALL: None,
    BTN_SEC_SLAB: "slab",
    BTN_SEC_BLOOM: "bloom",
    BTN_SEC_BILLET: "billet",
}
BTN_NT_WITH = "🔧 با نوسازی"
BTN_NT_WITHOUT = "🩹 بدون نوسازی"

# Month/year range presets (primary UX for time-based reports; «ماه جاری» first)
BTN_MY_CURRENT = "ماه جاری"
BTN_MY_3 = "۳ ماه اخیر"
BTN_MY_YTD = "از ابتدای سال"
BTN_MY_CUSTOM = "بازه سفارشی ماه"
BTN_MY_DAY_ADV = "بازه روزانه (پیشرفته)"
BTN_MY_TYPED = "ورود دستی بازه"
BTN_RANGE_TODAY = "امروز"
BTN_RANGE_7 = "۷ روز"
BTN_RANGE_30 = "۳۰ روز"
BTN_RANGE_CUSTOM = "بازه سفارشی"

# ---------------------------------------------------------------------------
# 🎯 هدف اصلی
# ---------------------------------------------------------------------------
BTN_MG_INPUTS = "📥 ثبت ورودی ماه"
BTN_MG_REPORT_REQ = "📊 درخواست گزارش از سابقه"
BTN_MG_HISTORY = "🗂 ماه‌های ذخیره‌شده"
BTN_MG_DELETE = "🗑 حذف یک ماه از سابقه"
BTN_MG_SCN_TARGET = "🎯 سناریو ۱: تناژ هدف"
BTN_MG_SCN_FORECAST = "🔮 سناریو ۲: پیش‌بینی ماه‌های آینده"
BTN_MG_RECENT = "📜 آخرین گزارش‌های هدف اصلی"
BTN_MG_BULK = "📦 آپلود گروهی"
BTN_MG_BULK_DONE = "✅ پایان آپلود گروهی"
BTN_MG_BULK_STOP = "✖️ توقف آپلود گروهی (ماه‌های ذخیره‌شده می‌مانند)"
BTN_MG_INPUT_PROD_XLSX = "📤 آپلود اکسل آمار تولید"
BTN_MG_INPUT_BILLET = "📤 اکسل مصرف تاندیش بیلت"
BTN_MG_INPUT_BLOOM = "📤 اکسل مصرف تاندیش بلوم"
BTN_MG_INPUT_SLAB = "📤 اکسل مصرف تاندیش اسلب"
BTN_MG_CANCEL = BTN_CANCEL
BTN_MG_BACK = BTN_BACK  # kept name; nav handles «one level up»
BTN_MG_ADD_SECTION = "➕ افزودن بخش دیگر"
BTN_MG_COMPUTE = "✅ محاسبه سناریو"
BTN_MG_SEC_BILLET = "بیلت"
BTN_MG_SEC_BLOOM = "بلوم"
BTN_MG_SEC_SLAB = "اسلب"
BTN_MG_SEC_TOTAL = "کل (همه بخش‌ها)"
MG_SECTION_BUTTONS = {
    BTN_MG_SEC_BILLET: "billet",
    BTN_MG_SEC_BLOOM: "bloom",
    BTN_MG_SEC_SLAB: "slab",
    BTN_MG_SEC_TOTAL: "total",
}
BTN_MG_P1 = "۱ ماه"
BTN_MG_P3 = "۳ ماه"
BTN_MG_P6 = "۶ ماه"
BTN_MG_P12 = "۱۲ ماه"
BTN_MG_SKIP_TARGET = "⏭ بدون تناژ هدف"
BTN_MG_RANGE_3 = "۳ ماه اخیر (۹۰ روز)"
BTN_MG_RANGE_6 = "۶ ماه اخیر (۱۸۰ روز)"
BTN_MG_RANGE_12 = "یک سال اخیر (۳۶۵ روز)"
BTN_MG_RANGE_CUSTOM = "بازه ورودی کاربر"
# legacy labels (old keyboards still on users' screens)
MG_RANGE_LEGACY = {"۳ ماهه": 3, "۶ ماهه": 6, "یکساله": 12}
BTN_MG_CONFIRM_PARTIAL = "✅ ادامه با دادهٔ موجود"

# ---------------------------------------------------------------------------
# ⚙️ تنظیمات (owner/manager)
# ---------------------------------------------------------------------------
BTN_USERS = "👥 کاربران"
BTN_USER_ACTIVITY = "📋 فعالیت کاربران"
BTN_ROLE_PERMS = "🔐 دسترسی نقش‌ها"
BTN_TR_SETTINGS = "🧾 اقلام فرم گزارش تاندیش"
BTN_SET_REMINDERS = "🔔 یادآورها"
BTN_SET_STOCK_GROUP = "📣 گروه گزارش موجودی"
BTN_ASSISTANT = "🤖 دستیار هوشمند صوتی"
BTN_ASSISTANT_ON = "✅ فعال‌سازی دستیار"
BTN_ASSISTANT_OFF = "⏸ غیرفعال‌سازی دستیار"
BTN_ASSISTANT_STATUS = "📋 وضعیت فعلی دستیار"
BTN_ASK_ASSISTANT = "🤖 از دستیار بپرس"
CB_ASK_ASSISTANT = "asst|ask"
BTN_ASSISTANT_MISFIRE = "❌ منظورم این نبود"
BTN_ASSISTANT_REPHRASE_ON = "✍️ بازنویسی روان پاسخ: روشن"
BTN_ASSISTANT_REPHRASE_OFF = "✍️ بازنویسی روان پاسخ: خاموش"

# «🤖 از دستیار بپرس» appears in the main menu only while the owner has enabled the
# assistant. The bot registers a DB-backed provider (cached a few seconds, so a web
# toggle shows up too); ``set_assistant_menu`` refreshes the cache immediately.
_ASSISTANT_MENU: dict = {"on": False, "provider": None, "at": 0.0}
_ASSISTANT_TTL = 15.0


def set_assistant_provider(provider) -> None:
    _ASSISTANT_MENU["provider"] = provider
    _ASSISTANT_MENU["at"] = 0.0


def set_assistant_menu(on: bool) -> None:
    import time

    _ASSISTANT_MENU["on"] = bool(on)
    _ASSISTANT_MENU["at"] = time.monotonic()


def assistant_menu_on() -> bool:
    import time

    prov = _ASSISTANT_MENU["provider"]
    if prov is not None and time.monotonic() - _ASSISTANT_MENU["at"] > _ASSISTANT_TTL:
        try:
            _ASSISTANT_MENU["on"] = bool(prov())
        except Exception:  # noqa: BLE001
            pass
        _ASSISTANT_MENU["at"] = time.monotonic()
    return _ASSISTANT_MENU["on"]
BTN_APPEARANCE = "🎨 ظاهر"
BTN_SET_INVITE = "📝 متن دعوت‌نامه کاربران"
BTN_SET_WELCOME = "👋 پیام خوشامدگویی"
BTN_SET_LOGO = "🖼 لوگوی ربات"
BTN_SET_LETTERHEAD = "📄 سربرگ PDF"
BTN_SETTINGS_UPLOAD_LETTERHEAD = "📤 آپلود سربرگ PDF"
BTN_SETTINGS_CLEAR_LETTERHEAD = "🗑 حذف سربرگ"
BTN_SETTINGS_CLEAR_STOCK_GROUP = "🗑 حذف گروه گزارش موجودی"
BTN_SETTINGS_VIEW = "👁 مشاهده"
BTN_SETTINGS_EDIT_TEXT = "✏️ ویرایش متن"
BTN_SETTINGS_SET_IMAGE = "🖼 تنظیم تصویر"
BTN_SETTINGS_CLEAR_IMAGE = "🗑 حذف تصویر"
BTN_BACK_BOT_SETTINGS = BTN_BACK

BTN_USERS_ADD = "➕ اضافه کردن کاربر"
BTN_USERS_EDIT = "✏️ اصلاح نقش کاربر"
BTN_USERS_DELETE = "🗑 حذف کاربر"
BTN_USERS_LIST = "📋 لیست کاربران"
BTN_BACK_USERS = BTN_BACK
BTN_INVITE_CONFIRM = "✅ تأیید ساخت لینک"
BTN_INVITE_CANCEL = BTN_CANCEL
BTN_INVITE_ENTER = "ورود به ربات"
# v1.7.1 — PDFs sent to invitees (👥 کاربران, owner/manager)
BTN_USERS_ROLE_GUIDES = "📄 راهنمای نقش"
BTN_USERS_INTRO_DOC = "📘 معرفی ربات"
BTN_GDOC_SEND = "👁 دریافت فایل فعلی"
BTN_GDOC_UPLOAD = "📤 آپلود فایل PDF"
BTN_GDOC_RESTORE = "↺ بازگشت به فایل پیش‌فرض"
BTN_ROLE_GUIDE_PREFIX = "📄 راهنمای "


def role_guide_button(role: str) -> str:
    """«📄 راهنمای تکنسین» … one reply button per role (all roles in config.ROLES)."""
    from config import ROLES

    return BTN_ROLE_GUIDE_PREFIX + ROLES.get(role, role)


def role_guide_button_to_role(text: str) -> str | None:
    from config import ROLES

    for r in ROLES:
        if text == role_guide_button(r):
            return r
    return None

BTN_ROLE_OWNER = "مالک"
BTN_ROLE_MANAGER = "مدیر"
BTN_ROLE_OFFICER = "کاردان مسئول"
BTN_ROLE_TECH = "تکنسین"
BTN_ROLE_SHIFT = "👷 مسئول شیفت"
BTN_ROLE_CONTRACTOR = "نماینده پیمانکار"
ROLE_BUTTON_TO_KEY = {
    BTN_ROLE_OWNER: "owner",
    BTN_ROLE_MANAGER: "manager",
    BTN_ROLE_OFFICER: "responsible_officer",
    BTN_ROLE_TECH: "technician",
    BTN_ROLE_SHIFT: "shift_supervisor",
    "مسئول شیفت": "shift_supervisor",
    BTN_ROLE_CONTRACTOR: "contractor_rep",
}

# 👷 نماینده پیمانکار (owner/manager; bot + web /settings/contractor-rep)
BTN_CONTRACTOR_REP = "👷 نماینده پیمانکار"
BTN_CR_ENABLE = "✅ فعال‌سازی ارسال"
BTN_CR_DISABLE = "⏸ غیرفعال‌سازی ارسال"
BTN_CR_IDS = "👤 شناسه‌های نماینده"
BTN_CR_DAYS = "📅 روزهای ارسال"
BTN_CR_TIME = "🕐 ساعت ارسال"
BTN_CR_REPORTS = "📄 نوع گزارش‌ها"
BTN_CR_FORMATS = "📁 قالب خروجی"
BTN_CR_SEND_NOW = "📨 ارسال آزمایشی همین حالا"
BTN_CR_BACK = "⬅️ بازگشت به نماینده پیمانکار"
CR_CHECK_ON = "✅ "
CR_CHECK_OFF = "⬜ "

# یادآور گزارش‌های الزامی
BTN_RM_STATUS = "👁 وضعیت یادآور"
BTN_RM_ENABLE = "✅ فعال‌سازی یادآور"
BTN_RM_DISABLE = "⏸ غیرفعال‌سازی یادآور"
BTN_RM_ROLES = "👥 نقش‌های دریافت‌کننده"
BTN_RM_USERS = "👤 کاربران دریافت‌کننده"
BTN_RM_SCHEDULE = "📅 زمان‌بندی یادآور"
BTN_RM_SEND_NOW = "📨 ارسال یادآور همین حالا"
BTN_RM_BACK = "⬅️ بازگشت به یادآور"
RM_CHECK_ON = "✅ "
RM_CHECK_OFF = "⬜ "

# ---------------------------------------------------------------------------
# موجودی روزانه سایت
# ---------------------------------------------------------------------------
BTN_SITE_SLAB = SITE_STOCK_GROUPS["slab"]
BTN_SITE_BLOOM = SITE_STOCK_GROUPS["bloom"]
BTN_SITE_BILLET = SITE_STOCK_GROUPS["billet"]
BTN_SITE_SKIP = "⏭ رد کردن این قلم"
BTN_SITE_CANCEL = BTN_CANCEL  # inline (callback ss|x) + reply; routed by on_cancel
BTN_SITE_CONFIRM = "تأیید و ثبت"
BTN_BACK_SITE = "⬅️ بازگشت به گروه‌های سایت"
SITE_GROUP_BUTTONS = {
    BTN_SITE_SLAB: "slab",
    BTN_SITE_BLOOM: "bloom",
    BTN_SITE_BILLET: "billet",
}

# ---------------------------------------------------------------------------
# درخواست مواد / برگشت به انبار
# ---------------------------------------------------------------------------
BTN_MR_CONFIRM_ALL = "✅ تأیید همه"
BTN_MR_EDIT = "✏️ اصلاح"
BTN_MR_DRAFT = "📄 پیش‌نویس PDF/اکسل"
BTN_MR_CANCEL = BTN_CANCEL
BTN_MR_BACK_REVIEW = "⬅️ بازگشت به بررسی"
BTN_MR_HISTORY = "📜 تاریخچه درخواست‌ها"
BTN_MR_DAYS_DEFAULT = "۱ روز (پیش‌فرض)"

# ---------------------------------------------------------------------------
# Legacy names kept so older imports keep working (values = new labels)
# ---------------------------------------------------------------------------
BTN_BACK_MAIN = BTN_HOME
BTN_BACK_PREV = BTN_BACK
BTN_BACK_ANALYTICS = BTN_BACK
BTN_BACK_UPLOAD = BTN_BACK
BTN_BACK_CRITICAL = BTN_BACK
BTN_BACK_INV_EDIT = BTN_BACK
BTN_INBOUND_LEGACY = "📥 گزارش ورودی به انبار"
BTN_INV_EDIT = "✏️ ویرایش منبع اصلی"

# Renamed labels → current label (old keyboards still on clients / typed text)
LEGACY_ALIASES: dict[str, str] = {
    # main menu
    "🧾 گزارش تاندیش بعد از ریخته‌گری": BTN_TR_MENU,
    "📊 گزارش‌ها / تحلیل تاندیش": BTN_ANALYTICS,
    "🎯 هدف اصلی": BTN_MAIN_GOAL,
    "🎯 گزارش هدف اصلی": BTN_MAIN_GOAL,
    "📤 آپلود فایل": BTN_UPLOAD_MENU,
    "⚙️ تنظیمات ربات": BTN_BOT_SETTINGS,
    "🔄 شروع مجدد": BTN_HOME,
    # nav
    "⬅️ بازگشت به منوی اصلی": BTN_HOME,
    "بازگشت به منوی اصلی": BTN_HOME,
    "بازگشت به منو": BTN_HOME,
    "⬅️ بازگشت به منوی قبل": BTN_BACK,
    "⬅️ بازگشت به تحلیل": BTN_ANALYTICS,
    "⬅️ بازگشت به آپلود فایل": BTN_UPLOAD_MENU,
    "⬅️ بازگشت به تنظیمات ربات": BTN_BOT_SETTINGS,
    "⬅️ بازگشت به اقلام بحرانی": BTN_CRITICAL_ITEMS,
    "⬅️ بازگشت به هدف اصلی": BTN_MAIN_GOAL,
    "⬅️ بازگشت به ویرایش منبع اصلی": BTN_MAIN_SOURCE_FILE,
    "⬅️ بازگشت به گزارش تاندیش": BTN_TR_MENU,
    "⬅️ بازگشت به تنظیمات گزارش تاندیش": BTN_TR_SETTINGS,
    # cancels → one «✖️ انصراف»
    "✖️ انصراف از آپلود": BTN_CANCEL,
    "انصراف از آپلود": BTN_CANCEL,
    "✖️ انصراف از گزارش هدف اصلی": BTN_CANCEL,
    "✖️ انصراف از گزارش تاندیش": BTN_CANCEL,
    "انصراف": BTN_CANCEL,
    "✖️ انصراف از ورود موجودی": BTN_CANCEL,
    "راهنما": BTN_HELP,
    # files
    "📥 موجودی انبار": BTN_WAREHOUSE_STOCK,
    "📦 موجودی انبار": BTN_WAREHOUSE_STOCK,
    "📥 موجودی محصولات": BTN_WAREHOUSE_STOCK,
    "📥 مواد مصرفی": BTN_WAREHOUSE_STOCK,
    "📦 مواد مصرفی": BTN_WAREHOUSE_STOCK,
    "مواد مصرفی": BTN_WAREHOUSE_STOCK,
    FILE_TYPES["monthly_consumption"]["button"]: BTN_MONTHLY,  # «📥 مصرف ماهیانه مواد»
    "📥 مصرف ماهانه مواد": BTN_MONTHLY,
    FILE_TYPES["monthly_consumption"]["label_fa"]: BTN_MONTHLY,
    "📦 فایل منبع اصلی": BTN_MAIN_SOURCE_FILE,
    "✏️ ویرایش منبع اصلی": BTN_MAIN_SOURCE_FILE,
    "📥 ورود فایل اکسل منبع اصلی": BTN_FULL_REPLACE,
    FILE_TYPES["product_inventory"]["button"]: BTN_FULL_REPLACE,  # «📥 منبع اصلی»
    FILE_TYPES["product_inventory"]["label_fa"]: BTN_FULL_REPLACE,
    "📥 ورود فایل اکسل": BTN_FULL_REPLACE,
    "📥 دانلود فایل منبع اصلی (اکسل)": BTN_INV_DOWNLOAD,
    "➕ اضافه کردن رکورد": BTN_INV_ADD_RECORD,
    "➕ اضافه کردن کد دسته بندی": BTN_INV_ADD_CATEGORY,
    "📋 لیست کدهای دسته بندی": BTN_INV_LIST_CATEGORIES,
    # reports
    "📊 گزارش کلی مواد": BTN_COMPREHENSIVE,
    "📄 PDF کامل تحلیل": BTN_COMPREHENSIVE,
    "⚠️ موجودی و مواد بحرانی": BTN_REMAINING,
    "🚨 اقلام بحرانی": BTN_CRITICAL_ITEMS,
    "📥 گزارش اقلام ورودی به انبار": BTN_INBOUND,
    BTN_INBOUND_LEGACY: BTN_INBOUND,
    "📥 دریافت خلاصه مصرف ماهیانه": BTN_MONTHLY_SUMMARY,
    "📋 گزارش فعالیت کاربران": BTN_USER_ACTIVITY,
    # main goal
    "📥 ثبت ورودی (عکس تولید / اکسل تاندیش)": BTN_MG_INPUTS,
    "📦 آپلود گروهی چند ماه (تشخیص خودکار)": BTN_MG_BULK,
    "📄 آپلود اکسل آمار تولید": BTN_MG_INPUT_PROD_XLSX,
    "📸 عکس‌های آمار تولید": BTN_PRODUCTION_STATS,
    "📸 آپلود عکس آمار تولید": BTN_PRODUCTION_STATS,
    "✏️ اصلاح دستی تولید": BTN_PRODUCTION_STATS,
    "📥 مصرف ماهیانه": BTN_MONTHLY,  # before 1405/07/20
    # settings
    "⚙️ تنظیمات گزارش تاندیش": BTN_TR_SETTINGS,
    "🔔 یادآور گزارش‌های الزامی": BTN_SET_REMINDERS,
    "📣 گروه گزارش موجودی روزانه": BTN_SET_STOCK_GROUP,
    "📄 آپلود سربرگ PDF": BTN_SETTINGS_UPLOAD_LETTERHEAD,
}

_N_TUNDISH_HINT = (
    f"برای نیاز مواد از «{BTN_ANALYTICS}» ← «{BTN_N_TUNDISH}» "
    f"یا «{BTN_MAIN_GOAL}» ← «{BTN_MG_SCN_FORECAST}» استفاده کنید."
)
_CATALOG_HINT = (
    "این منو حذف شد: اقلام سایت/درخواست مواد پس از هر تغییر منبع اصلی خودکار همگام می‌شوند "
    "و لیست موجودی روزانه هر بخش از منبع اصلی ساخته می‌شود."
)
_FILTER_HINT = (
    "فیلتر نوع تاندیش حذف شد؛ گزارش‌های «مصرف روزانه»، «گزارش جامع» و «مصرف بازه‌ای» "
    "خودشان مرحلهٔ اختیاری «بخش: همه/اسلب/بلوم/بیلت» دارند."
)
# Removed features → hint (button stays answerable for old keyboards)
REMOVED_HINTS: dict[str, str] = {
    "🔮 پیش‌بینی نیاز تاندیش": "«🔮 پیش‌بینی نیاز تاندیش» حذف شد.\n" + _N_TUNDISH_HINT,
    "🛒 پیشنهاد درخواست مواد": (
        "«🛒 پیشنهاد درخواست مواد» حذف شد. در «🛒 درخواست مواد» پس از ساخت لیست، "
        f"دکمهٔ «{BTN_MR_DRAFT}» همان پیش‌نویس را بدون ثبت می‌دهد."
    ),
    "📤 آپلود ۴ فایل یک ماه": (
        f"این دکمه حذف شد. از «{BTN_MAIN_GOAL}» ← «{BTN_MG_INPUTS}» فایل‌ها را تکی "
        f"یا با «{BTN_MG_BULK}» بفرستید."
    ),
    "📤 آپلود چهار فایل هدف اصلی": (
        f"این دکمه حذف شد. از «{BTN_MAIN_GOAL}» ← «{BTN_MG_INPUTS}» فایل‌ها را تکی "
        f"یا با «{BTN_MG_BULK}» بفرستید."
    ),
    "🔎 فیلتر نوع تاندیش": _FILTER_HINT,
    "همه تاندیش‌ها": _FILTER_HINT,
    TUNDISH_TYPES["slab"]: _FILTER_HINT,
    TUNDISH_TYPES["bloom"]: _FILTER_HINT,
    TUNDISH_TYPES["billet"]: _FILTER_HINT,
    "⚙️ تنظیمات اقلام سایت / تخصیص به گروه": _CATALOG_HINT,
    "📋 لیست اقلام و تخصیص‌ها": _CATALOG_HINT,
    "📭 اقلام بدون گروه": _CATALOG_HINT,
    "🔄 همگام‌سازی از منبع اصلی": _CATALOG_HINT,
    "تخصیص به اسلب": _CATALOG_HINT,
    "تخصیص به بلوم": _CATALOG_HINT,
    "تخصیص به بیلت": _CATALOG_HINT,
    "حذف تخصیص": _CATALOG_HINT,
    "⬅️ بازگشت به تنظیمات اقلام": _CATALOG_HINT,
    "🤖 دستیار هوشمند": "دستیار هوشمند از ربات حذف شد.",
    "پایان گفتگو": "دستیار هوشمند از ربات حذف شد.",
    "📋 وضعیت فایل‌ها": "وضعیت فایل‌ها با دستور /status نمایش داده می‌شود.",
}


def canonical(text: str | None) -> str:
    """Map an old/renamed label to the current one (unknown text unchanged)."""
    s = (text or "").strip()
    return LEGACY_ALIASES.get(s, s)


# Reply/nav labels that must NOT be parsed as quantities / codes / record fields
SITE_STOCK_RESERVED_TEXTS = frozenset(
    {
        BTN_SITE_STOCK,
        BTN_SITE_SKIP,
        BTN_SITE_CANCEL,
        BTN_SITE_CONFIRM,
        BTN_BACK_SITE,
        BTN_BACK,
        BTN_HOME,
        BTN_CANCEL,
        *SITE_GROUP_BUTTONS.keys(),
    }
)
PENDING_CANCEL_TEXTS = frozenset({BTN_CANCEL, "✖️ انصراف از آپلود", "انصراف از آپلود"})
PENDING_INPUT_RESERVED_TEXTS = frozenset(
    {
        BTN_CANCEL,
        BTN_HELP,
        BTN_HOME,
        BTN_BACK,
        BTN_FILE_GUIDE,
        *PENDING_CANCEL_TEXTS,
        *LEGACY_ALIASES.keys(),
        "راهنما",
    }
)


def normalize_pending_text(text: str | None) -> str:
    """Strip so prompt-quoted labels (leading space) match keyboard buttons."""
    return (text or "").strip()


def is_pending_cancel_text(text: str | None) -> bool:
    return canonical(normalize_pending_text(text)) == BTN_CANCEL


def is_pending_reserved_text(text: str | None) -> bool:
    t = normalize_pending_text(text)
    return t in PENDING_INPUT_RESERVED_TEXTS or canonical(t) in PENDING_INPUT_RESERVED_TEXTS


def button_to_file_type(text: str) -> str | None:
    """Upload buttons that select a file slot (after ``canonical``).

    «📦 جایگزینی کامل منبع اصلی» is NOT mapped: it goes through a warning +
    confirm step first (handlers.on_full_replace_*).
    """
    t = canonical(text)
    return {
        BTN_WAREHOUSE_STOCK: "product_inventory",
        BTN_MONTHLY: "monthly_consumption",
    }.get(t)


# ---------------------------------------------------------------------------
# Keyboards
# ---------------------------------------------------------------------------
def _role(user) -> str | None:
    if isinstance(user, dict):
        return user.get("role")
    if isinstance(user, str):
        return user
    if user is True:
        return "manager"
    if user is False:
        return "responsible_officer"
    return None


def _u(user) -> dict:
    """Normalise legacy role/bool arguments to a user-like dict for ``perm.can``."""
    if isinstance(user, dict):
        return user
    role = _role(user)
    return {"role": role, "active": 1} if role else {}


def main_menu(user: dict | str | bool | None = None) -> dict:
    """Two-column main menu filtered by permissions (technician: stock + tundish report)."""
    u = _u(user)
    rows: list[list[str]] = []
    for pair in (
        [(perm.SITE_STOCK, BTN_SITE_STOCK), (perm.TUNDISH_REPORT, BTN_TR_MENU)],
        [(perm.MATERIAL_REQUEST, BTN_MATERIAL_REQUEST), (perm.WAREHOUSE_RETURN, BTN_WAREHOUSE_RETURN)],
        [(perm.REPORTS, BTN_ANALYTICS)],
        [((perm.FILE_INPUTS, perm.MAIN_SOURCE_EDIT), BTN_UPLOAD_MENU)],
        [(perm.SETTINGS, BTN_BOT_SETTINGS)],
    ):
        row = [
            label for feat, label in pair
            if (perm.can_any(u, feat) if isinstance(feat, tuple) else perm.can(u, feat))
        ]
        if row:
            rows.append(row)
    # «❓ راهنما» shares the settings row when it exists
    if rows and rows[-1] == [BTN_BOT_SETTINGS]:
        rows[-1].append(BTN_HELP)
    else:
        rows.append([BTN_HELP])
    return _kb(rows, "main", nav=False)


def upload_files_menu(user: dict | None = None) -> dict:
    """«📤 ورود فایل‌ها»: چهار فایل اصلی + منبع اصلی."""
    rows: list[list[str]] = []
    if user is None or perm.can(user, perm.FILE_INPUTS):
        rows.append([BTN_WAREHOUSE_STOCK, BTN_MONTHLY])
        rows.append([BTN_SEQUENCE_REPORT])
    if user is None or perm.can_any(user, (perm.FILE_INPUTS, perm.MAIN_SOURCE_EDIT)):
        rows.append([BTN_MAIN_SOURCE_FILE])
    return _kb(rows, "files")


file_entry_menu = upload_files_menu


BTN_MS_PENDING = "📝 درخواست‌های در انتظار تأیید"
BTN_MS_COMPLETE = "🆕 تکمیل رکوردهای جدید"
BTN_RATES_IMPORT = "📥 ورود نرخ‌های مصرف"
BTN_RATE_LOSS_OK = "⚠️ تأیید پاک شدن نرخ‌ها"
CB_RATES_PREFIX = "ri|"


def rates_review_inline() -> dict:
    """Review of «📥 ورود نرخ‌های مصرف»: keep conflicts (default) / overwrite / cancel."""
    return BaleClient.inline_keyboard([
        [{"text": "✅ ذخیره (مغایرت‌ها: حفظ مقدار فعلی)", "callback_data": f"{CB_RATES_PREFIX}keep"}],
        [{"text": "♻️ ذخیره با جایگزینی مغایرت‌ها", "callback_data": f"{CB_RATES_PREFIX}over"}],
        [{"text": "❌ انصراف", "callback_data": f"{CB_RATES_PREFIX}x"}],
    ])


def rates_hint_inline(user: dict | None = None) -> dict | None:
    """Under «نرخ ندارد» messages (N تاندیش / اقلام بحرانی): import rates + download منبع اصلی."""
    row = []
    if user is None or perm.can(user, perm.MAIN_SOURCE_EDIT):
        row.append({"text": BTN_RATES_IMPORT, "callback_data": f"{CB_RATES_PREFIX}start"})
    if user is None or perm.can_any(user, (perm.FILE_INPUTS, perm.MAIN_SOURCE_EDIT)):
        row.append({"text": "📄 دانلود منبع اصلی", "callback_data": f"{CB_RATES_PREFIX}dl"})
    return BaleClient.inline_keyboard([row]) if row else None


def rate_loss_menu() -> dict:
    return _kb([[BTN_RATE_LOSS_OK]], "main_source")


def main_source_file_menu(user: dict | None = None) -> dict:
    """«📦 منبع اصلی»: full replace / download / record + code edits.

    Edit buttons need MAIN_SOURCE_EDIT; download + code list need file inputs or edit.
    """
    if user is None or perm.can(user, perm.MAIN_SOURCE_EDIT):
        rows = [
            [BTN_FULL_REPLACE, BTN_INV_DOWNLOAD],
            [BTN_INV_ADD_RECORD, BTN_INV_EDIT_RECORD],
            [BTN_INV_ADD_CATEGORY, BTN_INV_LIST_CATEGORIES],
        ]
        tail = [BTN_RATES_IMPORT]
        if user is not None and user.get("role") in perm.ADMINS:
            tail.append(BTN_MS_PENDING)
        rows.append(tail)
        rows.append([BTN_MS_COMPLETE])
    else:
        rows = [[BTN_INV_DOWNLOAD, BTN_INV_LIST_CATEGORIES]]
    return _kb(rows, "main_source")


inventory_menu = main_source_file_menu
inventory_edit_menu = main_source_file_menu


def full_replace_confirm_menu() -> dict:
    return _kb([[BTN_FULL_REPLACE_CONFIRM], [BTN_CANCEL]], "flow")


def monthly_batch_menu() -> dict:
    """While collecting «مصرف ماهیانه» files: finish (summary) / cancel / file guide."""
    return _kb([[BTN_MONTHLY_BATCH_DONE], [BTN_CANCEL, BTN_FILE_GUIDE], [BTN_HELP]], "flow")


def cancel_pending_menu(*, guide: bool = False, nav: bool = True) -> dict:
    """While waiting for a file / typed value: cancel (+ file guide when relevant).

    Always carries the standard «⬅️ بازگشت / 🏠 منوی اصلی» row (``nav=False`` to omit).
    """
    rows = [[BTN_CANCEL]]
    if guide:
        rows[0].append(BTN_FILE_GUIDE)
    rows.append([BTN_HELP])
    return _kb(rows, "flow", nav=nav)


def analytics_menu(user: dict | None = None) -> dict:
    """«📊 گزارش‌ها» (two-column, each report permission-checked)."""
    u = user
    items = [
        (perm.REPORT_DAILY, BTN_DAILY),
        (perm.REPORT_PERIOD, BTN_PERIOD),
        (perm.REPORT_COMPREHENSIVE, BTN_COMPREHENSIVE),
        (perm.REPORT_SHORT_COVER, BTN_REMAINING),
        (perm.REPORT_CRITICAL, BTN_CRITICAL_ITEMS),
        (perm.REPORT_N_TUNDISH, BTN_N_TUNDISH),
        (perm.REPORT_SURPLUS, BTN_SURPLUS),
        (perm.REPORT_INBOUND, BTN_INBOUND),
        (perm.REPORT_MONTHLY_SUMMARY, BTN_MONTHLY_SUMMARY),
        (perm.REPORT_STOCK, BTN_STOCK_REPORT),
        (perm.MAIN_GOAL, BTN_MAIN_GOAL),
    ]
    labels = [lbl for feat, lbl in items if u is None or perm.can(u, feat)]
    return _kb(_pairs(labels), "reports")


def inbound_history_menu(labels: list[str] | None = None) -> dict:
    return _kb([[lbl] for lbl in (labels or [])], "inbound_history")


def critical_items_menu() -> dict:
    # The archive label is long, so it stays a full-width row.
    return _kb([[BTN_CRITICAL_COUNTS, BTN_CRITICAL_REPORT], [BTN_CRITICAL_PAYESH_SETTINGS],
                [BTN_CRITICAL_ARCHIVE]], "critical")


def critical_counts_entry_menu() -> dict:
    """Number entry of «📝 ثبت تعداد تاندیش ماهانه»: cancel + nav only (no repeated menu)."""
    return _kb([[BTN_CANCEL]], "flow")


# draft → notes → تأیید (services.critical_report_archive)
CB_CRITICAL_DRAFT_PREFIX = "crd|"


def critical_draft_inline_keyboard(report_id: int, has_notes: bool = False) -> dict:
    rid = int(report_id)
    rows = [
        [{"text": "✍️ ویرایش توضیحات" if has_notes else "✍️ نوشتن توضیحات",
          "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}notes|{rid}"}],
        [{"text": "✅ تأیید و ذخیره" if has_notes else "✅ تأیید بدون توضیحات",
          "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}ok|{rid}"}],
    ]
    if has_notes:
        rows.append([{"text": "🧹 حذف توضیحات", "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}clr|{rid}"}])
    rows.append([{"text": "🗑 لغو پیش‌نویس", "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}del|{rid}"}])
    return BaleClient.inline_keyboard(rows)


def critical_archive_inline_keyboard(approved: list[dict], drafts: list[dict]) -> dict:
    rows = [
        [{"text": f"📝 ادامهٔ پیش‌نویس #{d['id']} — {d['report_date']} — {d['reno_label']}",
          "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}open|{int(d['id'])}"}]
        for d in drafts
    ] + [
        [{"text": f"📥 #{r['id']} — {r['report_date']} — {r['reno_label']}",
          "callback_data": f"{CB_CRITICAL_DRAFT_PREFIX}get|{int(r['id'])}"}]
        for r in approved
    ]
    return BaleClient.inline_keyboard(rows)


BTN_CRITICAL_RENO_WITH = "با نوسازی"
BTN_CRITICAL_RENO_WITHOUT = "بدون نوسازی"
CB_CRITICAL_RENO_PREFIX = "ci|reno|"


BTN_CRITICAL_PAYESH = "روش پایش انبار"


def critical_reno_inline_keyboard() -> dict:
    return BaleClient.inline_keyboard(
        [
            [{"text": f"📊 {BTN_CRITICAL_PAYESH} (پیشنهادی)", "callback_data": f"{CB_CRITICAL_RENO_PREFIX}payesh"}],
            [
                {"text": f"🔧 {BTN_CRITICAL_RENO_WITH}", "callback_data": f"{CB_CRITICAL_RENO_PREFIX}with"},
                {"text": f"🩹 {BTN_CRITICAL_RENO_WITHOUT}", "callback_data": f"{CB_CRITICAL_RENO_PREFIX}without"},
            ]
        ]
    )


# v1.7.23 «⚙️ تنظیمات اقلام بحرانی (روش پایش)» — inline actions
CB_PAYESH_PREFIX = "pay|"


def payesh_settings_inline_keyboard(counts_mode_label: str = "") -> dict:
    p = CB_PAYESH_PREFIX
    return BaleClient.inline_keyboard([
        [{"text": "📝 تعداد تاندیش هر بخش", "callback_data": f"{p}counts"},
         {"text": "🔁 منبع تعداد تاندیش", "callback_data": f"{p}mode"}],
        [{"text": "📆 تعداد روز دورهٔ شمارش", "callback_data": f"{p}span"}],
        [{"text": "🏠 دورهٔ نیاز اقلام داخلی", "callback_data": f"{p}reqd"},
         {"text": "🌍 دورهٔ نیاز اقلام خارجی", "callback_data": f"{p}reqf"}],
        [{"text": "🔢 نرخ مصرف اقلام", "callback_data": f"{p}rates"},
         {"text": "🏷 نوع قلم (داخلی/خارجی)", "callback_data": f"{p}type"}],
        [{"text": "⛔ فعال/غیرفعال کردن قلم", "callback_data": f"{p}excl"}],
        [{"text": "♻️ بازگشت به پیش‌فرض پایش", "callback_data": f"{p}reset"}],
        [{"text": "📄 تولید گزارش به روش پایش", "callback_data": f"{p}run"}],
    ])


def payesh_reset_confirm_keyboard() -> dict:
    p = CB_PAYESH_PREFIX
    return BaleClient.inline_keyboard([[{"text": "✅ بله، پیش‌فرض شود", "callback_data": f"{p}reset_ok"},
                                        {"text": "✖️ خیر", "callback_data": f"{p}show"}]])


def payesh_counts_mode_keyboard() -> dict:
    p = CB_PAYESH_PREFIX
    return BaleClient.inline_keyboard([
        [{"text": "آخرین ثبت دستی تعداد تاندیش", "callback_data": f"{p}cm_latest"}],
        [{"text": "ثبت امروز یا میانگین لاگ توالی ۳ ماه", "callback_data": f"{p}cm_log"}],
    ])


# v1.7.20 «📄 خلاصه مصرف ماهیانه»: ۱ بیلت ۲ بلوم ۳ اسلب ۴ مجموع بخش‌ها
BTN_MSUM_BILLET = "۱ بیلت"
BTN_MSUM_BLOOM = "۲ بلوم"
BTN_MSUM_SLAB = "۳ اسلب"
BTN_MSUM_ALL = "۴ مجموع بخش‌ها"


def monthly_section_menu() -> dict:
    return _kb([[BTN_MSUM_BILLET, BTN_MSUM_BLOOM], [BTN_MSUM_SLAB, BTN_MSUM_ALL], [BTN_CANCEL]], "flow")


def section_step_menu() -> dict:
    """Optional step «بخش: همه/اسلب/بلوم/بیلت»."""
    return _kb([[BTN_SEC_SLAB, BTN_SEC_BLOOM], [BTN_SEC_BILLET, BTN_SEC_ALL], [BTN_CANCEL]], "flow")


def n_tundish_section_menu() -> dict:
    return _kb([[BTN_SEC_SLAB, BTN_SEC_BLOOM], [BTN_SEC_BILLET], [BTN_CANCEL]], "flow")


def n_tundish_count_menu() -> dict:
    return _kb([["۱", "۲"], ["۳", "۴"], ["۵", "۶"], ["۸", "۱۰"], [BTN_CANCEL]], "flow")


BTN_EDIT_KEEP = "⏭ بدون تغییر"


def edit_field_menu() -> dict:
    """v1.7.0 «✏️ ویرایش رکورد»: one field at a time — keep previous value / cancel."""
    return _kb([[BTN_EDIT_KEEP], [BTN_CANCEL]], "flow")


def output_format_menu() -> dict:
    """v1.5.0: «خروجی PDF» / «خروجی اکسل» before any report file is sent."""
    return _kb([[BTN_OUT_PDF, BTN_OUT_XLSX], [BTN_CANCEL]], "flow")


def stock_report_mode_menu() -> dict:
    return _kb([[BTN_STOCK_TODAY, BTN_STOCK_MONTH_END], [BTN_CANCEL]], "flow")


def stock_report_segment_menu() -> dict:
    return _kb([[BTN_SEG_CONTRACTOR, BTN_SEG_COMPANY], [BTN_SEG_BOTH], [BTN_CANCEL]], "flow")


def n_tundish_mode_menu() -> dict:
    return _kb([[BTN_NT_WITH, BTN_NT_WITHOUT], [BTN_CANCEL]], "flow")


def main_goal_menu() -> dict:
    return _kb(
        [
            [BTN_MG_INPUTS, BTN_MG_REPORT_REQ],
            [BTN_MG_SCN_TARGET, BTN_MG_SCN_FORECAST],
            [BTN_MG_HISTORY, BTN_MG_RECENT],
        ],
        "main_goal",
    )


def main_goal_inputs_menu() -> dict:
    """ورودی‌های هدف اصلی — فایل‌ها از بخش ورود فایل‌ها آپلود می‌شوند."""
    return _kb(
        [[BTN_MG_BULK], [BTN_FILE_GUIDE]],
        "mg_inputs",
    )


def main_goal_range_menu() -> dict:
    return _kb(
        [[BTN_MG_RANGE_3, BTN_MG_RANGE_6], [BTN_MG_RANGE_12, BTN_MG_RANGE_CUSTOM], [BTN_CANCEL]],
        "flow",
    )


CB_MG_PICK_PREFIX = "mgpk|"


def main_goal_month_picker_inline(year: int, selected: list, states: list, *, max_year: int) -> dict:
    """Inline Jalali month picker for historical reports: ✅ selected, 🔒 future (rejected)."""
    from bot.jalali import PERSIAN_MONTH_NAMES

    fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    sel = {(int(y), int(m)) for y, m in selected}
    btns = []
    for m, st in states:
        name = PERSIAN_MONTH_NAMES.get(m, str(m))
        if st == "future":
            btns.append({"text": f"🔒 {name}", "callback_data": f"{CB_MG_PICK_PREFIX}l|{year}|{m}"})
            continue
        mark = "✅ " if (year, m) in sel else ""
        suffix = " (جاری)" if st == "current" else ""
        btns.append({"text": f"{mark}{name}{suffix}", "callback_data": f"{CB_MG_PICK_PREFIX}t|{year}|{m}"})
    rows = [btns[i:i + 3] for i in range(0, 12, 3)]
    nav = [{"text": f"◀ {str(year - 1).translate(fa)}", "callback_data": f"{CB_MG_PICK_PREFIX}y|{year - 1}"}]
    if year < max_year:
        nav.append({"text": f"{str(year + 1).translate(fa)} ▶", "callback_data": f"{CB_MG_PICK_PREFIX}y|{year + 1}"})
    rows.append(nav)
    rows.append([
        {"text": f"📊 ساخت گزارش ({str(len(sel)).translate(fa)} ماه)", "callback_data": f"{CB_MG_PICK_PREFIX}go"},
        {"text": "🧹 پاک کردن", "callback_data": f"{CB_MG_PICK_PREFIX}c"},
    ])
    return BaleClient.inline_keyboard(rows)


def main_goal_partial_confirm_menu() -> dict:
    return _kb([[BTN_MG_CONFIRM_PARTIAL], [BTN_CANCEL]], "flow")


def main_goal_upload_menu() -> dict:
    """While waiting for one main-goal file (photo / Excel)."""
    return _kb([[BTN_CANCEL, BTN_FILE_GUIDE], [BTN_HELP]], "flow")


def main_goal_bulk_menu() -> dict:
    return _kb([[BTN_MG_BULK_DONE], [BTN_MG_BULK_STOP], [BTN_FILE_GUIDE]], "flow")


def main_goal_history_menu(*, can_delete: bool = False) -> dict:
    rows = [[BTN_MG_DELETE]] if can_delete else []
    return _kb(rows, "mg_history")


def main_goal_period_menu() -> dict:
    return _kb([[BTN_MG_P1, BTN_MG_P3], [BTN_MG_P6, BTN_MG_P12], [BTN_CANCEL]], "flow")


def main_goal_section_menu() -> dict:
    return _kb(
        [[BTN_MG_SEC_BILLET, BTN_MG_SEC_BLOOM], [BTN_MG_SEC_SLAB, BTN_MG_SEC_TOTAL], [BTN_CANCEL]],
        "flow",
    )


# v1.7.2 — free-text «برای ده تن تولید شمش بیلت چقدر مواد لازم است»: clarifying
# buttons are complete questions («۱۰ تن شمش بیلت»), so pressing one is the same as
# typing it (services.target_tonnage_question parses it; no button state needed).
def target_tonnage_section_menu(tons_label: str) -> dict:
    """Missing product: «<tons> تن شمش بیلت / بلوم / اسلب»."""
    labels = [f"{tons_label} تن شمش {fa}" for fa in ("بیلت", "بلوم", "اسلب")]
    return _kb([labels[:2], labels[2:]], "flow")


def target_tonnage_tons_menu(section_fa: str) -> dict:
    """Missing tonnage: quick picks (any typed number also works)."""
    picks = [f"{t} تن شمش {section_fa}" for t in ("۱۰", "۱۰۰", "۱٬۰۰۰", "۱۰٬۰۰۰")]
    return _kb([picks[:2], picks[2:]], "flow")


def target_tonnage_examples_menu() -> dict:
    """Nothing usable: one example per product."""
    labels = [f"۱۰ تن شمش {fa}" for fa in ("بیلت", "بلوم", "اسلب")]
    return _kb([labels[:2], labels[2:]], "flow")


def main_goal_targets_confirm_menu() -> dict:
    return _kb([[BTN_MG_COMPUTE], [BTN_MG_ADD_SECTION], [BTN_CANCEL]], "flow")


def main_goal_horizon_menu() -> dict:
    return _kb([[BTN_MG_P3, BTN_MG_P6], [BTN_MG_P12], [BTN_CANCEL]], "flow")


def main_goal_cancel_menu() -> dict:
    return _kb([[BTN_CANCEL]], "flow")


def main_goal_target_menu() -> dict:
    return _kb([[BTN_MG_SKIP_TARGET], [BTN_CANCEL]], "flow")


def date_range_menu() -> dict:
    return _kb([[BTN_RANGE_TODAY, BTN_RANGE_7], [BTN_RANGE_30, BTN_RANGE_CUSTOM]], "flow")


def month_year_range_menu(*, include_day_advanced: bool = False) -> dict:
    """Month/year presets — «ماه جاری» is the first/default button."""
    rows = [
        [BTN_MY_CURRENT],
        [BTN_MY_3, BTN_MY_YTD],
        [BTN_MY_CUSTOM, BTN_MY_TYPED],
    ]
    if include_day_advanced:
        rows.append([BTN_MY_DAY_ADV])
    return _kb(rows, "flow")


def year_picker_menu(years: list[int]) -> dict:
    labels = [str(y) for y in years]
    return _kb(_pairs(labels), "flow")


def month_picker_menu() -> dict:
    from bot.jalali import PERSIAN_MONTH_NAMES

    names = [PERSIAN_MONTH_NAMES[i] for i in range(1, 13)]
    return _kb(_pairs(names), "flow")


def material_request_days_menu() -> dict:
    return _kb([[BTN_MR_DAYS_DEFAULT], [BTN_MR_HISTORY], [BTN_CANCEL]], "material_request")


def material_request_review_menu(*, draft: bool = True) -> dict:
    """Proposal review (درخواست مواد / برگشت به انبار) + standard «⬅️ بازگشت / 🏠 منوی اصلی»."""
    rows = [[BTN_MR_CONFIRM_ALL, BTN_MR_EDIT]]
    if draft:
        rows.append([BTN_MR_DRAFT])
    rows.append([BTN_CANCEL])
    return _kb(rows, "flow", nav=True)


def material_request_edit_menu() -> dict:
    return _kb([[BTN_MR_BACK_REVIEW], [BTN_CANCEL]], "flow")


def warehouse_return_review_menu() -> dict:
    return material_request_review_menu(draft=False)


def warehouse_return_edit_menu() -> dict:
    return material_request_edit_menu()


def site_stock_menu() -> dict:
    return _kb([[BTN_SITE_SLAB, BTN_SITE_BLOOM], [BTN_SITE_BILLET]], "site_stock")


def site_stock_entry_menu() -> dict:
    return _kb([[BTN_SITE_SKIP], [BTN_SITE_CANCEL], [BTN_BACK_SITE]], "flow")


def bot_settings_menu(user: dict | None = None) -> dict:
    """«⚙️ تنظیمات» (owner/manager). دستیار فقط برای مالک."""
    items = [
        (perm.USERS, BTN_USERS),
        (perm.USERS, BTN_CONTRACTOR_REP),
        (perm.USER_ACTIVITY, BTN_USER_ACTIVITY),
        (perm.ROLE_PERMISSIONS, BTN_ROLE_PERMS),
        (perm.TUNDISH_REPORT_SETTINGS, BTN_TR_SETTINGS),
        (perm.REMINDERS, BTN_SET_REMINDERS),
        (perm.STOCK_GROUP, BTN_SET_STOCK_GROUP),
        (perm.APPEARANCE, BTN_APPEARANCE),
        (perm.BACKUP, BTN_BACKUP),
    ]
    labels = [lbl for feat, lbl in items if user is None or perm.can(user, feat)]
    # دستیار هوشمند فقط برای مالک
    if perm.is_owner(user):
        labels.append(BTN_ASSISTANT)
    # درباره: مالک و مدیر. دکمه‌های به‌روزرسانی فقط در صفحهٔ درباره و فقط برای مالک.
    if user is None or (user.get("role") in ("owner", "manager")):
        labels.append(BTN_ABOUT)
    return _kb(_pairs(labels), "settings")


BTN_ABOUT = "ℹ️ درباره و به‌روزرسانی"
BTN_UPDATE = "⬆️ به‌روزرسانی روی سرور"
BTN_UPDATE_CHECK = "🔄 بررسی به‌روزرسانی"
# Old confirm label; canonical() sends it to BTN_UPDATE (install).
BTN_UPDATE_CONFIRM = "✅ تأیید و نصب به‌روزرسانی"
BTN_UPDATE_WAIT = "⏳ به‌روزرسانی در جریان است"
CB_UPDATE_PREFIX = "upd|"
CB_UPDATE_CHECK = "upd|check"
CB_UPDATE_APPLY = "upd|apply"
CB_UPDATE_CONFIRM = "upd|confirm"


LEGACY_ALIASES.update({
    "🔄 بررسی نسخهٔ جدید": BTN_UPDATE_CHECK,
    "⬆️ به‌روزرسانی": BTN_UPDATE,
    BTN_UPDATE_CONFIRM: BTN_UPDATE,
})


def update_menu(available: bool = True) -> dict:
    """Owner About keyboard: check first; install only when a newer release is known."""
    rows = [[BTN_UPDATE] if available else [], [BTN_UPDATE_CHECK]]
    return _kb(rows, "update")


def update_wait_menu() -> dict:
    """The only reply button while an install is running. No nav, no assistant."""
    markup = BaleClient.reply_keyboard([[BTN_UPDATE_WAIT]])
    markup["_menu"] = "update_wait"
    return markup



BTN_BACKUP = "💾 بک‌آپ"
BTN_BACKUP_CREATE = "💾 ساخت بک‌آپ کامل"
BTN_BACKUP_LIST = "📋 لیست بک‌آپ‌ها"
BTN_BACKUP_RESTORE = "♻️ بازگردانی از بک‌آپ"
CB_BACKUP_PREFIX = "bk|"


def backup_menu(user: dict | None = None) -> dict:
    rows = [[BTN_BACKUP_CREATE, BTN_BACKUP_LIST]]
    if perm.is_owner(user):
        rows.append([BTN_BACKUP_RESTORE])
    return _kb(rows, "backup")


def assistant_settings_menu() -> dict:
    """فقط مالک: فعال/غیرفعال و بازنویسی روان پاسخ دستیار."""
    return _kb(
        [
            [BTN_ASSISTANT_ON, BTN_ASSISTANT_OFF],
            [BTN_ASSISTANT_REPHRASE_ON, BTN_ASSISTANT_REPHRASE_OFF],
            [BTN_ASSISTANT_STATUS],
        ],
        "assistant",
    )


def assistant_answer_menu(buttons: list[str] | None = None, *, misfire: bool = False) -> dict:
    """Answer keyboard: suggested follow-ups (item choices / report buttons), «❌ منظورم این نبود» + nav."""
    rows = _pairs(list(dict.fromkeys(b for b in (buttons or []) if b)))
    if misfire:
        rows.append([BTN_ASSISTANT_MISFIRE])
    return _kb(rows, "assistant_ask")

def appearance_menu() -> dict:
    """«🎨 ظاهر»: invite / welcome / logo / letterhead."""
    return _kb([[BTN_SET_INVITE, BTN_SET_WELCOME], [BTN_SET_LOGO, BTN_SET_LETTERHEAD]], "appearance")


def bot_settings_letterhead_menu() -> dict:
    return _kb(
        [[BTN_SETTINGS_VIEW], [BTN_SETTINGS_UPLOAD_LETTERHEAD, BTN_SETTINGS_CLEAR_LETTERHEAD]],
        "letterhead",
    )


def bot_settings_stock_group_menu() -> dict:
    return _kb([[BTN_SETTINGS_VIEW, BTN_SETTINGS_CLEAR_STOCK_GROUP]], "stock_group")


def bot_settings_item_menu(*, include_text: bool = True) -> dict:
    rows: list[list[str]] = [[BTN_SETTINGS_VIEW] + ([BTN_SETTINGS_EDIT_TEXT] if include_text else [])]
    rows.append([BTN_SETTINGS_SET_IMAGE, BTN_SETTINGS_CLEAR_IMAGE])
    return _kb(rows, "appearance_item")


def users_menu() -> dict:
    return _kb(
        [
            [BTN_USERS_ADD, BTN_USERS_EDIT],
            [BTN_USERS_DELETE, BTN_USERS_LIST],
            [BTN_CONTRACTOR_REP],
            [BTN_USERS_ROLE_GUIDES, BTN_USERS_INTRO_DOC],
        ],
        "users",
    )


def guide_roles_menu() -> dict:
    """«📄 راهنمای نقش»: one button per role → that role's guide PDF."""
    from config import ROLES

    return _kb(_pairs([role_guide_button(r) for r in ROLES]), "guide_roles")


def guide_doc_menu(target: str = "intro") -> dict:
    """One document (intro or a role guide): view / upload PDF / restore packaged default."""
    return _kb(
        [[BTN_GDOC_SEND], [BTN_GDOC_UPLOAD, BTN_GDOC_RESTORE]],
        "intro_doc" if target == "intro" else "role_guide",
    )


def invite_confirm_menu() -> dict:
    return _kb([[BTN_INVITE_CONFIRM], [BTN_CANCEL]], "flow")


def role_menu(include_owner: bool = False) -> dict:
    rows: list[list[str]] = []
    if include_owner:
        rows.append([BTN_ROLE_OWNER])
    rows.extend([
        [BTN_ROLE_MANAGER, BTN_ROLE_OFFICER],
        [BTN_ROLE_TECH, BTN_ROLE_SHIFT],
        [BTN_ROLE_CONTRACTOR],
    ])
    return _kb(rows, "flow")


def contractor_rep_menu(enabled: bool) -> dict:
    return _kb(
        [
            [BTN_CR_DISABLE if enabled else BTN_CR_ENABLE],
            [BTN_CR_IDS, BTN_CR_DAYS],
            [BTN_CR_TIME, BTN_CR_REPORTS],
            [BTN_CR_FORMATS, BTN_CR_SEND_NOW],
        ],
        "contractor_rep",
    )


def contractor_rep_back_menu() -> dict:
    return _kb([[BTN_CR_BACK]], "contractor_rep")


def contractor_rep_weekday_menu(selected: list[int] | set[int]) -> dict:
    from services.contractor_rep import WEEKDAY_FA

    sel = {int(x) for x in selected}
    rows: list[list[str]] = []
    pair: list[str] = []
    for i, name in enumerate(WEEKDAY_FA):
        mark = CR_CHECK_ON if i in sel else CR_CHECK_OFF
        pair.append(mark + name)
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([BTN_CR_BACK])
    return _kb(rows, "contractor_rep")


def contractor_rep_report_menu(selected: list[str] | set[str]) -> dict:
    from services.contractor_rep import REPORT_KEYS, REPORT_LABEL_FA

    sel = set(selected)
    rows = []
    for key in REPORT_KEYS:
        mark = CR_CHECK_ON if key in sel else CR_CHECK_OFF
        rows.append([mark + REPORT_LABEL_FA[key]])
    rows.append([BTN_CR_BACK])
    return _kb(rows, "contractor_rep")


def contractor_rep_format_menu(selected: list[str] | set[str]) -> dict:
    from services.contractor_rep import FORMATS, FORMAT_LABEL_FA

    sel = set(selected)
    row = []
    for key in FORMATS:
        mark = CR_CHECK_ON if key in sel else CR_CHECK_OFF
        row.append(mark + FORMAT_LABEL_FA[key])
    return _kb([row, [BTN_CR_BACK]], "contractor_rep")


def strip_assistant(markup: dict | None) -> dict | None:
    """Drop «🤖 از دستیار بپرس» (used for نماینده پیمانکار)."""
    if not isinstance(markup, dict):
        return markup
    rows = markup.get("keyboard") or markup.get("reply_markup", {}).get("keyboard")
    # BaleClient.reply_keyboard shape: {"keyboard": [[{text: ...}, ...], ...], ...}
    key = "keyboard" if "keyboard" in markup else None
    if key is None:
        return markup
    cleaned = []
    for row in markup[key] or []:
        nr = [cell for cell in row if (cell.get("text") if isinstance(cell, dict) else cell) != BTN_ASK_ASSISTANT]
        if nr:
            cleaned.append(nr)
    out = dict(markup)
    out[key] = cleaned
    return out


def reminder_settings_menu(enabled: bool) -> dict:
    return _kb(
        [
            [BTN_RM_STATUS, BTN_RM_DISABLE if enabled else BTN_RM_ENABLE],
            [BTN_RM_ROLES, BTN_RM_USERS],
            [BTN_RM_SCHEDULE, BTN_RM_SEND_NOW],
        ],
        "reminders",
    )


def reminder_roles_menu(selected: list[str] | set[str]) -> dict:
    from config import ROLES

    sel = set(selected or [])
    rows = [[(RM_CHECK_ON if key in sel else RM_CHECK_OFF) + label] for key, label in ROLES.items()]
    rows.append([BTN_RM_BACK, BTN_HOME])
    return _kb(rows, "flow")


def reminder_back_menu() -> dict:
    return _kb([[BTN_RM_BACK, BTN_HOME]], "flow")


def invite_url_button(url: str) -> dict:
    return BaleClient.inline_url_keyboard(BTN_INVITE_ENTER, url)


_BTN_TEXT_LIMIT = 60
_QTY_PLACEHOLDER = "…"

def item_display_name(item: dict | None = None, *, name_desc: str | None = None, item_id: str | None = None) -> str:
    """شرح کالا without leading catalog id (e.g. ``378…L - شرح`` → ``شرح``)."""
    if item:
        name_desc = item.get("name_desc") if name_desc is None else name_desc
        item_id = item.get("id") if item_id is None else item_id
    s = (name_desc or "").strip()
    iid = (item_id or "").strip()
    if not s:
        return iid or "—"
    if iid and s.startswith(iid):
        rest = s[len(iid):].lstrip(" \t-–—:")
        if rest:
            return rest.strip()
    # Generic leading code + separator
    import re
    m = re.match(r"^[A-Za-z0-9._]+\s*[-–—:]\s*(.+)$", s)
    if m:
        return m.group(1).strip() or s
    return s




def _truncate_btn(text: str, limit: int = _BTN_TEXT_LIMIT) -> str:
    s = (text or "").strip() or "—"
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)] + "…"


def site_stock_inline_keyboard(
    items: list[dict],
    values: dict | None = None,
    *,
    group_key: str,
) -> dict:
    """One full-width button per item: «نام قلم — مقدار» (tap = enter/edit qty),
    plus confirm/cancel. Full width so names/quantities are not cut on phones.

    ``callback_data`` is compact: ``ss|{group}|{idx}|q`` / ``ss|ok`` / ``ss|x``.
    """
    values = values or {}
    group = (group_key or "").strip().lower()
    rows: list[list[dict[str, str]]] = []
    for idx, it in enumerate(items):
        iid = it.get("id")
        qty = values.get(iid) if iid is not None else None
        if qty is None:
            qty_label = "وارد نشده"
        else:
            try:
                qty_label = f"{float(qty):,.2f}".rstrip("0").rstrip(".")
            except (TypeError, ValueError):
                qty_label = str(qty)
            qty_label = "✅ " + _truncate_btn(qty_label, 16)
        name = _truncate_btn(item_display_name(it), _BTN_TEXT_LIMIT - len(qty_label) - 6)
        rows.append([{"text": f"{idx + 1}. {name} — {qty_label}", "callback_data": f"ss|{group}|{idx}|q"}])
    rows.append([{"text": f"✅ {BTN_SITE_CONFIRM}", "callback_data": "ss|ok"}])
    rows.append([{"text": BTN_SITE_CANCEL, "callback_data": "ss|x"}])
    return BaleClient.inline_keyboard(rows)



# ---------------------------------------------------------------------------
# 🧾 گزارش تاندیش (all roles enter; settings only under ⚙️ تنظیمات)
# ---------------------------------------------------------------------------
BTN_TR_SECTION = {
    "slab": "🧾 گزارش تاندیش اسلب",
    "bloom": "🧾 گزارش تاندیش بلوم",
    "billet": "🧾 گزارش تاندیش بیلت",
}
TR_SECTION_BUTTONS = {v: k for k, v in BTN_TR_SECTION.items()}
BTN_TR_RECENT = "📜 آخرین گزارش‌های تاندیش"
BTN_TR_BACK = BTN_BACK
BTN_TR_MODE_STEP = "✍️ ورود مرحله‌ای"
BTN_TR_MODE_TEXT = "📋 ورود سریع از متن"
BTN_TR_SKIP = "⏭ رد کردن (اختیاری)"
BTN_TR_PREV = "↩️ مرحله قبل"
BTN_TR_CANCEL = BTN_CANCEL
BTN_TR_CONFIRM = "✅ تأیید و ثبت گزارش"
BTN_TR_EDIT = "✏️ اصلاح یک مورد"

BTN_TRS_SECTION = {
    "slab": "⚙️ اقلام گزارش اسلب",
    "bloom": "⚙️ اقلام گزارش بلوم",
    "billet": "⚙️ اقلام گزارش بیلت",
}
TRS_SECTION_BUTTONS = {v: k for k, v in BTN_TRS_SECTION.items()}
BTN_TRS_ADD = "➕ افزودن قلم گزارش"
BTN_TRS_EDIT = "✏️ ویرایش قلم گزارش"
BTN_TRS_DELETE = "🗑 حذف قلم گزارش"
BTN_TRS_LINES = "🏭 خطوط / ماشین‌ها"
BTN_TRS_BACK = BTN_BACK
BTN_TRS_BACK_SECTION = "⬅️ بازگشت به اقلام بخش"
BTN_TRS_E_LABEL = "✏️ تغییر برچسب"
BTN_TRS_E_TYPE = "🔤 تغییر نوع"
BTN_TRS_E_OPTIONS = "📋 تغییر گزینه‌ها"
BTN_TRS_E_REQUIRED = "❗ اجباری / اختیاری"
BTN_TRS_E_ORDER = "🔢 تغییر ترتیب"
BTN_TRS_DELETE_CONFIRM = "🗑 تأیید حذف قلم"
BTN_TRS_TYPE_CHOICE = "انتخابی"
BTN_TRS_TYPE_NUMBER = "عددی"
BTN_TRS_TYPE_TEXT = "متنی"
BTN_TRS_REQUIRED = "اجباری"
BTN_TRS_OPTIONAL = "اختیاری"


def tundish_report_menu(user: dict | None = None) -> dict:
    """Three sections + recent (settings live under ⚙️ تنظیمات only)."""
    return _kb(
        [[BTN_TR_SECTION["slab"], BTN_TR_SECTION["bloom"]], [BTN_TR_SECTION["billet"], BTN_TR_RECENT]],
        "tundish_report",
    )


def tundish_report_mode_menu() -> dict:
    return _kb([[BTN_TR_MODE_STEP, BTN_TR_MODE_TEXT], [BTN_CANCEL]], "flow")


def tundish_report_step_menu(options: list[str] | None = None, *, optional: bool = False, can_prev: bool = True) -> dict:
    rows: list[list[str]] = []
    opts = [_truncate_btn(o) for o in (options or [])]
    row: list[str] = []
    for o in opts:
        if len(o) > 18:
            if row:
                rows.append(row)
                row = []
            rows.append([o])
            continue
        row.append(o)
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    if optional:
        rows.append([BTN_TR_SKIP])
    rows.append([BTN_TR_PREV, BTN_CANCEL] if can_prev else [BTN_CANCEL])
    return _kb(rows, "flow")


def tundish_report_confirm_menu() -> dict:
    return _kb([[BTN_TR_CONFIRM, BTN_TR_EDIT], [BTN_CANCEL]], "flow")


def tundish_report_settings_menu() -> dict:
    return _kb(
        [[BTN_TRS_SECTION["slab"], BTN_TRS_SECTION["bloom"]], [BTN_TRS_SECTION["billet"]]],
        "tr_settings",
    )


def tundish_report_section_settings_menu() -> dict:
    return _kb([[BTN_TRS_ADD, BTN_TRS_LINES], [BTN_TRS_EDIT, BTN_TRS_DELETE]], "tr_section_settings")


def tundish_report_item_edit_menu() -> dict:
    return _kb(
        [[BTN_TRS_E_LABEL, BTN_TRS_E_TYPE], [BTN_TRS_E_OPTIONS, BTN_TRS_E_REQUIRED],
         [BTN_TRS_E_ORDER], [BTN_TRS_BACK_SECTION]],
        "flow",
    )


def tundish_report_type_menu() -> dict:
    return _kb(
        [[BTN_TRS_TYPE_CHOICE, BTN_TRS_TYPE_NUMBER], [BTN_TRS_TYPE_TEXT], [BTN_TRS_BACK_SECTION]],
        "flow",
    )


def tundish_report_required_menu() -> dict:
    return _kb([[BTN_TRS_REQUIRED, BTN_TRS_OPTIONAL], [BTN_TRS_BACK_SECTION]], "flow")


def tundish_report_back_section_menu() -> dict:
    return _kb([[BTN_TRS_BACK_SECTION]], "flow")


def tundish_report_delete_confirm_menu() -> dict:
    return _kb([[BTN_TRS_DELETE_CONFIRM], [BTN_TRS_BACK_SECTION]], "flow")


# Every keyboard builder (menu-walk smoke iterates these)
ALL_KEYBOARD_BUILDERS = (
    "main_menu", "upload_files_menu", "main_source_file_menu", "full_replace_confirm_menu",
    "cancel_pending_menu", "analytics_menu", "critical_items_menu", "section_step_menu",
    "n_tundish_section_menu", "n_tundish_count_menu", "n_tundish_mode_menu", "main_goal_menu",
    "main_goal_inputs_menu", "main_goal_range_menu", "main_goal_partial_confirm_menu",
    "main_goal_upload_menu", "main_goal_bulk_menu", "main_goal_history_menu", "main_goal_period_menu",
    "main_goal_section_menu", "main_goal_targets_confirm_menu", "main_goal_horizon_menu",
    "main_goal_cancel_menu", "main_goal_target_menu", "date_range_menu", "month_year_range_menu",
    "year_picker_menu", "month_picker_menu", "material_request_days_menu",
    "material_request_review_menu", "material_request_edit_menu", "warehouse_return_review_menu",
    "site_stock_menu", "site_stock_entry_menu", "bot_settings_menu", "appearance_menu",
    "bot_settings_letterhead_menu", "bot_settings_stock_group_menu", "bot_settings_item_menu",
    "users_menu", "guide_roles_menu", "guide_doc_menu", "invite_confirm_menu", "role_menu", "reminder_settings_menu",
    "contractor_rep_menu", "contractor_rep_back_menu",
    "reminder_roles_menu", "reminder_back_menu", "tundish_report_menu", "tundish_report_mode_menu",
    "tundish_report_step_menu", "tundish_report_confirm_menu", "tundish_report_settings_menu",
    "tundish_report_section_settings_menu", "tundish_report_item_edit_menu", "tundish_report_type_menu",
    "tundish_report_required_menu", "tundish_report_back_section_menu",
    "tundish_report_delete_confirm_menu", "inbound_history_menu",
)


# ---------------------------------------------------------------------------
# 🔐 دسترسی نقش‌ها (phase 2 item 18)
# ---------------------------------------------------------------------------
CB_ROLE_PERM_PREFIX = "rp|"
RP_RESET = "__reset__"
RP_ON = "✅ "
RP_OFF = "⬜ "
BTN_RP_ROLE_PREFIX = "🔐 "  # «🔐 مدیر» … one reply button per editable role


def role_perm_button(role: str) -> str:
    from config import ROLES

    return BTN_RP_ROLE_PREFIX + ROLES.get(role, role)


def role_perm_button_to_role(text: str) -> str | None:
    from services import permissions as _perm

    for r in _perm.EDITABLE_ROLES:
        if text == role_perm_button(r):
            return r
    return None


def role_perms_role_menu() -> dict:
    from services import permissions as _perm

    btns = [role_perm_button(r) for r in _perm.EDITABLE_ROLES]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    return _kb(rows, "role_perms")


def role_perms_inline(role: str, rows: list[dict]) -> dict:
    """Inline checklist: one button per feature (tap = toggle) + reset to defaults."""
    kb_rows = [
        [{
            "text": (RP_ON if r["allowed"] else RP_OFF) + r["label"] + ("" if r["allowed"] == r["default"] else " •"),
            "callback_data": f"{CB_ROLE_PERM_PREFIX}{role}|{r['feature']}",
        }]
        for r in rows
    ]
    kb_rows.append([{"text": "↺ بازگشت به پیش‌فرض", "callback_data": f"{CB_ROLE_PERM_PREFIX}{role}|{RP_RESET}"}])
    return BaleClient.inline_keyboard(kb_rows)


def _roles() -> tuple[str, ...]:
    from config import ROLES

    return tuple(ROLES)


def _button_features() -> dict[str, tuple[str, ...]]:
    P = perm
    m: dict[str, tuple[str, ...]] = {
        BTN_SITE_STOCK: (P.SITE_STOCK,),
        BTN_TR_MENU: (P.TUNDISH_REPORT,),
        BTN_MATERIAL_REQUEST: (P.MATERIAL_REQUEST,),
        BTN_WAREHOUSE_RETURN: (P.WAREHOUSE_RETURN,),
        BTN_ANALYTICS: P.REPORT_FEATURES,
        BTN_MAIN_GOAL: (P.MAIN_GOAL,),
        BTN_UPLOAD_MENU: (P.FILE_INPUTS, P.MAIN_SOURCE_EDIT),
        BTN_BOT_SETTINGS: P.SETTINGS_FEATURES,
        BTN_DAILY: (P.REPORT_DAILY,),
        BTN_PERIOD: (P.REPORT_PERIOD,),
        BTN_COMPREHENSIVE: (P.REPORT_COMPREHENSIVE,),
        BTN_REMAINING: (P.REPORT_SHORT_COVER,),
        BTN_CRITICAL_ITEMS: (P.REPORT_CRITICAL,),
        BTN_CRITICAL_ARCHIVE: (P.REPORT_CRITICAL,),
        BTN_N_TUNDISH: (P.REPORT_N_TUNDISH,),
        BTN_SURPLUS: (P.REPORT_SURPLUS,),
        BTN_INBOUND: (P.REPORT_INBOUND,),
        BTN_MONTHLY_SUMMARY: (P.REPORT_MONTHLY_SUMMARY,),
        BTN_STOCK_REPORT: (P.REPORT_STOCK,),
        BTN_WAREHOUSE_STOCK: (P.FILE_INPUTS,),
        BTN_MONTHLY: (P.FILE_INPUTS,),
        BTN_SEQUENCE_REPORT: (P.FILE_INPUTS,),
        BTN_PRODUCTION_STATS: (P.FILE_INPUTS, P.MAIN_GOAL),
        BTN_MAIN_SOURCE_FILE: (P.FILE_INPUTS, P.MAIN_SOURCE_EDIT),
        BTN_INV_DOWNLOAD: (P.FILE_INPUTS, P.MAIN_SOURCE_EDIT),
        BTN_INV_LIST_CATEGORIES: (P.FILE_INPUTS, P.MAIN_SOURCE_EDIT),
        BTN_FULL_REPLACE: (P.MAIN_SOURCE_EDIT,),
        BTN_INV_ADD_RECORD: (P.MAIN_SOURCE_EDIT,),
        BTN_MS_PENDING: (P.MAIN_SOURCE_EDIT,),
        BTN_MS_COMPLETE: (P.MAIN_SOURCE_EDIT,),
        BTN_RATES_IMPORT: (P.MAIN_SOURCE_EDIT,),
        BTN_RATE_LOSS_OK: (P.MAIN_SOURCE_EDIT,),
        BTN_INV_EDIT_RECORD: (P.MAIN_SOURCE_EDIT,),
        BTN_INV_ADD_CATEGORY: (P.MAIN_SOURCE_EDIT,),
        BTN_USERS: (P.USERS,),
        BTN_CONTRACTOR_REP: (P.USERS,),
        BTN_CR_ENABLE: (P.USERS,),
        BTN_CR_DISABLE: (P.USERS,),
        BTN_CR_IDS: (P.USERS,),
        BTN_CR_DAYS: (P.USERS,),
        BTN_CR_TIME: (P.USERS,),
        BTN_CR_REPORTS: (P.USERS,),
        BTN_CR_FORMATS: (P.USERS,),
        BTN_CR_SEND_NOW: (P.USERS,),
        BTN_CR_BACK: (P.USERS,),
        BTN_USERS_ADD: (P.USERS,),
        BTN_USERS_EDIT: (P.USERS,),
        BTN_USERS_DELETE: (P.USERS,),
        BTN_USERS_LIST: (P.USERS,),
        BTN_USERS_ROLE_GUIDES: (P.USERS,),
        BTN_USERS_INTRO_DOC: (P.USERS,),
        BTN_GDOC_SEND: (P.USERS,),
        BTN_GDOC_UPLOAD: (P.USERS,),
        BTN_GDOC_RESTORE: (P.USERS,),
        **{role_guide_button(r): (P.USERS,) for r in _roles()},
        BTN_USER_ACTIVITY: (P.USER_ACTIVITY,),
        BTN_ROLE_PERMS: (P.ROLE_PERMISSIONS,),
        BTN_TR_SETTINGS: (P.TUNDISH_REPORT_SETTINGS,),
        BTN_SET_REMINDERS: (P.REMINDERS,),
        BTN_SET_STOCK_GROUP: (P.STOCK_GROUP,),
        BTN_APPEARANCE: (P.APPEARANCE,),
        BTN_BACKUP: (P.BACKUP,),
        BTN_BACKUP_CREATE: (P.BACKUP,),
        BTN_BACKUP_LIST: (P.BACKUP,),
        BTN_BACKUP_RESTORE: (P.BACKUP,),
        BTN_SET_INVITE: (P.APPEARANCE,),
        BTN_SET_WELCOME: (P.APPEARANCE,),
        BTN_SET_LOGO: (P.APPEARANCE,),
        BTN_SET_LETTERHEAD: (P.APPEARANCE,),
        BTN_MG_DELETE: (P.MAIN_GOAL_DELETE,),
    }
    return m


# canonical button label → features (any) required; checked centrally in
# handlers.handle_message before any flow sees the text (bot "handlers also check").
BUTTON_FEATURE: dict[str, tuple[str, ...]] = _button_features()



# «ماه جاری» without data → offer the latest month that has data (inline)
CB_MY_LATEST_PREFIX = "mylt|"


def latest_month_offer_inline(mode: str, ym: tuple[int, int], label: str) -> dict:
    return BaleClient.inline_keyboard([[{
        "text": f"📅 گزارش آخرین ماه دارای داده: {label}",
        "callback_data": f"{CB_MY_LATEST_PREFIX}{mode}|{int(ym[0])}|{int(ym[1])}",
    }]])
