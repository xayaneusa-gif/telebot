import os
from datetime import datetime, timezone

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from matchmaker import (
    add_feedback_prompt,
    add_pending_media,
    add_reality_score,
    clear_profile,
    clear_pair_media_state,
    ensure_user,
    end_match,
    get_feedback_prompt,
    get_profile,
    get_user,
    get_media_permission,
    get_pending_media,
    get_reality_score,
    get_verified_badge,
    init_db,
    is_verified,
    log_message,
    get_active_user_ids,
    match_waiting_user,
    pop_feedback_prompt,
    pop_pending_media,
    request_verification,
    remove_from_queue,
    set_media_permission,
    set_user_age,
    set_user_gender,
    set_user_partner_age_range,
    set_user_preferred_gender,
    set_verified,
    set_verified_only,
    set_waiting,
)


TELEGRAM_BOT_TOKEN = "8880549145:AAE1AqjwpeQVWcUMNdliA7WAlyCKGnz3amU"

GENDER_OPTIONS = [
    ("Male", "male"),
    ("Female", "female"),
    ("Non-binary", "nonbinary"),
    ("Unspecified", "unspecified"),
]

PREFERRED_GENDER_OPTIONS = [
    ("Male", "male"),
    ("Female", "female"),
    ("Non-binary", "nonbinary"),
    ("Any", "any"),
]

MENU_FIND = "🎲 Find a Partner"
MENU_NEXT = "⏭ Next Partner"
MENU_END = "👋 End Chat"
MENU_SETTINGS = "⚙️ Settings"
MENU_STATUS = "ℹ️ Status"
MENU_HELP = "❓ Help"
MENU_VERIFY = "🛡 Verify Me"
MENU_BUTTONS = [
    [MENU_FIND, MENU_SETTINGS],
    [MENU_NEXT, MENU_END],
    [MENU_STATUS, MENU_HELP],
    [MENU_VERIFY],
]

GENDER_VISUALS = {
    "male": ("🚹", "Male"),
    "female": ("🚺", "Female"),
    "nonbinary": ("⚧️", "Non-binary"),
    "any": ("🌈", "Any"),
    "unspecified": ("👤", "Unknown"),
}


def display_name(update: Update) -> str:
    user = update.effective_user
    if not user:
        return "Anonymous"
    full_name = " ".join(part for part in [user.first_name, user.last_name] if part)
    return full_name or user.username or f"User {user.id}"


