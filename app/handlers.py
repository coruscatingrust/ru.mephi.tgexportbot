import asyncio
import io
from datetime import datetime
from typing import List, Tuple, Set

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import ContextTypes

from .excel_export import build_excel
from .models import Participant
from .parser import parse_export_files

FileContent = Tuple[str, bytes]

USER_FILES_KEY = "uploaded_files"
USER_TOTAL_BYTES_KEY = "uploaded_total_bytes"


def _format_bytes(num_bytes: int) -> str:
    """Human-friendly file size for messages."""
    size = float(num_bytes or 0)
    if size <= 0:
        return "0 B"

    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "B":
                return f"{size:.0f} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024

    return f"{size:.1f} GB"


def _normalize_username(username: str) -> str:
    return username.lstrip("@").strip().lower()


def _normalize_name(full_name: str) -> str:
    return " ".join((full_name or "").strip().split()).lower()


def _participant_key(p: Participant) -> str | None:
    """Stable identity key for threshold/dedup.

    Priority:
      1) username (normalized)
      2) full_name (normalized) as fallback (Telegram export often omits username)

    Prefix is used to avoid collisions between username and name.
    """
    if p.username:
        return f"u:{_normalize_username(p.username)}"
    if p.full_name:
        return f"n:{_normalize_name(p.full_name)}"
    return None


