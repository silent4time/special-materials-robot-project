"""User activity logging — Persian one-liners for گزارش فعالیت کاربران."""
from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Short tundish labels for site-stock phrases
TUNDISH_SHORT_FA = {
    "slab": "اسلب",
    "bloom": "بلوم",
    "billet": "بیلت",
    "cast_slab": "سطح ریخته‌گری اسلب",
    "cast_bloom": "سطح ریخته‌گری بلوم",
    "cast_billet": "سطح ریخته‌گری بیلت",
}

# action_key → Persian phrase after «کاربر {name} با آیدی {id} »
ACTION_PHRASES: dict[str, str] = {
    "upload_product_inventory": "فایل منبع اصلی را آپلود کرد",
    "upload_monthly_consumption": "فایل مصرف ماهیانه مواد را آپلود کرد",
    "site_stock_saved": "موجودی اقلام سایت ({group}) را ثبت کرد",
    "material_request_created": "درخواست مواد را ایجاد کرد",
    "material_request_confirmed": "درخواست مواد را تأیید کرد",
    "material_request_cancelled": "درخواست مواد را لغو کرد",
    "warehouse_return_confirmed": "برگشت به انبار را تأیید کرد",
    "report_daily": "گزارش مصرف روزانه مواد را گرفت",
    "report_period": "گزارش مصرف بازه‌ای را گرفت",
    "report_remaining": "گزارش پوشش کوتاه‌مدت موجودی سایت را گرفت",
    "report_comprehensive": "گزارش جامع را گرفت",
    "report_n_tundish": "گزارش نیاز مواد برای N تاندیش را گرفت",
    "report_n_tundish_xlsx": "اکسل نیاز مواد برای N تاندیش را گرفت",
    "report_period_xlsx": "اکسل گزارش مصرف بازه‌ای را گرفت",
    "report_surplus": "گزارش مواد مازاد را گرفت",
    "report_forecast": "گزارش پیش‌بینی نیاز تاندیش را گرفت",
    "report_suggest": "پیشنهاد درخواست مواد را گرفت",
    "report_monthly_summary": "گزارش خلاصه مصرف ماهیانه را گرفت",
    "report_inbound": "گزارش اقلام ورودی به انبار را گرفت",
    "report_inbound_xlsx": "گزارش اقلام ورودی به انبار (اکسل) را گرفت",
    "report_inbound_window": "گزارش ورودی اقلام ۳۰ روز اخیر را گرفت",
    "report_inbound_window_xlsx": "گزارش ورودی اقلام ۳۰ روز اخیر (اکسل) را گرفت",
    "report_critical_items": "گزارش اقلام بحرانی (شرکت) را گرفت",
    "report_critical_items_contractor": "گزارش اقلام بحرانی (پیمانکار) را گرفت",
    "report_critical_items_draft": "پیش‌نویس گزارش اقلام بحرانی #{report_id} را ساخت",
    "report_critical_items_notes": "توضیحات پیش‌نویس اقلام بحرانی #{report_id} را ثبت کرد",
    "report_critical_items_approved": "گزارش اقلام بحرانی #{report_id} را تأیید و بایگانی کرد",
    "report_critical_items_cancelled": "پیش‌نویس اقلام بحرانی #{report_id} را لغو کرد",
    "report_critical_items_archive": "گزارش تأییدشدهٔ اقلام بحرانی #{report_id} را دریافت کرد",
    "report_n_tundish_mix": "گزارش نیاز مواد برای ترکیب تاندیش ({mix}) را گرفت",
    "report_n_tundish_mix_xlsx": "اکسل نیاز مواد برای ترکیب تاندیش ({mix}) را گرفت",
    "report_main_goal": "گزارش هدف اصلی را گرفت",
    "main_goal_store_month": "فایل‌های ماهانهٔ گزارش هدف اصلی را ثبت کرد",
    "main_goal_delete_month": "یک ماه از سابقهٔ گزارش هدف اصلی را حذف کرد",
    "report_main_goal_target": "سناریو تناژ هدف (گزارش هدف اصلی) را گرفت",
    "report_target_tonnage_question": "با سؤال متنی، مواد لازم برای تناژ تولید (سناریو تناژ هدف) را گرفت",
    "report_production_question": "با سؤال متنی، آمار تولید ماهانه را پرسید",
    "report_target_tonnage_denied": "سؤال متنی تناژ تولید پرسید (بدون دسترسی)",
    "report_main_goal_forecast": "سناریو پیش‌بینی (گزارش هدف اصلی) را گرفت",
    "web_main_goal_store_month": "فایل‌های ماهانهٔ گزارش هدف اصلی را در وب ثبت کرد",
    "production_stats_store": "آمار تولید ماهانه را (ورود متنی) ثبت کرد",
    "production_stats_delete": "آمار تولید یک ماه را حذف کرد",
    "web_production_stats_store": "در وب آمار تولید ماهانه را ثبت کرد",
    "web_production_stats_delete": "در وب آمار تولید یک ماه را حذف کرد",
    "settings_reminders": "تنظیمات یادآور گزارش‌های الزامی را تغییر داد",
    "reminder_send_now": "یادآور گزارش‌های الزامی را دستی ارسال کرد",
    "settings_contractor_rep": "تنظیمات نماینده پیمانکار را تغییر داد",
    "contractor_rep_add": "شناسهٔ نماینده پیمانکار را اضافه کرد",
    "contractor_rep_remove": "شناسهٔ نماینده پیمانکار را از فهرست ارسال حذف کرد",
    "contractor_rep_send_now": "ارسال آزمایشی گزارش نماینده پیمانکار را درخواست کرد",
    "critical_tundish_counts_saved": "تعداد تاندیش ماهانه اقلام بحرانی را ثبت کرد",
    "critical_tundish_counts_excluded": "تعداد تاندیش دستی یک ماه را از مبنای اقلام بحرانی خارج کرد (نمونه)",
    "edit_main_source_record": "رکورد {item_id} منبع اصلی را ویرایش کرد ({changes_fa})",
    "web_edit_main_source_record": "رکورد {item_id} منبع اصلی را از وب ویرایش کرد ({changes_fa})",
    "delete_main_source_record": "رکورد منبع اصلی را حذف کرد",
    "add_main_source_record": "رکورد {item_id} را به منبع اصلی افزود ({action_fa})",
    "main_source_request_submitted": "درخواست افزودن رکورد {item_id} به منبع اصلی را ثبت کرد",
    "backup_create": "بک‌آپ کامل ساخت",
    "backup_download": "فایل بک‌آپ را دریافت کرد",
    "backup_restore": "داده‌ها را از بک‌آپ بازگرداند",
    "main_source_request_approved": "درخواست افزودن رکورد {item_id} به منبع اصلی را تأیید کرد",
    "main_source_request_rejected": "درخواست افزودن رکورد {item_id} به منبع اصلی را رد کرد",
    "add_main_source_record_overwrite": "رکورد {item_id} منبع اصلی را با تأیید جایگزین کرد",
    "web_add_main_source_record": "رکورد {item_id} را از وب به منبع اصلی افزود ({action_fa})",
    "tundish_report_saved": "گزارش تاندیش بعد از ریخته‌گری ({group}) را ثبت کرد",
    "tundish_report_settings": "تنظیمات گزارش تاندیش بعد از ریخته‌گری را تغییر داد",
    "role_permission_changed": "دسترسی «{feature_fa}» را برای نقش «{role_fa}» {state_fa} کرد",
    "role_permissions_reset": "دسترسی‌های نقش «{role_fa}» را به پیش‌فرض برگرداند",
    "report_full_pdf": "PDF کامل تحلیل را گرفت",
    "report_generate_pdf": "گزارش کلی مواد را گرفت",
    "report_user_activity": "گزارش فعالیت کاربران را گرفت",
    "report_assistant_asked": "از دستیار هوشمند پرسش کرد",
    "report_assistant_misfire": "پاسخ دستیار هوشمند را «منظورم این نبود» زد",
    "settings_letterhead": "سربرگ PDF را تغییر داد",
    "settings_guide_doc": "فایل PDF «{doc_fa}» (ارسالی به دعوت‌شدگان) را آپلود کرد",
    "settings_guide_doc_restore": "فایل «{doc_fa}» را به فایل پیش‌فرض برگرداند",
    "web_settings_guide_doc": "در وب فایل PDF «{doc_fa}» (ارسالی به دعوت‌شدگان) را آپلود کرد",
    "web_settings_guide_doc_restore": "در وب فایل «{doc_fa}» را به فایل پیش‌فرض برگرداند",
    "settings_logo": "لوگوی ربات را تغییر داد",
    "settings_invite": "تنظیمات دعوت‌نامه را تغییر داد",
    "settings_stock_group": "گروه گزارش موجودی روزانه را تغییر داد",
    "user_add": "کاربر جدید دعوت کرد",
    "user_edit": "نقش کاربر را ویرایش کرد",
    "add_category_code": "کد گروه کالا افزود",
    "assistant_enabled": "دستیار هوشمند را فعال/غیرفعال کرد",
    "download_main_source": "فایل منبع اصلی را دریافت کرد",
    "rates_import": "نرخ‌های مصرف را از فایل وارد کرد ({filled} خانه پر شد، {overwritten} مغایرت جایگزین شد)",
    "web_rates_import": "نرخ‌های مصرف را از فایل وارد کرد — وب ({filled} خانه پر شد، {overwritten} مغایرت جایگزین شد)",
    "download_primary_inventory": "فایل موجودی اولیه را دریافت کرد",
    "list_categories_pdf": "PDF فهرست گروه‌های کالا را گرفت",
    "report_critical_items_xlsx": "اکسل گزارش اقلام بحرانی را گرفت",
    "report_monthly_summary_xlsx": "اکسل گزارش خلاصه مصرف ماهیانه را گرفت",
    "report_remaining_xlsx": "اکسل گزارش اقلام بحرانی باقی‌مانده را گرفت",
    "report_surplus_xlsx": "اکسل گزارش مازاد را گرفت",
    "report_user_activity_xlsx": "اکسل گزارش فعالیت کاربران را گرفت",
    "web_main_goal_store_consumption": "در وب فایل مصرف ماهانهٔ گزارش هدف اصلی را ثبت کرد",
    "web_main_goal_store_production_xlsx": "در وب اکسل آمار تولید را ثبت کرد",
    "web_main_goal_store_sequences": "در وب لاگ توالی تاندیش را ثبت کرد",
    "user_delete": "کاربر را حذف (غیرفعال) کرد",
}