def _parse_iso_datetime(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _format_duration(total_seconds: int) -> str:
    total_seconds = max(0, int(total_seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    pieces = []
    if hours:
        pieces.append(f"{hours}h")
    if minutes or hours:
        pieces.append(f"{minutes}m")
    pieces.append(f"{seconds}s")
    return " ".join(pieces)


def _wait_duration(joined_at: str | None) -> str:
    joined = _parse_iso_datetime(joined_at)
    if joined is None:
        return "just a moment"
    seconds = int((datetime.now(timezone.utc) - joined).total_seconds())
    return _format_duration(seconds)


def _gender_visual(gender: str | None) -> tuple[str, str]:
    value = (gender or "unspecified").strip().lower()
    return GENDER_VISUALS.get(value, GENDER_VISUALS["unspecified"])


def _partner_visual_line(user_id: int) -> str:
    profile = get_profile(user_id)
    gender = profile["gender"] if profile else None
    icon, label = _gender_visual(gender)
    return f"{icon} {label} match"


def _match_found_text(waited_for: str) -> str:
    return (
        "✨ <b>It's a match!</b> ✨\n\n"
        "<b>Partner found:</b>\n"
        "🔹 <b>UID:</b> <b>unknown</b>\n"
        "🔹 <b>Gender:</b> 👤 Unknown\n"
        "🔹 <b>Age:</b> Unknown\n\n"
        "<b>💬 Chat ready</b>\n"
        f"⏱️ <b>Waited:</b> {waited_for}\n"
        "<b>Use /next</b> for a new match or <b>/end</b> to leave."
    )


def _chat_ended_text(partner_id: int | None = None) -> str:
    if partner_id is None:
        return "<b>👋 Chat ended.</b>\nUse /start to find a new match."

    profile = get_profile(partner_id)
    gender = profile["gender"] if profile else None
    icon, label = _gender_visual(gender)
    return f"<b>👋 Chat ended.</b>\n{icon} {label} match left.\nUse /start to find a new match."


def _queue_text() -> str:
    return "<b>🔎 Finding a match...</b>\n\nYou’re in the queue now. I’ll ping you as soon as someone compatible joins."


def _verified_line(user_id: int) -> str:
    badge = get_verified_badge(user_id)
    if badge.startswith("🛡"):
        return "🛡 Verified"
    return ""


def _match_banner(user_id: int, waited_for: str) -> str:
    profile = get_profile(user_id) or {}
    gender_icon, gender_label = _gender_visual(profile["gender"])
    age_value = profile["age"]
    age_text = str(age_value) if age_value is not None else "Unknown"
    return (
        "✨ <b>It's a match!</b> ✨\n\n"
        "<b>Partner found:</b>\n"
        f"🔹 <b>Gender:</b> {gender_icon} {gender_label}\n"
        f"🔹 <b>Age:</b> {age_text}\n\n"
        f"<b>💬#{user_id}</b>\n\n"
        "<b>💬 Chat ready</b>\n"
        f"⏱️ <b>Waited:</b> {waited_for}\n"
        "<b>Use /next</b> for a new match or <b>/end</b> to leave."
    )


async def _safe_edit_message(message, text: str, reply_markup=None) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            raise


def _media_prompt_text() -> str:
    return (
        "📎 A partner wants to send media.\n\n"
        "Allow all media sharing in this chat?"
    )


def _feedback_prompt_text() -> str:
    return (
        "⭐ Reality Check\n\n"
        "How real did this chat feel?"
    )


def _feedback_keyboard(target_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Real", callback_data=f"feedback:real:{target_id}"),
            ],
            [
                InlineKeyboardButton("❌ Not real", callback_data=f"feedback:not_real:{target_id}"),
            ],
            [
                InlineKeyboardButton("⚪ Don’t know", callback_data=f"feedback:unknown:{target_id}"),
            ],
        ]
    )


def _media_keyboard(sender_id: int, recipient_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Allow", callback_data=f"media:allow:{sender_id}:{recipient_id}"),
                InlineKeyboardButton("Deny", callback_data=f"media:deny:{sender_id}:{recipient_id}"),
            ]
        ]
    )


def _profile_text(user_id: int) -> str:
    profile = get_profile(user_id)
    age = profile["age"] if profile and profile["age"] is not None else "Not set"
    gender = profile["gender"] if profile else "unspecified"
    preferred_gender = profile["preferred_gender"] if profile else "any"
    if profile and profile["partner_age_min"] is not None and profile["partner_age_max"] is not None:
        partner_age = f'{profile["partner_age_min"]}-{profile["partner_age_max"]}'
    else:
        partner_age = "Any"
    return (
        "👤 Your Profile\n\n"
        f"Age: {age}\n"
        f"Gender: {gender}\n"
        f"Preferred partner gender: {preferred_gender}\n"
        f"Preferred partner age: {partner_age}"
    )


def _verified_toggle_label(user_id: int) -> str:
    profile = get_profile(user_id)
    if profile and profile["verified_only"]:
        return "🛡 Verified-only: ON"
    return "🛡 Verified-only: OFF"


def _settings_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👤 My Age", callback_data="settings:age"),
                InlineKeyboardButton("⚧️ My Gender", callback_data="settings:gender"),
            ],
            [
                InlineKeyboardButton("🎯 Preferred Gender", callback_data="settings:pref_gender"),
                InlineKeyboardButton("🎚 Partner Age Range", callback_data="settings:age_range"),
            ],
            [
                InlineKeyboardButton(_verified_toggle_label(user_id), callback_data="settings:verified_only"),
                InlineKeyboardButton("🛡 Verify Me", callback_data="settings:verify_me"),
            ],
            [
                InlineKeyboardButton("📋 Preview", callback_data="settings:preview"),
                InlineKeyboardButton("🧹 Clear", callback_data="settings:clear"),
            ],
            [InlineKeyboardButton("✅ Done", callback_data="settings:close")],
        ]
    )


