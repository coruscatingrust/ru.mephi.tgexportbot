import io
import json
import re
import zipfile
from typing import Dict, List, Tuple

from bs4 import BeautifulSoup

from .models import Participant

FileContent = Tuple[str, bytes]

# Более строгий шаблон для @username:
# - @ перед границей слова (не после буквы/цифры/подчёркивания)
# - первый символ имени — буква
# - далее 2–31 символ (буквы/цифры/подчёркивания)
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_]{2,31})")


class ChatParticipantsAccumulator:
    """Accumulates unique authors, mentions and channels across multiple files.

    Keys:
      - authors: by username (if known) or by full_name as fallback
      - mentions/channels: by normalized username
    """

    # Стоп-слова и технические токены, которые не считаем username
    USERNAME_STOPWORDS = {
        "all",
        "here",
        "channel",
        "gmail",
        "size",
        "pattern",
        "sequential",
        "vertical",
    }

    def __init__(self) -> None:
        self.authors: Dict[str, Participant] = {}
        self.mentions: Dict[str, Participant] = {}
        self.channels: Dict[str, Participant] = {}

    @staticmethod
    def _normalize_username(username: str) -> str:
        return username.lstrip("@").lower()

    @staticmethod
    def _is_deleted_name(name: str) -> bool:
        if not name:
            return True
        lowered = name.lower()
        return (
            "deleted account" in lowered
            or "удалённый аккаунт" in lowered
            or "удаленный аккаунт" in lowered
        )

    @classmethod
    def _is_plausible_username(cls, username_norm: str) -> bool:
        """
        Отбрасываем очевидный мусор.
        - слишком короткие/длинные строки
        - технические слова и спец-токены
        - длинные hex-подобные идентификаторы из ссылок (LMS и т.п.)
        """
        if not username_norm:
            return False

        # Telegram usernames: 5–32 символа
        if not (5 <= len(username_norm) <= 32):
            return False

        if username_norm in cls.USERNAME_STOPWORDS:
            return False

        # Убираем длинные hex-идентификаторы, вроде 295b5bd10cd2499fbc880d640e2412d1
        if re.fullmatch(r"[0-9a-f]{16,}", username_norm):
            return False

        return True

    def add_author(self, full_name: str, username: str | None = None, is_channel: bool = False) -> None:
        """
        Add message author. If username is not known (Telegram export often omits it), 
        we fall back to full_name as a deduplication key.
        """
        if not full_name and not username:
            return
        if full_name and self._is_deleted_name(full_name):
            return

        username_norm = self._normalize_username(username) if username else None
        if username_norm and not self._is_plausible_username(username_norm):
            username_norm = None

        target_dict = self.channels if is_channel else self.authors

        key = username_norm or full_name
        existing = target_dict.get(key)
        if existing:
            # Enrich existing participant
            if not existing.full_name and full_name:
                existing.full_name = full_name
            if not existing.username and username_norm:
                existing.username = f"@{username_norm}"
            if is_channel:
                existing.has_channel = True
            return

        participant = Participant(
            username=f"@{username_norm}" if username_norm else None,
            full_name=full_name or None,
            has_channel=True if is_channel else None,
        )
        target_dict[key] = participant

    def add_mention(self, username: str, is_channel: bool = False) -> None:
        """Add @mention discovered in message text."""
        if not username:
            return
        username_norm = self._normalize_username(username)
        if not self._is_plausible_username(username_norm):
            return

        username_value = f"@{username_norm}"

        target_dict = self.channels if is_channel else self.mentions
        if username_norm in target_dict:
            return

        participant = Participant(
            username=username_value,
            has_channel=True if is_channel else None,
        )
        target_dict[username_norm] = participant


def parse_export_files(
    files: List[FileContent],
    *,
    max_zip_entries: int = 200,
    max_zip_uncompressed_bytes: int = 120_000_000,
    max_single_file_bytes: int = 20_000_000,
) -> Tuple[Dict[str, Participant], Dict[str, Participant], Dict[str, Participant]]:
    """Entry point: parse multiple files of different types (JSON / HTML / ZIP).

    Returns:
      - authors (participants who wrote messages)
      - mentions (usernames mentioned in text)
      - channels (detected channels)

    Limits are defensive and intended to protect RAM/CPU against ZIP-bombs and
    extremely large exports. If limits are exceeded, a ValueError is raised.
    """
    acc = ChatParticipantsAccumulator()

    for name, content in files:
        lower = (name or "").lower()
        if lower.endswith(".zip"):
            _parse_zip(
                acc,
                content,
                max_zip_entries=max_zip_entries,
                max_zip_uncompressed_bytes=max_zip_uncompressed_bytes,
                max_single_file_bytes=max_single_file_bytes,
            )
        elif lower.endswith(".json"):
            _parse_json(acc, content)
        elif lower.endswith(".html") or lower.endswith(".htm"):
            _parse_html(acc, content)
        else:
            # Try to detect by content
            snippet = content[:1000]
            try:
                text = snippet.decode("utf-8", errors="ignore").lstrip()
            except Exception:
                text = ""
            if text.startswith("{"):
                _parse_json(acc, content)
            elif "<html" in text.lower():
                _parse_html(acc, content)
            else:
                # Unknown format – ignore silently.
                continue

    return acc.authors, acc.mentions, acc.channels