def resolve_display_name(user: dict | None, **details: Any) -> str:
    """Prefer display_name / actor_display_name; fallback username or بدون‌نام."""
    user = user or {}
    uid = str(user.get("bale_user_id") or details.get("bale_user_id") or "").strip()

    def meaningful(value: object) -> str:
        text = str(value or "").strip()
        return text if text and text != uid else ""

    name = meaningful(user.get("display_name"))
    if not name:
        name = meaningful(details.get("actor_display_name") or details.get("display_name"))
    if not name:
        name = meaningful(user.get("username") or details.get("username"))
    return name or "بدون‌نام"


def format_action_phrase(action_key: str, **details: Any) -> str:
    """Build the action phrase portion (after name + id)."""
    template = ACTION_PHRASES.get(action_key)
    if not template and action_key.endswith("_xlsx") and action_key[:-5] in ACTION_PHRASES:
        template = ACTION_PHRASES[action_key[:-5]].replace(" را گرفت", " (اکسل) را گرفت")
    if not template:
        return details.get("phrase") or "عملیات ثبت‌شده‌ای انجام داد"
    group = details.get("group") or details.get("tundish_group") or ""
    if "{group}" in template:
        short = TUNDISH_SHORT_FA.get(str(group), str(group) or "—")
        return template.format(group=short)
    try:
        class _D(dict):
            def __missing__(self, k):  # unknown detail → «—» instead of a raw {placeholder}
                return "—"
        return template.format_map(_D({k: v for k, v in details.items() if isinstance(v, (str, int, float))}))
    except (KeyError, ValueError):
        return template