def _main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        MENU_BUTTONS,
        resize_keyboard=True,
        input_field_placeholder="Choose an action",
        selective=False,
    )


async def _show_main_keyboard(update: Update, text: str = "Menu opened.") -> None:
    if update.message:
        await update.message.reply_text(text, reply_markup=_main_keyboard())


def _gender_keyboard(prefix: str, rows, back_data: str) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"settings:set:{prefix}:{value}")]
        for label, value in rows
    ]
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data=back_data)])
    return InlineKeyboardMarkup(buttons)


def _settings_panel_text(user_id: int) -> str:
    profile = get_profile(user_id)
    age = profile["age"] if profile and profile["age"] is not None else "Not set"
    gender = profile["gender"] if profile else "unspecified"
    preferred_gender = profile["preferred_gender"] if profile else "any"
    verified_only = "On" if profile and profile["verified_only"] else "Off"
    score = int(profile["reality_score"] or 0) if profile else 0
    verified_badge = "🛡 Verified" if profile and profile["verified"] else "👤 Unverified"
    if profile and profile["partner_age_min"] is not None and profile["partner_age_max"] is not None:
        age_range = f'{profile["partner_age_min"]}-{profile["partner_age_max"]}'
    else:
        age_range = "Any"

    return (
        "⚙️ Settings Panel\n\n"
        "Tune your matching vibe:\n\n"
        f"👤 Age: {age}\n"
        f"⚧️ Gender: {gender}\n"
        f"🎯 Preferred partner gender: {preferred_gender}\n"
        f"🎚 Partner age range: {age_range}\n\n"
        f"🛡 Verified-only matches: {verified_only}\n"
        f"⭐ Reality score: {score}\n"
        f"{verified_badge}\n\n"
        "Pick a card below to update your profile."
    )


def _age_prompt_text() -> str:
    return (
        "👤 Set Your Age\n\n"
        "Send a whole number like `24`.\n"
        "This helps the matcher pair you more smartly."
    )


def _age_range_prompt_text() -> str:
    return (
        "🎚 Partner Age Range\n\n"
        "Send a range like `18-25`, `21-30`, or `18+`.\n"
        "I’ll use this to filter better matches."
    )


async def _send_settings_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit: bool = False) -> None:
    user = update.effective_user
    if not user:
        return

    text = _settings_panel_text(user.id)
    keyboard = _settings_keyboard(user.id)
    if edit and update.callback_query and update.callback_query.message:
        await _safe_edit_message(update.callback_query.message, text, reply_markup=keyboard)
    elif update.message:
        await update.message.reply_text(text, reply_markup=keyboard)


async def _send_submenu(update: Update, text: str, keyboard: InlineKeyboardMarkup) -> None:
    if update.callback_query and update.callback_query.message:
        await _safe_edit_message(update.callback_query.message, text, reply_markup=keyboard)


async def _send_feedback_prompt(context: ContextTypes.DEFAULT_TYPE, rater_id: int, target_id: int) -> None:
    add_feedback_prompt(rater_id, target_id)
    await context.bot.send_message(
        chat_id=rater_id,
        text=_feedback_prompt_text(),
        reply_markup=_feedback_keyboard(target_id),
    )


async def _deliver_media(context: ContextTypes.DEFAULT_TYPE, sender_id: int, recipient_id: int) -> None:
    media = pop_pending_media(sender_id, recipient_id)
    if media is None:
        return

    media_type = media["media_type"]
    file_id = media["file_id"]
    caption = media["caption"]
    if media_type == "photo":
        await context.bot.send_photo(chat_id=recipient_id, photo=file_id, caption=caption)
    elif media_type == "document":
        await context.bot.send_document(chat_id=recipient_id, document=file_id, caption=caption)
    elif media_type == "video":
        await context.bot.send_video(chat_id=recipient_id, video=file_id, caption=caption)