async def _reply_chunked(update: Update, text: str, *, max_len: int = 3500) -> None:
    """Telegram has a message limit; keep output safe even in edge cases."""
    if not update.message:
        return

    if len(text) <= max_len:
        await update.message.reply_text(text)
        return

    lines = text.splitlines(keepends=True)
    buf = ""
    for line in lines:
        if len(buf) + len(line) > max_len:
            await update.message.reply_text(buf)
            buf = ""
        buf += line
    if buf:
        await update.message.reply_text(buf)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /start – приветствие и инструкция.
    """
    settings = context.bot_data.get("settings")

    max_files = getattr(settings, "max_files_per_batch", 10)
    threshold = getattr(settings, "min_excel_threshold", 51)
    max_single = getattr(settings, "max_single_file_bytes", 20_000_000)
    max_total = getattr(settings, "max_total_bytes_per_session", 60_000_000)

    text = (
        "Привет!\n\n"
        "Я бот, который помогает получить список участников, упоминаний из истории Telegram-чата.\n\n"
        "Как пользоваться:\n"
        "1) Экспортируйте историю чата в Telegram Desktop (JSON/HTML или ZIP-архив экспорта).\n"
        f"2) Отправьте мне один или несколько файлов экспорта (до {max_files} файлов за одну сессию).\n"
        f"   Ограничения по размеру (на стороне бота): один файл до {_format_bytes(max_single)}, суммарно до {_format_bytes(max_total)}.\n"
        "3) После загрузки файлов выполните команду /process (или /done).\n\n"
        "Результат:\n"
        f"- Если найдено менее {threshold} участников (по уникальным идентификаторам) — отправлю текстовый результат в чат.\n"
        f"- Если найдено {threshold} и более — отправлю Excel-файл с несколькими вкладками:\n"
        "  • Participants — авторы сообщений\n"
        "  • Mentions — упомянутые @username\n"
        "  • Channels — обнаруженные каналы\n\n"
        "Конфиденциальность:\n"
        "- Файлы обрабатываются только в памяти и не сохраняются на диск сервера.\n"
        "- После завершения /process временные данные очищаются.\n\n"
        "Для сброса текущей сессии используйте /reset (или /cancel).\n"
    )

    if update.message:
        keyboard = ReplyKeyboardMarkup(
            [["/process", "/done"], ["/reset", "/cancel"], ["/help"]],
            resize_keyboard=True,
        )
        await update.message.reply_text(text, reply_markup=keyboard)



async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /help – краткая справка.
    """
    settings = context.bot_data.get("settings")

    max_files = getattr(settings, "max_files_per_batch", 10)
    threshold = getattr(settings, "min_excel_threshold", 51)
    max_single = getattr(settings, "max_single_file_bytes", 20_000_000)
    max_total = getattr(settings, "max_total_bytes_per_session", 60_000_000)

    text = (
        "Справка по использованию бота:\n\n"
        f"- Отправьте до {max_files} файлов экспорта (JSON/HTML/ZIP) истории чата.\n"
        f"- Ограничение по размеру (на стороне бота): один файл до {_format_bytes(max_single)}, суммарно до {_format_bytes(max_total)}.\n"
        "- После отправки всех файлов выполните /process (или /done).\n"
        f"- При < {threshold} участников получите текстовый результат в чат.\n"
        f"- При >= {threshold} — Excel-файл с вкладками Participants / Mentions / Channels.\n\n"
        "Доступные команды:\n"
        "/start   — начать и получить инструкцию\n"
        "/help    — эта справка\n"
        "/process — обработать уже загруженные файлы\n"
        "/done    — псевдоним /process\n"
        "/reset   — сбросить загруженные файлы и начать заново\n"
        "/cancel  — псевдоним /reset\n"
    )

    if update.message:
        await update.message.reply_text(text)


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /reset – очистка временных данных пользователя.
    """
    context.user_data[USER_FILES_KEY] = []
    context.user_data[USER_TOTAL_BYTES_KEY] = 0

    if update.message:
        await update.message.reply_text("Текущая сессия очищена. Можете отправлять новые файлы экспорта.")


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Обработка входящих файлов (документов).

    Файлы сохраняются только в памяти (в user_data) до момента вызова /process.
    Дополнительно применяются лимиты (количество и размер), чтобы бот не зависал и не падал по памяти.
    """
    if not update.message or not update.message.document:
        return

    doc = update.message.document
    settings = context.bot_data.get("settings")

    max_files = getattr(settings, "max_files_per_batch", 10)
    max_single = getattr(settings, "max_single_file_bytes", 20_000_000)
    max_total = getattr(settings, "max_total_bytes_per_session", 60_000_000)

    user_files: List[FileContent] = context.user_data.get(USER_FILES_KEY, [])
    current_total: int = int(context.user_data.get(USER_TOTAL_BYTES_KEY, 0) or 0)

    if len(user_files) >= max_files:
        await update.message.reply_text(
            f"Уже добавлено {len(user_files)} файлов. Лимит за одну сессию — {max_files}.\n"
            "Выполните /process для обработки или /reset для начала заново."
        )
        return

    # Предварительная проверка по размеру (по метаданным Telegram)
    file_size_hint = int(getattr(doc, "file_size", 0) or 0)
    if file_size_hint and file_size_hint > max_single:
        await update.message.reply_text(
            "Файл слишком большой для обработки в текущих лимитах.\n"
            f"Размер файла: {_format_bytes(file_size_hint)}; лимит: {_format_bytes(max_single)}.\n"
            "Сделайте экспорт меньшего размера (например, меньше диапазон сообщений) или отправьте JSON вместо ZIP."
        )
        return

    if file_size_hint and (current_total + file_size_hint) > max_total:
        await update.message.reply_text(
            "Превышен суммарный лимит размера файлов в одной сессии.\n"
            f"Уже загружено: {_format_bytes(current_total)}; размер файла: {_format_bytes(file_size_hint)}; "
            f"лимит: {_format_bytes(max_total)}.\n"
            "Выполните /process или /reset и отправьте файлы меньшего размера."
        )
        return

    # Скачиваем файл в память
    tg_file = await doc.get_file()
    buf = io.BytesIO()
    await tg_file.download_to_memory(out=buf)
    content = buf.getvalue()

    # Фактическая проверка размера (на случай, если метаданные отсутствуют)
    if len(content) > max_single:
        await update.message.reply_text(
            "Файл слишком большой для обработки в текущих лимитах.\n"
            f"Размер файла: {_format_bytes(len(content))}; лимит: {_format_bytes(max_single)}."
        )
        return

    filename = doc.file_name or f"file_{len(user_files) + 1}"

    new_total = current_total + len(content)
    if new_total > max_total:
        await update.message.reply_text(
            "Превышен суммарный лимит размера файлов в одной сессии.\n"
            f"Уже загружено: {_format_bytes(current_total)}; размер файла: {_format_bytes(len(content))}; "
            f"лимит: {_format_bytes(max_total)}.\n"
            "Выполните /process или /reset и отправьте файлы меньшего размера."
        )
        return

    user_files.append((filename, content))
    context.user_data[USER_FILES_KEY] = user_files
    context.user_data[USER_TOTAL_BYTES_KEY] = new_total

    await update.message.reply_text(
        f"Файл «{filename}» добавлен ({len(user_files)} из {max_files}).\n"
        f"Суммарный объём: {_format_bytes(new_total)} из {_format_bytes(max_total)}.\n"
        "Отправьте ещё файлы при необходимости и затем выполните /process (или /done)."
    )