def format_activity_line(
    name: str,
    bale_user_id: str | int,
    action_key: str,
    **details: Any,
) -> str:
    """Persian one-liner: کاربر {name} با آیدی {id} {action_phrase}"""
    phrase = format_action_phrase(action_key, **details)
    return f"کاربر {name} با آیدی {bale_user_id} {phrase}"


def log_activity(db: Any, user: dict | None, action_key: str, **details: Any) -> None:
    """Persist an activity row. Never raises — logging must not break main flow."""
    try:
        user = user or {}
        uid = str(user.get("bale_user_id") or details.get("bale_user_id") or "").strip()
        if not uid or not action_key:
            return
        name = resolve_display_name(user, **details)
        message_fa = format_activity_line(name, uid, action_key, **details)
        # Drop non-serializable / redundant keys from details snapshot
        snap = {
            k: v
            for k, v in details.items()
            if k not in {"db", "user", "message"}
            and isinstance(v, (str, int, float, bool, type(None)))
        }
        db.insert_user_activity(
            bale_user_id=uid,
            display_name=name,
            action_key=action_key,
            message_fa=message_fa,
            details=snap or None,
        )
    except Exception:  # noqa: BLE001
        logger.exception("log_activity failed action_key=%s", action_key)


def display_message(row: dict) -> str:
    """Stored line, re-rendered when it was logged before its key had a Persian phrase."""
    msg = str(row.get("message_fa") or "")
    key = str(row.get("action_key") or "")
    if key and (msg.endswith(key) or "{" in msg):
        details: dict = {}
        try:
            details = json.loads(row.get("details_json") or "{}") or {}
        except Exception:  # noqa: BLE001
            details = {}
        name = str(row.get("display_name") or "بدون‌نام")
        msg = format_activity_line(name, row.get("bale_user_id") or "", key, **details)
    return msg