async def _route_media_upload(
    context: ContextTypes.DEFAULT_TYPE,
    sender_id: int,
    recipient_id: int,
    media_type: str,
    file_id: str,
    caption: str | None,
) -> None:
    if get_media_permission(sender_id, recipient_id):
        if media_type == "photo":
            await context.bot.send_photo(chat_id=recipient_id, photo=file_id, caption=caption)
        elif media_type == "document":
            await context.bot.send_document(chat_id=recipient_id, document=file_id, caption=caption)
        elif media_type == "video":
            await context.bot.send_video(chat_id=recipient_id, video=file_id, caption=caption)
        return

    if get_pending_media(sender_id, recipient_id) is not None:
        return

    add_pending_media(sender_id, recipient_id, media_type, file_id, caption)
    await context.bot.send_message(
        chat_id=recipient_id,
        text=_media_prompt_text(),
        reply_markup=_media_keyboard(sender_id, recipient_id),
    )


async def send_pair_intro(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    partner_id: int,
    user_waited_for: str,
    partner_waited_for: str,
) -> None:
    await context.bot.send_message(
        chat_id=user_id,
        text=_match_banner(partner_id, user_waited_for),
        parse_mode=ParseMode.HTML,
    )
    await context.bot.send_message(
        chat_id=partner_id,
        text=_match_banner(user_id, partner_waited_for),
        parse_mode=ParseMode.HTML,
    )