async def process_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/process – основная обработка.

    Важно: парсинг и генерация Excel вынесены в отдельный thread,
    чтобы не блокировать event loop (бот не "подвисает" на больших файлах).
    """
    if not update.message:
        return

    user_files: List[FileContent] = context.user_data.get(USER_FILES_KEY, [])
    if not user_files:
        await update.message.reply_text(
            "Пока нет загруженных файлов.\n"
            "Сначала отправьте один или несколько файлов экспорта истории чата, затем выполните /process (или /done)."
        )
        return

    settings = context.bot_data.get("settings")
    threshold = getattr(settings, "min_excel_threshold", 51)

    # Parse limits (hardening)
    parse_kwargs = dict(
        max_zip_entries=getattr(settings, "max_zip_entries", 200),
        max_zip_uncompressed_bytes=getattr(settings, "max_zip_uncompressed_bytes", 120_000_000),
        max_single_file_bytes=getattr(settings, "max_single_file_bytes", 20_000_000),
    )

    try:
        await update.message.reply_text("Начинаю обработку файлов…")

        # 1) Parse exports
        authors, mentions, channels = await asyncio.to_thread(
            parse_export_files,
            user_files,
            **parse_kwargs,
        )

        # 2) Compute counts (participants = authors + mentions; channels are separate)
        participant_keys: Set[str] = set()
        usernames: Set[str] = set()

        authors_without_username: Set[str] = set()

        for p in authors.values():
            key = _participant_key(p)
            if key:
                participant_keys.add(key)
            if p.username:
                usernames.add(p.username)
            else:
                if p.full_name:
                    authors_without_username.add(p.full_name)

        for p in mentions.values():
            key = _participant_key(p)
            if key:
                participant_keys.add(key)
            if p.username:
                usernames.add(p.username)

        # Channels are not included in the "participants" threshold, but kept for Excel sheets.
        participants_total = len(participant_keys)
        usernames_total = len(usernames)

        if participants_total == 0:
            await update.message.reply_text(
                "Не удалось извлечь участников или упоминания из переданных файлов.\n"
                "Проверьте, что вы отправили экспорт чата (JSON/HTML/ZIP) из Telegram Desktop."
            )
            return

        if participants_total < threshold:
            # Text mode
            lines: List[str] = []
            lines.append(f"Найдено участников: {participants_total}.")

            if usernames_total > 0:
                lines.append(f"Уникальных @username: {usernames_total}.")
                lines.append("\nСписок @username:")
                for u in sorted(usernames, key=lambda x: x.lower()):
                    lines.append(u)
            else:
                lines.append(
                    "@username в экспортированных данных не обнаружены — Telegram Desktop экспортирует username не всегда."
                )

            if authors_without_username:
                lines.append("\nАвторы сообщений без @username (как в экспорте):")
                for name in sorted(authors_without_username, key=lambda x: x.lower()):
                    lines.append(f"- {name}")

            await _reply_chunked(update, "\n".join(lines))
            return

        # Excel mode
        await update.message.reply_text("Участников много — формирую Excel-файл…")

        export_dt = datetime.utcnow()
        excel_bytes = await asyncio.to_thread(build_excel, authors, mentions, channels, export_dt)

        buf = io.BytesIO(excel_bytes)
        buf.name = f"chat_participants_{export_dt.strftime('%Y%m%d_%H%M%S')}.xlsx"

        caption = (
            "Экспорт участников и упоминаний.\n"
            f"Участников (уникально): {participants_total}.\n"
            f"@username (уникально): {usernames_total}.\n"
            f"Каналов: {len(channels)}.\n"
            "В книге вкладки: Participants, Mentions, Channels."
        )

        await update.message.reply_document(document=buf, caption=caption)

    except ValueError as exc:
        # Parser hardening errors (e.g., ZIP too large)
        await update.message.reply_text(
            "Не удалось обработать файлы из-за ограничений безопасности.\n"
            f"Причина: {exc}\n\n"
            "Попробуйте отправить JSON-экспорт вместо ZIP или сократить объём выгрузки."
        )

    except Exception as exc:
        await update.message.reply_text(
            "Произошла ошибка при обработке файлов.\n"
            f"{type(exc).__name__}: {exc}"
        )

    finally:
        # Always clean user state (confidentiality)
        context.user_data[USER_FILES_KEY] = []
        context.user_data[USER_TOTAL_BYTES_KEY] = 0