def _parse_zip(
    acc: ChatParticipantsAccumulator,
    content: bytes,
    *,
    max_zip_entries: int,
    max_zip_uncompressed_bytes: int,
    max_single_file_bytes: int,
) -> None:
    """Parse Telegram export ZIP: look for JSON and HTML files inside."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]

            if len(infos) > max_zip_entries:
                raise ValueError(
                    f"ZIP archive contains too many files: {len(infos)} (limit: {max_zip_entries})."
                )

            total_uncompressed = 0
            for info in infos:
                total_uncompressed += int(getattr(info, "file_size", 0) or 0)
                if total_uncompressed > max_zip_uncompressed_bytes:
                    raise ValueError(
                        "ZIP archive is too large after decompression: "
                        f"{total_uncompressed} bytes (limit: {max_zip_uncompressed_bytes})."
                    )

                # Skip huge single entries (we read into RAM)
                if info.file_size and info.file_size > max_single_file_bytes:
                    continue

                name_lower = info.filename.lower()
                if not (
                    name_lower.endswith(".json")
                    or name_lower.endswith(".html")
                    or name_lower.endswith(".htm")
                ):
                    continue

                with zf.open(info) as f:
                    data = f.read()

                if name_lower.endswith(".json"):
                    _parse_json(acc, data)
                else:
                    _parse_html(acc, data)

    except zipfile.BadZipFile:
        # Not a ZIP, ignore
        return


def _parse_json(acc: ChatParticipantsAccumulator, content: bytes) -> None:
    """Parse Telegram JSON export (Desktop export format)."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = content.decode("utf-8", errors="replace")

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return

    messages = data.get("messages") or []
    if not isinstance(messages, list):
        return

    for msg in messages:
        if not isinstance(msg, dict):
            continue

        msg_type = msg.get("type")
        if msg_type not in ("message", "service"):
            continue

        # Author / actor
        full_name = msg.get("from") or msg.get("actor")
        from_id = msg.get("from_id") or msg.get("actor_id") or ""
        is_channel_author = isinstance(from_id, str) and from_id.startswith("channel")

        if full_name:
            acc.add_author(full_name=full_name, username=None, is_channel=is_channel_author)

        # Mentions in text_entities
        entities = msg.get("text_entities") or []
        if isinstance(entities, list):
            for ent in entities:
                if not isinstance(ent, dict):
                    continue
                etype = ent.get("type")
                if etype == "mention":
                    ent_text = ent.get("text") or ""
                    m = MENTION_RE.search(ent_text)
                    if m:
                        acc.add_mention(m.group(1), is_channel=False)
                elif etype == "mention_name":
                    # There is user_id but no username in export – nothing to add.
                    continue

        # Mentions in flattened text
        text_obj = msg.get("text")
        text_str = _flatten_text(text_obj)
        if text_str:
            for m in MENTION_RE.finditer(text_str):
                acc.add_mention(m.group(1), is_channel=False)

        # Forwarded from channel (may help detect channels)
        forwarded_from = msg.get("forwarded_from")
        if isinstance(forwarded_from, dict):
            if forwarded_from.get("type") == "channel":
                title = forwarded_from.get("title") or ""
                if title:
                    acc.add_author(full_name=title, username=None, is_channel=True)
        elif isinstance(forwarded_from, str):
            for m in MENTION_RE.finditer(forwarded_from):
                acc.add_mention(m.group(1), is_channel=True)


def _flatten_text(text_obj) -> str:
    """Flatten Telegram export 'text' field into a string."""
    if isinstance(text_obj, str):
        return text_obj
    if isinstance(text_obj, list):
        parts: List[str] = []
        for item in text_obj:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return ""


def _parse_html(acc: ChatParticipantsAccumulator, content: bytes) -> None:
    """Parse HTML export (Telegram Desktop)."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = content.decode("utf-8", errors="replace")

    soup = BeautifulSoup(text, "html.parser")

    for msg_div in soup.select("div.message"):
        # Author
        from_div = msg_div.select_one("div.from_name")
        if from_div:
            full_name = from_div.get_text(strip=True)
            if full_name:
                acc.add_author(full_name=full_name, username=None, is_channel=False)

        # Mentions via links
        for a in msg_div.select("a"):
            href = (a.get("href") or "").strip()
            if not href:
                continue

            username = None
            if "t.me/" in href:
                # https://t.me/username or https://t.me/s/username etc.
                path = href.split("t.me/")[1]
                path = path.lstrip("/")
                if path.startswith("c/"):
                    # private group/channel without public username – skip
                    username = None
                else:
                    username = path.split("?")[0].split("/")[0]
            elif "tg://resolve?domain=" in href:
                part = href.split("tg://resolve?domain=")[1]
                username = part.split("&")[0]

            if username:
                acc.add_mention(username, is_channel=False)

        # Mentions via raw '@username'
        msg_text = msg_div.get_text(" ", strip=True)
        if msg_text:
            for m in MENTION_RE.finditer(msg_text):
                acc.add_mention(m.group(1), is_channel=False)