async def join_or_match(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    user_name = display_name(update)
    context.bot_data.setdefault("names", {})[user.id] = user_name
    ensure_user(user.id, user_name)

    current = get_user(user.id)
    if current is not None:
        if current["status"] == "matched" and current["partner_id"] is not None:
            await update.message.reply_text("💞 You’re already matched.\nUse /next for a new partner or /end to leave.")
            return
        if current["status"] == "waiting":
            await update.message.reply_text(_queue_text(), parse_mode=ParseMode.HTML)
            return

    set_waiting(user.id)
    result = match_waiting_user(user.id)

    if result is None:
        await update.message.reply_text(_queue_text(), parse_mode=ParseMode.HTML)
        return

    partner_id = result["partner_id"]
    if partner_id is None:
        await update.message.reply_text(_queue_text(), parse_mode=ParseMode.HTML)
        return

    await send_pair_intro(
        context,
        user.id,
        partner_id,
        _wait_duration(result.get("user_joined_at")),
        _wait_duration(result.get("partner_joined_at")),
    )


async def next_match(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    user_name = display_name(update)
    context.bot_data.setdefault("names", {})[user.id] = user_name
    ensure_user(user.id, user_name)
    partner_id = end_match(user.id)
    remove_from_queue(user.id)
    if partner_id is not None:
        clear_pair_media_state(user.id, partner_id)
    set_waiting(user.id)
    result = match_waiting_user(user.id)

    if partner_id is not None:
        await context.bot.send_message(
            chat_id=partner_id,
            text=_chat_ended_text(user.id),
            parse_mode=ParseMode.HTML,
        )
        await _send_feedback_prompt(context, partner_id, user.id)
        await _send_feedback_prompt(context, user.id, partner_id)

    if result is None or result.get("partner_id") is None:
        await update.message.reply_text("🔄 Re-queued.\n\nI’m finding you a new partner now.")
        return

    await send_pair_intro(
        context,
        user.id,
        result["partner_id"],
        _wait_duration(result.get("user_joined_at")),
        _wait_duration(result.get("partner_joined_at")),
    )


async def stop_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    user_name = display_name(update)
    context.bot_data.setdefault("names", {})[user.id] = user_name
    ensure_user(user.id, user_name)
    partner_id = end_match(user.id)
    remove_from_queue(user.id)
    if partner_id is not None:
        clear_pair_media_state(user.id, partner_id)

    if partner_id is not None:
        await context.bot.send_message(
            chat_id=partner_id,
            text=_chat_ended_text(user.id),
            parse_mode=ParseMode.HTML,
        )
        await _send_feedback_prompt(context, partner_id, user.id)

    await update.message.reply_text(_chat_ended_text(partner_id), parse_mode=ParseMode.HTML)
    if partner_id is not None:
        await _send_feedback_prompt(context, user.id, partner_id)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    row = get_user(user.id)
    if row is None:
        await update.message.reply_text("You’re not registered yet. Use /start.")
        return

    profile = get_profile(user.id)
    score = int(profile["reality_score"] or 0) if profile else 0
    badge = "🛡 Verified" if profile and profile["verified"] else "👤 Unverified"
    status_text = row["status"]
    if status_text == "matched" and row["partner_id"] is not None:
        await update.message.reply_text(
            f"💞 You’re currently matched.\n{badge}\n⭐ Reality score: {score}\nUse /next for a new partner or /end to leave.",
        )
    elif status_text == "waiting":
        await update.message.reply_text(
            f"🕒 You’re waiting for a random match.\n{badge}\n⭐ Reality score: {score}",
        )
    else:
        await update.message.reply_text(
            f"You’re currently idle.\n{badge}\n⭐ Reality score: {score}",
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    await update.message.reply_text(
        "Commands:\n"
        "/start - 👋 Join the random matching queue\n"
        "/next - 🔁 Find a new partner\n"
        "/end - ❌ Leave the current chat\n"
        "/stop - ✋ Stop current search\n"
        "/settings - ⚙️ Open profile settings\n"
        "/status - 📍 Show your current state\n"
        "/verify - 🛡 Request verification\n"
        "/help - ❓ Show help\n"
        "/cancel - 🚫 Cancel current input"
    )


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return

    user_name = display_name(update)
    context.bot_data.setdefault("names", {})[user.id] = user_name
    ensure_user(user.id, user_name)
    await _send_settings_panel(update, context, edit=False)


async def handle_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    user = query.from_user
    if user is None:
        return

    data = query.data
    ensure_user(user.id, display_name(update))

    if data == "settings:close":
        context.user_data.pop("settings_mode", None)
        await _safe_edit_message(query.message, "✅ Settings closed.")
        return

    if data == "settings:preview":
        await _send_settings_panel(update, context, edit=True)
        return

    if data == "settings:clear":
        context.user_data.pop("settings_mode", None)
        clear_profile(user.id)
        await _send_settings_panel(update, context, edit=True)
        await query.message.reply_text("🧹 Preferences cleared.")
        return

    if data == "settings:verified_only":
        profile = get_profile(user.id)
        current = bool(profile["verified_only"]) if profile else False
        set_verified_only(user.id, not current)
        await _send_settings_panel(update, context, edit=True)
        return

    if data == "settings:verify_me":
        if request_verification(user.id):
            await query.message.reply_text("🛡 Verified badge unlocked.")
        else:
            score = get_reality_score(user.id)
            await query.message.reply_text(f"Need 10 reality points to verify. Current score: {score}.")
        await _send_settings_panel(update, context, edit=True)
        return

    if data == "settings:age":
        context.user_data["settings_mode"] = "age"
        await _send_submenu(
            update,
            _age_prompt_text(),
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Settings", callback_data="settings:back")]]),
        )
        return

    if data == "settings:age_range":
        context.user_data["settings_mode"] = "age_range"
        await _send_submenu(
            update,
            _age_range_prompt_text(),
            InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Settings", callback_data="settings:back")]]),
        )
        return

    if data == "settings:gender":
        await _send_submenu(
            update,
            "⚧️ My Gender\n\nPick the label that fits you best.",
            _gender_keyboard("gender", GENDER_OPTIONS, "settings:back"),
        )
        return

    if data == "settings:pref_gender":
        await _send_submenu(
            update,
            "🎯 Preferred Partner Gender\n\nChoose who you want to be matched with.",
            _gender_keyboard("pref", PREFERRED_GENDER_OPTIONS, "settings:back"),
        )
        return

    if data == "settings:back":
        context.user_data.pop("settings_mode", None)
        await _send_settings_panel(update, context, edit=True)
        return

    if data.startswith("settings:set:"):
        _, _, prefix, value = data.split(":", 3)
        if prefix == "gender":
            set_user_gender(user.id, value)
            await _send_settings_panel(update, context, edit=True)
            await query.message.reply_text("✅ Gender updated.")
            return
        if prefix == "pref":
            set_user_preferred_gender(user.id, value)
            await _send_settings_panel(update, context, edit=True)
            await query.message.reply_text("✅ Preferred partner gender updated.")
            return


async def handle_settings_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message or not message.text:
        return

    text = message.text.strip()

    if text == MENU_FIND:
        await join_or_match(update, context)
        return
    if text == MENU_NEXT:
        await next_match(update, context)
        return
    if text == MENU_END:
        await stop_chat(update, context)
        return
    if text == MENU_SETTINGS:
        await settings_command(update, context)
        return
    if text == MENU_STATUS:
        await status(update, context)
        return
    if text == MENU_HELP:
        await help_command(update, context)
        return
    if text == MENU_VERIFY:
        await verify_command(update, context)
        return

    mode = context.user_data.get("settings_mode")
    if not mode:
        await relay_message(update, context)
        return

    if mode == "age":
        if not text.isdigit():
            await message.reply_text("Please send a valid age like 24.")
            return
        age = int(text)
        if age < 13 or age > 120:
            await message.reply_text("Please send an age between 13 and 120.")
            return
        set_user_age(user.id, age)
        context.user_data.pop("settings_mode", None)
        await message.reply_text(f"✅ Age saved: {age}")
        await message.reply_text(_settings_panel_text(user.id), reply_markup=_settings_keyboard(user.id))
        return

    if mode == "age_range":
        normalized = text.replace(" ", "")
        minimum = None
        maximum = None
        try:
            if normalized.endswith("+") and normalized[:-1].isdigit():
                minimum = int(normalized[:-1])
                maximum = None
            elif "-" in normalized:
                left, right = normalized.split("-", 1)
                if not left.isdigit() or not right.isdigit():
                    raise ValueError
                minimum = int(left)
                maximum = int(right)
                if minimum > maximum:
                    minimum, maximum = maximum, minimum
            elif normalized.isdigit():
                minimum = int(normalized)
                maximum = int(normalized)
            else:
                raise ValueError
        except ValueError:
            await message.reply_text("Send a range like 18-25, 21-30, or 18+.")
            return

        if minimum is not None and minimum < 13:
            await message.reply_text("Please keep the range at 13 or above.")
            return

        set_user_partner_age_range(user.id, minimum, maximum)
        context.user_data.pop("settings_mode", None)
        await message.reply_text("✅ Partner age range updated.")
        await message.reply_text(_settings_panel_text(user.id), reply_markup=_settings_keyboard(user.id))
        return


async def relay_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message or not message.text:
        return

    row = get_user(user.id)
    if row is None or row["status"] != "matched" or row["partner_id"] is None:
        await message.reply_text("You’re not matched yet. Use /start to join the queue.")
        return

    partner_id = row["partner_id"]
    log_message(user.id, partner_id, message.text)
    await context.bot.send_message(
        chat_id=partner_id,
        text=message.text,
    )


async def verify_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    user = update.effective_user
    if not user:
        return

    if request_verification(user.id):
        await update.message.reply_text("🛡 Verified badge unlocked.")
    else:
        score = get_reality_score(user.id)
        remaining = max(0, 10 - score)
        await update.message.reply_text(
            f"You need {remaining} more reality points to unlock verification.",
        )


async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not user or not message.photo:
        return

    row = get_user(user.id)
    if row is None or row["status"] != "matched" or row["partner_id"] is None:
        return

    partner_id = row["partner_id"]
    await _route_media_upload(
        context,
        user.id,
        partner_id,
        "photo",
        message.photo[-1].file_id,
        message.caption,
    )


async def handle_document_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not user or not message.document:
        return

    if not (message.document.mime_type or "").startswith("image/"):
        return

    row = get_user(user.id)
    if row is None or row["status"] != "matched" or row["partner_id"] is None:
        return

    await _route_media_upload(
        context,
        user.id,
        row["partner_id"],
        "document",
        message.document.file_id,
        message.caption or message.document.file_name,
    )


async def handle_media_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    user = query.from_user
    if user is None:
        return

    parts = query.data.split(":")
    if len(parts) != 4:
        return

    _, action, sender_id_text, recipient_id_text = parts
    sender_id = int(sender_id_text)
    recipient_id = int(recipient_id_text)

    if user.id != recipient_id:
        return

    if action == "allow":
        set_media_permission(sender_id, recipient_id, True)
        await _deliver_media(context, sender_id, recipient_id)
        await _safe_edit_message(query.message, "✅ Media sharing allowed.")
        return

    if action == "deny":
        set_media_permission(sender_id, recipient_id, False)
        pop_pending_media(sender_id, recipient_id)
        await _safe_edit_message(query.message, "🚫 Media sharing denied.")
        return


async def handle_feedback_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    user = query.from_user
    if user is None:
        return

    parts = query.data.split(":")
    if len(parts) != 3:
        return

    _, choice, target_id_text = parts
    target_id = int(target_id_text)
    prompt = get_feedback_prompt(user.id)
    if prompt is None or int(prompt["target_id"]) != target_id:
        return

    delta = 0
    if choice == "real":
        delta = 1
    elif choice == "not_real":
        delta = -1

    new_score = add_reality_score(target_id, delta)
    if new_score >= 10 and not is_verified(target_id):
        set_verified(target_id, True)

    pop_feedback_prompt(user.id)
    await _safe_edit_message(query.message, "⭐ Reality score saved.")


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    context.user_data.pop("settings_mode", None)
    await update.message.reply_text("Cancelled.")


async def stop_search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    user = update.effective_user
    row = get_user(user.id)
    if row is None:
        await update.message.reply_text("You’re not registered yet. Use /start.")
        return

    if row["status"] == "waiting":
        remove_from_queue(user.id)
        await update.message.reply_text("✋ Search stopped. Use /start when you want to match again.")
        return

    if row["status"] == "matched":
        await update.message.reply_text("You’re already in a chat. Use /end if you want to leave it.")
        return

    await update.message.reply_text("There was no active search to stop.")


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "👋 Join the random matching queue"),
            BotCommand("next", "🔁 Find a new partner"),
            BotCommand("end", "❌ Leave the current chat"),
            BotCommand("stop", "✋ Stop current search"),
            BotCommand("settings", "⚙️ Open profile settings"),
            BotCommand("status", "📍 Show your current state"),
            BotCommand("verify", "🛡 Request verification"),
            BotCommand("help", "❓ Show help"),
            BotCommand("cancel", "🚫 Cancel current input"),
        ]
    )
    for user_id in get_active_user_ids():
        try:
            await application.bot.send_message(
                chat_id=user_id,
                text="👋 Use /start to find a new match.",
            )
        except Exception:
            continue


