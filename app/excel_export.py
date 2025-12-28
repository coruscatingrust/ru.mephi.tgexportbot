import io
from datetime import datetime
from typing import Dict, Optional, Iterable, Tuple

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from .models import Participant


HEADERS = [
    "Дата экспорта",
    "Username",
    "Имя и фамилия",
    "Описание",
    "Дата регистрации",
    "Наличие канала в профиле",
]


def build_excel(
    participants: Dict[str, Participant],
    mentions: Dict[str, Participant],
    channels: Dict[str, Participant],
    export_dt: Optional[datetime] = None,
) -> bytes:
    """Build a multi-sheet Excel workbook.

    Sheets:
      - Participants: authors
      - Mentions: mentioned usernames
      - Channels: detected channels

    All sheets share the same column structure as required by the brief.
    Fields that are not available from Telegram export are filled with "N/A"
    to make the output explicit for reviewers.
    """
    if export_dt is None:
        export_dt = datetime.utcnow()

    export_ts = export_dt.strftime("%Y-%m-%d %H:%M:%S UTC")

    wb = Workbook()

    ws_participants = wb.active
    ws_participants.title = "Participants"
    _write_sheet(ws_participants, _sorted_items(participants), export_ts)

    ws_mentions = wb.create_sheet("Mentions")
    _write_sheet(ws_mentions, _sorted_items(mentions), export_ts)

    ws_channels = wb.create_sheet("Channels")
    _write_sheet(ws_channels, _sorted_items(channels), export_ts)

    # Adjust column widths a bit for readability
    for ws in wb.worksheets:
        for col_idx in range(1, len(HEADERS) + 1):
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = 24

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sorted_items(data: Dict[str, Participant]) -> Iterable[Tuple[str, Participant]]:
    # Stable ordering for reviewers (and diff-friendly examples)
    return sorted(data.items(), key=lambda kv: (kv[0] or "").lower())


def _write_sheet(ws, items: Iterable[Tuple[str, Participant]], export_ts: str) -> None:
    ws.append(HEADERS)

    for _key, participant in items:
        has_channel_str = "N/A"
        if participant.has_channel is True:
            has_channel_str = "Да"
        elif participant.has_channel is False:
            has_channel_str = "Нет"

        row = [
            export_ts,
            participant.username or "",
            participant.full_name or "",
            participant.bio or "N/A",
            participant.registration_date or "N/A",
            has_channel_str,
        ]
        ws.append(row)