def main() -> None:
    token = TELEGRAM_BOT_TOKEN or os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in telegram_bot.py before starting the bot.")
    if token == "PASTE_YOUR_BOTFATHER_TOKEN_HERE":
        raise RuntimeError("Replace PASTE_YOUR_BOTFATHER_TOKEN_HERE in telegram_bot.py with your bot token.")

    init_db()
    app = Application.builder().token(token).post_init(post_init).build()
    app.bot_data["names"] = {}

    app.add_handler(CommandHandler("start", join_or_match))
    app.add_handler(CommandHandler("next", next_match))
    app.add_handler(CommandHandler("end", stop_chat))
    app.add_handler(CommandHandler("stop", stop_search_command))
    app.add_handler(CommandHandler("disconnect", stop_chat))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("verify", verify_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("settings", settings_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CallbackQueryHandler(handle_settings_callback, pattern=r"^settings:"))
    app.add_handler(CallbackQueryHandler(handle_media_callback, pattern=r"^media:"))
    app.add_handler(CallbackQueryHandler(handle_feedback_callback, pattern=r"^feedback:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_settings_input))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo_message))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document_message))

    public_url = os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if public_url:
        webhook_path = os.getenv("BOT_WEBHOOK_PATH", "telegram")
        app.run_webhook(
            listen="0.0.0.0",
            port=int(os.getenv("PORT", "10000")),
            url_path=webhook_path,
            webhook_url=f"{public_url.rstrip('/')}/{webhook_path}",
            drop_pending_updates=True,
        )
        return

    app.run_polling(poll_interval=2.0, timeout=30, drop_pending_updates=True)


if __name__ == "__main__":
    main()
